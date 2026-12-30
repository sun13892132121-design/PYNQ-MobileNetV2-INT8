`timescale 1ns/1ps
// 固定 INT8 卷积使用精确的 26 x 31 位乘法。最大 1280*128*128 加上
// 受入口检查的偏置仍在有符号 26 位内。FC 与残差继续用原 32 位量化器。
// 右移量 33..53，因此只在绝对值的第 32 位以上做动态移位，不丢舍入位。
// 负数和正数均取最近整数，恰好半格时远离 0。ReLU 在本级饱和后生效。
module v28_scale(
 input wire clk, enable, relu,
 input wire signed [31:0] acc,bias,
 input wire [31:0] multiplier, input wire [5:0] shift,
 output wire valid,output reg [7:0] result
);
 reg [6:0] pipe;
 reg [6:0] activation;
 reg signed [25:0] x;
 reg signed [16:0] lo,hi;
 (* use_dsp="yes" *) reg signed [42:0] pl,ph;
 reg signed [56:0] product;
 reg [56:0] mag;
 reg neg3,neg4,neg5;
 reg [4:0] q0,q1,q2,q3,q4;
 reg [24:0] partial;
 reg [24:0] rounded;
 wire signed [32:0] added=acc+bias;
 assign valid=pipe[6];
 initial pipe=0;
 always @(posedge clk)begin
   pipe<={pipe[5:0],enable};
   activation<={activation[5:0],relu};
   if(enable)begin
     x<=added[25:0];
     lo<={1'b0,multiplier[15:0]};hi<={2'b00,multiplier[30:16]};
     q0<=shift[4:0]-1'b1;
   end
   if(pipe[0])begin pl<=x*lo;ph<=x*hi;q1<=q0;end
   if(pipe[1])begin product<={{14{pl[42]}},pl}+{ph[40:0],16'b0};q2<=q1;end
   if(pipe[2])begin
     mag<=product[56] ? -product : product;neg3<=product[56];q3<=q2;
   end
   if(pipe[3])begin
     partial<=mag[56:32]>>{q3[4:3],3'b000};q4<=q3;neg4<=neg3;
   end
   if(pipe[4])begin
     rounded<=((partial>>q4[2:0])+25'd1)>>1;neg5<=neg4;
   end
   if(pipe[5])begin
     if(neg5 && activation[5])result<=0;
     else if(|rounded[24:7])result<=neg5 ? 8'h81 : 8'h7f;
     else result<=neg5 ? -rounded[7:0] : rounded[7:0];
   end
 end
 // synthesis translate_off
 reg signed [63:0] refmul;
 reg [63:0] refabs;
 reg [63:0] refval;
 reg [7:0] golden[0:6];
 integer j;
 always @(posedge clk)begin
    if(enable)begin
      if(added[32:25]!={8{added[25]}} || multiplier[31] || !multiplier ||
          shift<33 || shift>53)$fatal(1,"V28 requant range");
      refmul=$signed(added)*$signed(multiplier);
      refabs=refmul<0 ? -refmul : refmul;
      refval=(refabs+(64'd1<<(shift-1)))>>shift;
      golden[0]<=(relu && refmul<0)?0:refmul<0 ? (refval>127 ? 8'h81 : -refval[7:0]) :
                                              (refval>127 ? 8'h7f : refval[7:0]);
    end
    for(j=1;j<7;j=j+1)golden[j]<=golden[j-1];
    if(valid && result!==golden[6])$fatal(1,"V28 full precision rounding mismatch");
 end
 // synthesis translate_on
endmodule
