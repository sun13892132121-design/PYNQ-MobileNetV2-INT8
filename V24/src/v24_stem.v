`timescale 1ns/1ps
// V24 首层右半窗。权重按输入通道、行、列、输出通道存放，最低字节对应 0 号。
// 首层两列使用同一套权重。与左列一样，在 valid 之前至少一拍锁定系数。
// 每对输出共享一个有符号输入像素，权重双乘使用已有的符号校正电路。
module v24_stem(
 input wire clk,valid,input wire [287:0] taps,
 input wire [863:0] weights,output wire [127:0] sums
);
 wire signed [15:0] product [0:107];
 genvar k,pair,lane;
 generate for(k=0;k<27;k=k+1)begin:tap
   for(pair=0;pair<2;pair=pair+1)begin:outputs
     localparam integer pos=k*4+pair*2;
     v21_kernel_pair packed_mac (
       .clk(clk), .valid(valid), .stem_en(1'b1),
       .pixel(taps[32*(k%9)+8*(k/9)+:8]),
       .weight_lo(weights[8*pos+:8]), .weight_hi(weights[8*pos+8+:8]),
       .prod_lo(product[pos]), .prod_hi(product[pos+1])
     );
   end
 end endgenerate

 // 两拍乘法和符号恢复，五拍加法树。气泡由左列的 stv 同时屏蔽。
 generate for(lane=0;lane<4;lane=lane+1)begin:reduce
   reg signed [17:0] s2[0:13];
   reg signed [19:0] s4[0:6];
   reg signed [20:0] s8[0:3];
   reg signed [21:0] s16[0:1];
   reg signed [22:0] s27;
   integer i;
   always @(posedge clk)begin
     for(i=0;i<13;i=i+1) s2[i]<=product[8*i+lane]+product[8*i+4+lane];
     s2[13]<=product[104+lane];
     for(i=0;i<7;i=i+1) s4[i]<=s2[2*i]+s2[2*i+1];
     for(i=0;i<3;i=i+1) s8[i]<=s4[2*i]+s4[2*i+1];
     s8[3]<=s4[6];
     s16[0]<=s8[0]+s8[1];
     s16[1]<=s8[2]+s8[3];
     s27<=s16[0]+s16[1];
   end
   assign sums[32*lane+:32]={{9{s27[22]}},s27};
 end endgenerate
endmodule
