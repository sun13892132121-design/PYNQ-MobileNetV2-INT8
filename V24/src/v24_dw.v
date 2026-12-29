`timescale 1ns/1ps
// 每次接收四个已量化的 PW 像素。按列组存两行，按行存前一组和左邻点。
// stride=1 延迟一组，利用右侧第一个像素拼齐四个 3x3 窗口。
// stride=2 当拍提交两列，使用左邻点与当前四点。流水停顿时禁止更新行缓存。
module v24_dw(
 input wire clk,step,active,stride2,
 input wire [5:0] column,input wire [127:0] pixels,
 input wire [287:0] weights, output wire [511:0] sums
);
 (* ram_style="distributed" *) reg [127:0] buf1[0:63],buf2[0:63];
 wire [127:0] row[0:2];
 assign row[0]=buf2[column];
 assign row[1]=buf1[column];
 assign row[2]=pixels;
 always @(posedge clk)if(step)begin
    buf1[column]<=pixels;
    buf2[column]<=row[1];
 end
 wire [31:0] windows[0:35];
 genvar r,p,k,c;
 generate for(r=0;r<3;r=r+1)begin: rows
    reg [159:0] previous;
    wire [31:0] left=column==0 ? 32'b0 : previous[159:128];
    wire [191:0] normal={row[r][31:0],previous};
    wire [159:0] shrink={row[r],left};
    always @(posedge clk)if(step) previous<={row[r],left};
    for(p=0;p<4;p=p+1)begin: points
      for(k=0;k<3;k=k+1)begin: columns
        reg [31:0] tap;
        if(p<2)begin
          always @(posedge clk) if(step)
            tap<=stride2 ? shrink[(2*p+k)*32+:32] : normal[(p+k)*32+:32];
        end else begin
          always @(posedge clk) if(step)tap<=normal[(p+k)*32+:32];
        end
        assign windows[9*p+3*r+k]=tap;
      end
    end
 end endgenerate
 // 与 stv[6] 对齐，乘法两拍，之后五级归约/输出，权重从当前 DW 组取。
 generate for(p=0;p<4;p=p+1)begin: lanes
   for(c=0;c<4;c=c+1)begin: channel
     reg signed [17:0] pair_sum[0:4];
     reg signed [18:0] four[0:2];
     reg signed [19:0] eight,last;
     reg signed [20:0] total,delay_sum;
     wire signed [15:0] products[0:8];
     for(k=0;k<9;k=k+1)begin: mult
       wire signed [7:0] x=windows[p*9+k][8*c+:8];
       wire signed [7:0] w=weights[k*32+8*c+:8];
       (* use_dsp="yes" *) reg signed [15:0] mul;
       reg signed [15:0] q;
       always @(posedge clk)begin
         if(active)mul<=x*w;
         q<=mul;
       end
       assign products[k]=q;
     end
     integer i;
     always @(posedge clk)begin
       for(i=0;i<4;i=i+1)pair_sum[i]<=products[2*i]+products[2*i+1];
       pair_sum[4]<=products[8];
       four[0]<=pair_sum[0]+pair_sum[1];
       four[1]<=pair_sum[2]+pair_sum[3];
       four[2]<=pair_sum[4];
       eight<=four[0]+four[1];last<=four[2];
       total<=eight+last;
       delay_sum<=total;
     end
     assign sums[(4*p+c)*32+:32]={{11{delay_sum[20]}},delay_sum};
   end
 end endgenerate
endmodule
