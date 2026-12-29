`timescale 1ns/1ps
// 8 x 4096 x 32. Ordinary storage remains linear, one synchronous read.
// The fixed stride-two stem uses 258 physical words per 257-word row.
// ACT writes are in *logical* word addresses. A pair starts at even wa.
// Other operators use stem_layout=0. Do not mix scalar and window reads.
// V24 维持原来的 8 个分区和行距，使用真双端口 BRAM 同时读取相邻两窗。
// With EARLY_WA=1 the caller provides wa and stem_layout one cycle
// before we/data/pair. Bank select and write data now share a register edge.
module v20_inputs #(parameter EARLY_WA=0)(
 input wire clk,
 input wire we, input wire [14:0] wa, input wire [31:0] din,
 input wire pair, input wire [31:0] din_hi,
 input wire re, input wire [14:0] ra, output wire [31:0] dout,
 // A16 使用现有 8 个独立 BRAM 分区。第二个读地址仅在物理分区不同时有效。
 input wire re_b, input wire [14:0] ra_b, output wire [31:0] dout_b,
 input wire stem_layout,resetn,soft_reset,enable,room,
 input wire [8:0] oh,
 output reg [287:0] taps, output reg valid,issued_done,
 output reg [287:0] taps_right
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
 wire [14:0] plo=stem_layout ? padded(wa) : wa;
 wire [14:0] phi=stem_layout ? padded(wa1) : wa1;
 wire [14:0] lo,hi;
 generate if(EARLY_WA)begin:map_stage
   (* DONT_TOUCH="true" *) reg [14:0] lo_q,hi_q;
   always @(posedge clk)begin lo_q<=plo;hi_q<=phi;end
   assign lo=lo_q;assign hi=hi_q;
 end else begin:flat
   assign lo=plo;assign hi=phi;
 end endgenerate

 // 每行先读取第 0 列，再发射 64 次，每次生成两个相邻窗口。
 // 右端口读第 n 对（列 2n-1,2n），左端口读第 n-1 对。
 // 第 y 个输出行、第 j 个卷积核行：n=258*y+2*slot+129*j。
 // 每个端口的三行起始分区相差 2，因此一次可以拿到三对不同的数据。
 reg [7:0] slot;
 reg [8:0] row;
 reg [13:0] n0,n1,n2;
 reg [11:0] e0,e1,e2,o0,o1,o2;
 reg [11:0] le0,le1,le2,lo0,lo1,lo2;
 // slot=0 时左端口无效，只保留右端口读到的第一列。
 wire [13:0] m0=n0-1'b1, m1=n1-1'b1, m2=n2-1'b1;
 reg [1:0] rot,ret_rot;
 reg request,returned,aligned;
 reg first_req,first_ret,first_aligned;
 wire issue=enable && room && !issued_done;
 wire [31:0] data[0:7],ldata[0:7];
 reg [2:0] sel;
 always @(posedge clk) if(re)sel<=ra[2:0];
 assign dout=data[sel];
 // S16 残差 B 与 A 分区号异或 4，独立深度卷积同组读的两项相差 1。
 // 第二口独立记录已接受的分区选择。两个读指令在同一拍生效。
 reg [2:0] sel_b;
 always @(posedge clk) if(re_b)sel_b<=ra_b[2:0];
 assign dout_b=data[sel_b];
 // synthesis translate_off
 always @(posedge clk) if (resetn && request && (we || re || re_b)) $fatal(1,"V24 window port conflict");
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
   wire [1:0] llane=lane+2'd1;
   wire [11:0] win_addr,left_addr;
   if(b==7)begin:odd_wrap
     // The pair {bank7,bank0} straddles an 8-word boundary.
     // Slot 0 can read a dummy odd word, discarded by the prologue.
     assign win_addr=lane==0?o0:lane==1?o1:o2;
     assign left_addr=llane==0?lo0:llane==1?lo1:lo2;
   end else begin:regular
     assign win_addr=lane==0?e0:lane==1?e1:e2;
     assign left_addr=llane==0?le0:llane==1?le1:le2;
   end
   wire use_hi=pair && hi[2:0]==ID;
   wire write=we && (lo[2:0]==ID || use_hi);
   wire select_b=re_b && ra_b[2:0]==ID;
   wire fetch=request || (re && ra[2:0]==ID) || select_b;
   // A 口负责 ACT 装载或首层左窗。B 口负责右窗或普通查询。
   // 两个端口同一时钟、一拍延时，原来的普通读和双读选择器保持不变。
   wire left_req=request && !first_req;
   xpm_memory_tdpram #(
     .ADDR_WIDTH_A(12),.ADDR_WIDTH_B(12),.MEMORY_SIZE(4096*32),
     .MEMORY_PRIMITIVE("block"),.CLOCKING_MODE("common_clock"),.USE_MEM_INIT(0),
     .READ_DATA_WIDTH_A(32),.WRITE_DATA_WIDTH_A(32),.BYTE_WRITE_WIDTH_A(32),
     .READ_DATA_WIDTH_B(32),.WRITE_DATA_WIDTH_B(32),.BYTE_WRITE_WIDTH_B(32),
     .READ_LATENCY_A(1),.READ_LATENCY_B(1),.WRITE_MODE_A("no_change"),.WRITE_MODE_B("no_change")
   ) bank(
     .clka(clk),.ena(write || left_req),.wea(write),
     .addra(left_req?left_addr:use_hi?hi[14:3]:lo[14:3]),
     .dina(use_hi?din_hi:din),.douta(ldata[b]),.rsta(1'b0),.regcea(1'b1),
     .clkb(clk),.enb(fetch),.web(1'b0),.dinb(32'd0),
     .addrb(request?win_addr:select_b?ra_b[14:3]:ra[14:3]),
     .doutb(data[b]),.rstb(1'b0),.regceb(1'b1),.sleep(1'b0),
     .injectdbiterra(1'b0),.injectsbiterra(1'b0),.dbiterra(),.sbiterra(),
     .injectdbiterrb(1'b0),.injectsbiterrb(1'b0),.dbiterrb(),.sbiterrb()
   );
 end endgenerate

 // Align each pair into the order {right pixel, middle pixel}.
 wire [63:0] p0={data[0],data[7]},p1={data[2],data[1]};
 wire [63:0] p2={data[4],data[3]},p3={data[6],data[5]};
 // 左端口每行的物理分区前移一对，旋转后与右端口按行对齐。
 wire [63:0] l0={ldata[0],ldata[7]},l1={ldata[2],ldata[1]};
 wire [63:0] l2={ldata[4],ldata[3]},l3={ldata[6],ldata[5]};
 reg [63:0] a,bmid,c,la,lb,lc;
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
       le0<=m0[13:2]; le1<=m1[13:2]; le2<=m2[13:2];
       lo0<=m0[13:2]-1'b1; lo1<=m1[13:2]-1'b1; lo2<=m2[13:2]-1'b1;
       if(slot==64)begin
         slot<=0;row<=row+1'b1;
         if(row==oh-1'b1)issued_done<=1;
         n0<=n0+14'd130;n1<=n1+14'd130;n2<=n2+14'd130;
       end else begin
         slot<=slot+1'b1;n0<=n0+14'd2;n1<=n1+14'd2;n2<=n2+14'd2;
       end
     end
     returned<=request;
     if(request)begin ret_rot<=rot;first_ret<=first_req;end
     aligned<=returned;
     if(returned)begin
       first_aligned<=first_ret;
       case(ret_rot)
         0:{lc,lb,la}<={l1,l0,l3};
         1:{lc,lb,la}<={l2,l1,l0};
         2:{lc,lb,la}<={l3,l2,l1};
         3:{lc,lb,la}<={l0,l3,l2};
       endcase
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
       // 每个行窗共用中间的一列。只在真实读响应时更新，反压气泡不会丢列。
       taps[95:0]   <={la,taps_right[95:64]};
       taps[191:96] <={lb,taps_right[191:160]};
       taps[287:192]<={lc,taps_right[287:256]};
       taps_right[95:0]   <={a,la[63:32]};
       taps_right[191:96] <={bmid,lb[63:32]};
       taps_right[287:192]<={c,lc[63:32]};
     end
   end
 end
endmodule
