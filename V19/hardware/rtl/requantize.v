// V16: exact signed INT32 rescale. 8 stages, 1 result per clock.
// Four 17x17 multiplies reconstruct the signed 64-bit product exactly.
// Rounding is ties away from zero; only the last stage may saturate.
`timescale 1ns/1ps
module requantize(
 input wire clk,resetn,in_valid,input wire signed[31:0]acc,input wire[31:0]multiplier,input wire[5:0]shift,input wire clip8,
 output reg out_valid,output reg signed[31:0]result
);
 reg [6:0] valid, clip;
 reg [5:0] s0,s1,s2,s3,s4,s5;
 reg signed [16:0] al,ah,bl,bh;
 (* use_dsp="yes" *) reg signed [33:0] ll,lh,hl,hh;
 reg signed [63:0] lo,hi,p;
 reg [63:0] magnitude,rounded,scaled;
 reg neg4,neg5,neg6;
 wire [63:0] half4=64'd1<<(s4-1'b1);
 wire [31:0] signed_value=neg6 ? (~scaled[31:0]+32'd1) : scaled[31:0];
 always @(posedge clk) begin
  if(!resetn)begin valid<=0;out_valid<=0;result<=0;end
  else begin
   valid<={valid[5:0],in_valid};
   clip<={clip[5:0],clip8};
   out_valid<=valid[6];
   if(in_valid)begin
    al<={1'b0,acc[15:0]};ah<={acc[31],acc[31:16]};
    bl<={1'b0,multiplier[15:0]};bh<={multiplier[31],multiplier[31:16]};
    s0<=shift;
   end
   if(valid[0])begin
    ll<=al*bl; lh<=al*bh; hl<=ah*bl; hh<=ah*bh;
    s1<=s0;
   end
   if(valid[1])begin
    lo<={{30{ll[33]}},ll}+{{14{lh[33]}},lh,16'b0};
    hi<={{14{hl[33]}},hl,16'b0}+{hh[31:0],32'b0};
    s2<=s1;
   end
   if(valid[2])begin p<=lo+hi;s3<=s2;end
   if(valid[3])begin magnitude<=p[63] ? (~p+64'd1) : p;neg4<=p[63];s4<=s3;end
   if(valid[4])begin rounded<=magnitude+half4;neg5<=neg4;s5<=s4;end
   if(valid[5])begin scaled<=rounded>>s5;neg6<=neg5;end
   if(valid[6])begin
    if(clip[6] && |scaled[63:7])result<=neg6 ? -32'sd127 : 32'sd127;
    else if(|scaled[63:31])result<=neg6 ? 32'sh80000000 : 32'sh7fffffff;
    else result<=signed_value;
   end
  end
 end
endmodule
