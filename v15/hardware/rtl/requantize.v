`timescale 1ns/1ps
// INT32累加×正31位倍率。五级流水分开绝对值与64位舍入移位，降低100MHz时序压力。
module requantize(
 input wire clk,resetn,in_valid,input wire signed[31:0]acc,input wire[31:0]multiplier,input wire[5:0]shift,input wire clip8,
 output reg out_valid,output reg signed[31:0]result
);
 // Register coefficient lookup and addition separately from multiplication.
 reg v0,c0;
 reg signed [31:0] acc0,mult0;
 reg [5:0] s0;
 always @(posedge clk)begin
  v0<=resetn&&in_valid;
  if(in_valid)begin acc0<=acc;mult0<=multiplier;s0<=shift;c0<=clip8;end
 end
 reg v1,v2,v3,c1,c2,c3,n2,n3;reg signed[63:0]p1;reg[63:0]a2,mag3;reg[5:0]s1,s2;
 wire[63:0]half2=64'd1<<(s2-1'b1);
 wire signed[63:0]signed3=n3?-$signed(mag3):$signed(mag3);
 always @(posedge clk)begin
  if(!resetn)begin v1<=0;v2<=0;v3<=0;out_valid<=0;p1<=0;a2<=0;mag3<=0;s1<=1;s2<=1;c1<=0;c2<=0;c3<=0;n2<=0;n3<=0;result<=0;end
  else begin
   v1<=v0;v2<=v1;v3<=v2;out_valid<=v3;
   if(v0)begin p1<=acc0*mult0;s1<=s0;c1<=c0;end
   if(v1)begin a2<=p1[63]?(~p1+64'd1):p1;s2<=s1;n2<=p1[63];c2<=c1;end
   if(v2)begin mag3<=(a2+half2)>>s2;n3<=n2;c3<=c2;end
   if(v3)begin
    if(c3)begin
     if(signed3>64'sd127)result<=32'sd127;else if(signed3< -64'sd127)result<=-32'sd127;else result<=signed3[31:0];
    end else begin
     if(signed3>64'sd2147483647)result<=32'sh7fffffff;else if(signed3< -64'sd2147483648)result<=32'sh80000000;else result<=signed3[31:0];
    end
   end
  end
 end
endmodule
