`timescale 1ns/1ps
// V28 八列融合深度卷积。一次取八个 HWC4 像素，步长一送八列、
// 步长二送四列。两个相邻窗口共享同一卷积核，故每个 DSP 处理两个位置。
// 两层按列缓存与左列历史只随成功取数移动，跨组不需要重置存储阵列。
module v28_dw(
 input wire clk,step,fire,stride2,relu,
 input wire [4:0] column, input wire [255:0] pixels,
 input wire [671:0] params,
 output wire valid,output wire [255:0] block
);
 (* ram_style="distributed" *) reg [255:0] buf1[0:31],buf2[0:31];
 wire [255:0] row[0:2];
 assign row[0]=buf2[column];
 assign row[1]=buf1[column];
 assign row[2]=pixels;
 reg [287:0] weights;
 // 每组依次 9 字卷积核、4 字偏置、4 字乘数、4 字右移量。
 // 系数跟踪同一组的窗口，切换通道时无需等待前一组量化完成。
 reg [383:0] coeff[0:7];
 reg [7:0] issue=0;
 integer j;
 always @(posedge clk)begin
   if(step)begin buf1[column]<=pixels;buf2[column]<=row[1];end
   weights<=params[287:0];coeff[0]<=params[671:288];
   for(j=1;j<8;j=j+1)coeff[j]<=coeff[j-1];
   issue<={issue[6:0],step&&fire};
 end
 wire [31:0] windows[0:71];
 genvar r,p,k,c;
 generate for(r=0;r<3;r=r+1)begin: rows
   reg [287:0] previous;
   wire [31:0] left=column==0 ? 32'b0 : previous[287:256];
   wire [319:0] normal={row[r][31:0],previous};
   wire [287:0] shrink={row[r],left};
   always @(posedge clk) if(step) previous<={row[r],left};
   for(p=0;p<8;p=p+1)begin: points
     for(k=0;k<3;k=k+1)begin: columns
       reg [31:0] tap;
       if(p<4)begin
         always @(posedge clk)if(step)
           tap<=stride2 ? shrink[(2*p+k)*32+:32] : normal[(p+k)*32+:32];
       end else begin
         always @(posedge clk)if(step)tap<=normal[(p+k)*32+:32];
       end
       assign windows[9*p+3*r+k]=tap;
     end
   end
 end endgenerate
 wire signed [15:0] products[0:287];
 generate for(p=0;p<8;p=p+2)begin: pairs
   for(c=0;c<4;c=c+1)begin: ch
     for(k=0;k<9;k=k+1)begin: taps
       wire signed [7:0] a=windows[9*p+k][8*c+:8];
       wire signed [7:0] b=windows[9*(p+1)+k][8*c+:8];
       wire signed [8:0] upper=$signed({b[7],b})-$signed({8'd0,a[7]});
       reg signed [24:0] packed_x;
       reg signed [7:0] w;
       (* use_dsp="yes" *) reg signed [32:0] mul;
       reg signed [15:0] lo,hi;
       always @(posedge clk)begin
         packed_x<={upper,{8{a[7]}},a};
         w<=weights[k*32+8*c+:8];
         mul<=packed_x*w;
         lo<=mul[15:0];
         hi<=mul[31:16]+{15'b0,mul[15]};
       end
       assign products[(4*p+c)*9+k]=lo;
       assign products[(4*p+4+c)*9+k]=hi;
     end
   end
 end endgenerate
 wire [31:0] valid_q;
 assign valid=valid_q[0];
 generate for(p=0;p<32;p=p+1)begin: lanes
   localparam integer L=p%4;
   reg signed [16:0] pair_sum[0:4];
   reg signed [17:0] four[0:2];
   reg signed [18:0] eight,last;
   reg signed [19:0] total;
   integer i;
   always @(posedge clk)begin
      for(i=0;i<4;i=i+1)pair_sum[i]<=products[9*p+2*i]+products[9*p+2*i+1];
      pair_sum[4]<=products[9*p+8];
      four[0]<=pair_sum[0]+pair_sum[1];
      four[1]<=pair_sum[2]+pair_sum[3];
      four[2]<=pair_sum[4];
      eight<=four[0]+four[1];last<=four[2];
      total<=eight+last;
   end
   v28_scale scale(clk,issue[7],relu,{{12{total[19]}},total},coeff[7][L*32+:32],
       coeff[7][128+L*32+:32],coeff[7][256+L*32+:6],valid_q[p],block[8*p+:8]);
 end endgenerate
 // synthesis translate_off
 always @(posedge clk)if(valid && valid_q!==32'hffffffff)$fatal(1,"V28 DW scale skew");
 // synthesis translate_on
endmodule
