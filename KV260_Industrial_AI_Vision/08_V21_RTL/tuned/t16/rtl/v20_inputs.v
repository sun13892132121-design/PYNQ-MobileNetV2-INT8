`timescale 1ns/1ps
// 8 x 4096 x 32. Ordinary storage remains linear, one synchronous read.
// The fixed stride-two stem uses 258 physical words per 257-word row.
// ACT writes are in *logical* word addresses. A pair starts at even wa.
// Other operators use stem_layout=0. Do not mix scalar and window reads.
// v6_store is the existing 1-cycle synchronous XPM SDP wrapper.
// With EARLY_WA=1 the caller provides wa and stem_layout one cycle
// before we/data/pair. Bank select and write data now share a register edge.
module v20_inputs #(parameter EARLY_WA=0)(
 input wire clk,
 input wire we, input wire [14:0] wa, input wire [31:0] din,
 input wire pair, input wire [31:0] din_hi,
 input wire re, input wire [14:0] ra, output wire [31:0] dout,
 // A16 使用现有 8 个独立 BRAM 分区。第二个读地址仅在物理分区不同时有效。
 input wire re_b, input wire [14:0] ra_b, output wire [31:0] dout_b,
 input wire swap_write_bit,
 input wire stem_layout,resetn,soft_reset,enable,room,
 input wire [8:0] oh,
 output reg [287:0] taps, output reg valid,issued_done
);
 // For a = 256*h + l, floor(a/257) = h - (l<h).
 // Both words are mapped independently, including pairs crossing a row.
 // Highest stem address = 126*258 + 256 = 32764.
 function [14:0] padded;
   input [14:0] a;
   reg [6:0] h;
   begin
     h=a[14:8];
     padded=a+{8'b0,h}-(a[7:0]<{1'b0,h});
   end
 endfunction
 wire [14:0] wa1={wa[14:1],1'b1};
 // T16。opcode=11 的首层与 opcode=2 的残差在同一个包内互斥。
 // 先并行计算行填充和普通线性地址，在进入 map_stage 之前只选择一次。
 wire [14:0] linear_lo=wa ^ (swap_write_bit ? 15'd4 : 15'd0);
 wire [14:0] linear_hi={linear_lo[14:1],1'b1};
 wire [14:0] plo=stem_layout ? padded(wa) : linear_lo;
 wire [14:0] phi=stem_layout ? padded(wa1) : linear_hi;
 // synthesis translate_off
 always @(posedge clk) if(resetn && !soft_reset && stem_layout && swap_write_bit)
   $fatal(1,"T16 incompatible address modes");
 // synthesis translate_on
 wire [14:0] lo,hi;
 generate if(EARLY_WA)begin:map_stage
   (* DONT_TOUCH="true" *) reg [14:0] lo_q,hi_q;
   always @(posedge clk)begin lo_q<=plo;hi_q<=phi;end
   assign lo=lo_q;assign hi=hi_q;
 end else begin:flat
   assign lo=plo;assign hi=phi;
 end endgenerate

 // One prologue (slot=0, consume column 0 only) then 128 output pixels.
 // For output row y, three row addresses in word pairs are
 // n = 258*y + slot + 129*j, j=0,1,2. Read columns 2*slot-1, 2*slot.
 // Even bank 2*(n%4) and preceding odd bank always form a pair.
 // The 3 row pairs use different banks because 129 mod 4 is 1.
 reg [7:0] slot;
 reg [8:0] row;
 reg [13:0] n0,n1,n2;
 reg [11:0] e0,e1,e2,o0,o1,o2;
 reg [1:0] rot,ret_rot;
 reg request,returned,aligned;
 reg first_req,first_ret,first_aligned;
 wire issue=enable && room && !issued_done;
 wire [31:0] data[0:7];
 reg [2:0] sel;
 always @(posedge clk) if(re)sel<=ra[2:0];
 assign dout=data[sel];
 // S16 残差 B 与 A 分区号异或 4，独立深度卷积同组读的两项相差 1。
 // 第二口独立记录已接受的分区选择。两个读指令在同一拍生效。
 reg [2:0] sel_b;
 always @(posedge clk) if(re_b)sel_b<=ra_b[2:0];
 assign dout_b=data[sel_b];
 // synthesis translate_off
 always @(posedge clk) if (resetn && re_b) begin
   if (!re || request || ra_b[2:0]==ra[2:0]) $fatal(1,"S16 bank conflict");
   if (ra_b[2:0]!=(ra[2:0]^3'd4) && (ra[0] || ra_b!=ra+15'd1))
      $fatal(1,"S16 unsupported dual read");
 end
 // synthesis translate_on
 genvar b;
 generate for(b=0;b<8;b=b+1)begin:ram
   localparam [2:0] ID=b;
   localparam [1:0] POS=((b+1)/2)%4;
   wire [1:0] lane=POS-rot;
   wire [11:0] win_addr;
   if(b==7)begin:odd_wrap
     // The pair {bank7,bank0} straddles an 8-word boundary.
     // Slot 0 can read a dummy odd word, discarded by the prologue.
     assign win_addr=lane==0?o0:lane==1?o1:o2;
   end else begin:regular
     assign win_addr=lane==0?e0:lane==1?e1:e2;
   end
   wire use_hi=pair && hi[2:0]==ID;
   wire write=we && (lo[2:0]==ID || use_hi);
   wire select_b=re_b && ra_b[2:0]==ID;
   wire fetch=request || (re && ra[2:0]==ID) || select_b;
   v6_store #(.AW(12)) bank(
     .clk(clk),.we(write),.wa(use_hi?hi[14:3]:lo[14:3]),.din(use_hi?din_hi:din),
     .re(fetch),.ra(request?win_addr:select_b?ra_b[14:3]:ra[14:3]),.dout(data[b]));
 end endgenerate

 // Align each pair into the order {right pixel, middle pixel}.
 wire [63:0] p0={data[0],data[7]},p1={data[2],data[1]};
 wire [63:0] p2={data[4],data[3]},p3={data[6],data[5]};
 reg [63:0] a,bmid,c;
 always @(posedge clk)begin
   if(!resetn || soft_reset || !enable)begin
     request<=0;returned<=0;aligned<=0;valid<=0;issued_done<=0;
     slot<=0;row<=0;n0<=0;n1<=129;n2<=258;
   end else begin
     request<=issue;
     if(issue)begin
       first_req<=slot==0;
       rot<=n0[1:0];
       e0<=n0[13:2]; e1<=n1[13:2]; e2<=n2[13:2];
       o0<=n0[13:2]-1'b1; o1<=n1[13:2]-1'b1; o2<=n2[13:2]-1'b1;
       if(slot==128)begin
         slot<=0;row<=row+1'b1;
         if(row==oh-1'b1)issued_done<=1;
         n0<=n0+14'd130;n1<=n1+14'd130;n2<=n2+14'd130;
       end else begin
         slot<=slot+1'b1;n0<=n0+1'b1;n1<=n1+1'b1;n2<=n2+1'b1;
       end
     end
     returned<=request;
     if(request)begin ret_rot<=rot;first_ret<=first_req;end
     aligned<=returned;
     if(returned)begin
       first_aligned<=first_ret;
       case(ret_rot)
         0:{c,bmid,a}<={p2,p1,p0};
         1:{c,bmid,a}<={p3,p2,p1};
         2:{c,bmid,a}<={p0,p3,p2};
         3:{c,bmid,a}<={p1,p0,p3};
       endcase
     end
     // Even a prologue updates the right column for the next window.
     // Never clear taps on a bubble. The multiplier samples valid with taps.
     valid<=aligned && !first_aligned;
     if(aligned)begin
       taps[95:0]  <={a,taps[95:64]};
       taps[191:96]<={bmid,taps[191:160]};
       taps[287:192]<={c,taps[287:256]};
     end
   end
 end
endmodule
