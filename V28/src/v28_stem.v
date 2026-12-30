`timescale 1ns/1ps
// 首层映射到点卷积阵列。27 个 RGB 抽头补成 7 组，每组 4 个。
// 此时 DSP 的双乘输入改为相邻两个输出通道的权重，另一端共用一个像素。
// 只做重排。实际乘加与归约均在 v28_matrix 中完成。
module v28_stem(
 input wire [647:0] pixels,input wire [863:0] kernel,
 output wire [447:0] low,high,output wire [895:0] samples
);
 genvar b,z,j,p;
 generate for(b=0;b<7;b=b+1)begin:blocks
   for(z=0;z<4;z=z+1)begin:lanes
     localparam K=4*b+z;
     for(j=0;j<2;j=j+1)begin:pairs
       localparam A=64*b+32*j+8*z;
       if(K<27)begin
         assign low[A+:8]=kernel[32*K+16*j+:8];
         assign high[A+:8]=kernel[32*K+16*j+8+:8];
       end else begin
         assign low[A+:8]=0;assign high[A+:8]=0;
       end
     end
     for(p=0;p<4;p=p+1)begin:outputs
       localparam D=128*b+32*p+8*z;
       if(K<27)assign samples[D+:8]=pixels[216*((K%9)/3)+24*(p*2+K%3)+8*(K/9)+:8];
       else assign samples[D+:8]=0;
     end
   end
 end endgenerate
endmodule
