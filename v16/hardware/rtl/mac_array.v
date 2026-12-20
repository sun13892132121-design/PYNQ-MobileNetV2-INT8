`timescale 1ns/1ps
// 4路共享激活的乘法阵列。Conv只使用激活低8位符号扩展；FC使用18位GAP有效和。
// 四个乘积均为26位有符号数，随后在引擎中以INT32累加。无浮点运算。
module mac_array #(parameter LANES=4)(
 input wire signed [17:0] activation,
 input wire [LANES*8-1:0] weights,
 output wire [LANES*26-1:0] products
);
 genvar k;
 generate for(k=0;k<LANES;k=k+1) begin: lanes
   wire signed [7:0] w=$signed(weights[k*8+:8]);
   wire signed [25:0] p=activation*w;
   assign products[k*26+:26]=p;
 end endgenerate
endmodule
