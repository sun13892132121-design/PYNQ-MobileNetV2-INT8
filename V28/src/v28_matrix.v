`timescale 1ns/1ps
// V28：48 个输入通道 × 8 个像素 × 4 个输出通道。
// 像素跨通道分布在 48 组 BRAM，下一组权重和本组点积并行。
// 末级每拍直接发出 32 个累加值。单行点积也不再等待另一半结果排出。
module v28_matrix(
 input wire clk,resetn,soft_reset,load_act,rd9,
 input wire w_fire,input wire [8:0] w_addr,w_rbase,
 input wire stem,stem_issue,input wire [647:0] stem_pixels,input wire [863:0] stem_weights,
 input wire [3:0] w_bank,input wire [127:0] w_data,
 output wire retire,output wire [5:0] retire_lines,
 input wire [5:0] tail_channels, input wire [5:0] cout,
 input wire [15:0] area,input wire [511:0] plane_bus,
 input wire [10:0] nw,
 output reg [2:0] grp,output reg exhausted,
 output wire [2:0] q_group,output wire sums_valid,output wire [1023:0] sums
);
 reg [12:0] rdpos,basepos;
 reg [10:0] wtpos,wtbase,ci9;
 reg [31:0] dotacc[0:31];
 wire [1535:0] pix,wts,pix_upper;
 reg [10:0] last_dot;
 reg [2:0] group_delay[0:10];
 wire v8=last_dot[10];
 reg out_q;
 reg [2:0] g9;
 assign sums_valid=out_q;
 assign q_group=g9;
 // 整个通道组最后一对像素已经从 RAM 取出，写端下一拍可以复用。
 assign retire=rd9 && ci9==nw-1 && basepos==area-2;
 assign retire_lines=nw[5:0];
 reg [5:0] bank;
 reg [12:0] offset,bankbase;
 wire signed [31:0] part9[0:383];
 wire [63:0] stripes[0:47];
 // 48 路写口分成六组，每组的低四路与高四路成对交错。
 // 每拍输入的 4×128 位拆成 8×64 位。连续八个像素占一行，
 // 后八个像素交换存储体。读出后做相同交换，少用一半像素 BRAM。
 genvar b,t;
 generate for(b=0;b<48;b=b+1)begin:bank48
  reg pixel_we,filter_we;
  reg [31:0] filter_data;
  wire [127:0] channel_data=plane_bus[(b%4)*128+:128];
  wire second=bank[2]^(b%8>=4);
  reg high_slot;
  always @(posedge clk)if(rd9)high_slot<=rdpos[1];
  (* DONT_TOUCH="true" *) reg [8:0] pixel_addr,filter_addr;
  (* DONT_TOUCH="true" *) reg [63:0] bank_data;
  wire [12:0] packed_pos=bankbase+offset;
  always @(posedge clk)begin
   pixel_we<=load_act && bank[5:3]==(b/8);
   pixel_addr<={packed_pos[9:2],second};
   bank_data<=second ? channel_data[127:64] : channel_data[63:0];
   filter_we<=w_fire && w_bank==(b/4);
   filter_addr<=w_addr;
   filter_data<=w_data[(b%4)*32+:32];
  end
  // 尾行只允许模型实际存在的输入通道参与点积。
  wire [31:0] filter_out;
  reg lane_ok;
  always @(posedge clk)if(rd9)lane_ok<=(ci9!=nw-1 || b<tail_channels);
  v6_store #(.AW(9)) pixels0(clk,pixel_we,pixel_addr,bank_data[31:0],
    rd9,rdpos[9:1],stripes[b][31:0]);
  v6_store #(.AW(9)) pixels1(clk,pixel_we,pixel_addr,bank_data[63:32],
    rd9,rdpos[9:1],stripes[b][63:32]);
  wire [63:0] line=high_slot ? stripes[b^4] : stripes[b];
  assign pix[32*b+:32]=lane_ok ? line[31:0] : 32'd0;
  assign pix_upper[32*b+:32]=lane_ok ? line[63:32] : 32'd0;
  assign wts[32*b+:32]=lane_ok ? filter_out : 32'd0;
  v6_store #(.AW(9)) filters(clk,filter_we,filter_addr,filter_data,
    rd9,wtpos[8:0],filter_out);
 end endgenerate
 wire [447:0] stem_lo,stem_hi;
 wire [895:0] stem_data;
 v28_stem mapping(stem_pixels,stem_weights,stem_lo,stem_hi,stem_data);
 // 首层发出窗口与矩阵发出 BRAM 地址位于同一拍，下一拍操作数都已就绪。
 wire issue=stem ? stem_issue : rd9;
 // 将四个通道的部分和先在 18 位间隔的打包域归约，解包后再逐行累加。
 // 每组配独立控制寄存器，防止跨区域的有效信号成为高扇出路径。
 genvar z;
 generate for(b=0;b<12;b=b+1) begin: tree
   (* DONT_TOUCH="true" *) reg [6:0] first_ctl,valid_ctl;
   always @(posedge clk)begin
     first_ctl<={first_ctl[5:0],stem || ci9==0};
     if(!resetn||soft_reset)valid_ctl<=0;
     else valid_ctl<={valid_ctl[5:0],issue};
   end
   for(t=0;t<16;t=t+1)begin: dot
     wire [31:0] x0,x1,wt;
     for(z=0;z<4;z=z+1)begin: lanes
        assign x0[8*z+:8]=pix[32*(4*b+z)+8*(t/4)+:8];
        assign x1[8*z+:8]=pix_upper[32*(4*b+z)+8*(t/4)+:8];
        assign wt[8*z+:8]=wts[32*(4*b+z)+8*(t%4)+:8];
     end
     wire [31:0] left,right,common;
     if(b<7 && t%4<2)begin: shared
       assign left=stem ? stem_lo[64*b+32*(t%4)+:32] : x0;
       assign right=stem ? stem_hi[64*b+32*(t%4)+:32] : x1;
       assign common=stem ? stem_data[128*b+32*(t/4)+:32] : wt;
     end else begin: normal
       assign left=x0;assign right=x1;assign common=wt;
     end
     v28_dot u_dot(clk,first_ctl[6],valid_ctl[6],left,right,common,part9[b*32+t],part9[b*32+16+t]);
   end
 end endgenerate
 reg signed [23:0] psum0[0:191];
 reg signed [24:0] psum1[0:95],tail_sum[0:31];
 reg signed [25:0] psum2[0:31];

 generate for(t=0;t<32;t=t+1)begin:emit8
  assign sums[t*32+:32]=dotacc[t];
 end endgenerate
 integer z9;
 always @(posedge clk)begin
   if(!resetn||soft_reset)begin
     bank<=0;bankbase<=0;offset<=0;
     rdpos<=0;basepos<=0;wtpos<={2'b0,w_rbase};wtbase<={2'b0,w_rbase};ci9<=0;grp<=0;
     last_dot<=0;out_q<=0;exhausted<=0;
   end else begin
     if(load_act)begin
       if(offset==area-4)begin
         offset<=0;bank<=bank==44 ? 0 : bank+6'd4;
         if(bank==44)bankbase<=bankbase+area;
       end else offset<=offset+13'd4;
     end
     if(rd9)begin
       if(ci9==nw-1)begin
         ci9<=0;
         if(basepos==area-2)begin
           rdpos<=0;basepos<=0;wtbase<=wtbase+nw;wtpos<=wtbase+nw;
           if(grp==(cout>>2)-1)exhausted<=1;
           else grp<=grp+1;
         end else begin
           rdpos<=basepos+2;basepos<=basepos+2;wtpos<=wtbase;
         end
       end else begin ci9<=ci9+1;wtpos<=wtpos+1;rdpos<=rdpos+area;end
     end
   // 发地址、读操作数、拼接、乘法、两级部分和、借位修正、累加、四级归约。
   last_dot<={last_dot[9:0],stem ? stem_issue : rd9 && ci9==nw-1};
   group_delay[0]<=grp;
   for(z9=1;z9<11;z9=z9+1) group_delay[z9]<=group_delay[z9-1];
   // 每两组先相加。首层只有七组，第八组与最后四组都不计入。
   if(last_dot[7])for(z9=0;z9<192;z9=z9+1)
      psum0[z9]<=part9[(z9/32)*64+z9%32]+
          (stem && z9>=96 && z9<128 ? 32'sd0 : part9[(z9/32)*64+32+z9%32]);
   if(last_dot[8])for(z9=0;z9<96;z9=z9+1)
      psum1[z9]<=psum0[(z9/32)*64+z9%32]+psum0[(z9/32)*64+32+z9%32];
   if(last_dot[9])for(z9=0;z9<32;z9=z9+1)begin
      psum2[z9]<=psum1[z9]+psum1[z9+32];
      tail_sum[z9]<=stem ? 25'sd0 : psum1[z9+64];
   end
   if(v8)begin
     for(z9=0;z9<32;z9=z9+1)dotacc[z9]<=psum2[z9]+tail_sum[z9];
     g9<=group_delay[10];
   end
   out_q<=v8;
  end
 end
 // synthesis translate_off
 always @(posedge clk)if(resetn&&!soft_reset)begin
  if(rd9 && (rdpos>=1024 || wtpos[8:0]!=((w_rbase+ci9)&511) || rdpos[0] || area[1:0]!=0))
    $fatal(1,"V28 PW read range");
  if(load_act && (offset+bankbase>=1024 || bank>44 || area[1:0]!=0))$fatal(1,"V28 PW load range");
  if(w_fire && w_bank>11)$fatal(1,"V28 filter bank");
  if(rd9 && w_fire && w_addr==wtpos[8:0])$fatal(1,"V28 PW overwrite");
 end
 // synthesis translate_on
endmodule

module v6_store #(parameter AW=15)(
 input wire clk,we,input wire [AW-1:0] wa,input wire [31:0] din,
 input wire re,input wire [AW-1:0] ra,output wire [31:0] dout);
 xpm_memory_sdpram #(
  .ADDR_WIDTH_A(AW),.ADDR_WIDTH_B(AW),.BYTE_WRITE_WIDTH_A(32),
  .CLOCKING_MODE("common_clock"),.MEMORY_SIZE(32*(1<<AW)),
  .MEMORY_PRIMITIVE("block"),.READ_DATA_WIDTH_B(32),.WRITE_DATA_WIDTH_A(32),
  .READ_LATENCY_B(1),.WRITE_MODE_B("no_change"),.USE_MEM_INIT(0)
 ) store(.clka(clk),.clkb(clk),.ena(we),.wea(we),.addra(wa),.dina(din),
  .enb(re),.addrb(ra),.doutb(dout),.rstb(1'b0),.regceb(1'b1),.sleep(1'b0),
  .injectdbiterra(1'b0),.injectsbiterra(1'b0),.dbiterrb(),.sbiterrb());
endmodule
