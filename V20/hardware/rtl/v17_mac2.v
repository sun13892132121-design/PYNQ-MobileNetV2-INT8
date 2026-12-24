 `timescale 1ns/1ps
// Two exact signed INT8 multiplies with one shared weight. Lower-product
// sign borrow is corrected BEFORE accumulation. DSP gets a signed 25x8.
// Each lane sums at most 1280/4 terms, so 320*16384 fits signed 24 bits.
module v17_mac2(
 input wire clk, first, valid,
 input wire signed [7:0] lo,hi,wt,
 output wire signed [31:0] sum0,sum1);
 reg signed [7:0] a,b,wq;
 // Preserve the existing weight input register outside the multiplier.
 (* DONT_TOUCH="true" *) reg signed [7:0] w;
 reg signed [24:0] pair_in;
 (* use_dsp="yes" *) reg signed [32:0] product;
 reg signed [15:0] prod0,prod1;
 (* use_dsp="no" *) reg signed [23:0] acc0,acc1;
 wire signed [8:0] hi_adjusted=$signed({b[7],b})-$signed({8'd0,a[7]});
 always @(posedge clk)begin
   a<=lo;b<=hi;w<=wt;
   pair_in<={hi_adjusted,{8{a[7]}},a}; wq<=w;
   product<=pair_in*wq;
   prod0<=product[15:0];
   prod1<=product[31:16]+{15'd0,product[15]};
   if(valid)begin
     acc0<=(first?24'sd0:acc0)+{{8{prod0[15]}},prod0};
     acc1<=(first?24'sd0:acc1)+{{8{prod1[15]}},prod1};
   end
 end
 assign sum0={{8{acc0[23]}},acc0};
 assign sum1={{8{acc1[23]}},acc1};
endmodule
