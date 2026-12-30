`timescale 1ns/1ps
// 每个单元计算 4 个输入通道、2 个像素、1 个输出通道。
// 打包间隔为 18 位。四个 INT8 乘积和界于 -65024 与 65536 之间，
// 可以先做两级合并，再一次性补回低半部的借位。不能把整层都压在 18 位内。
module v28_dot(
 input wire clk,first,valid,
 input wire [31:0] x0,x1,weight,
 output wire signed [31:0] sum0,sum1
);
 wire signed [35:0] prod[0:3];
 genvar i;
 generate for(i=0;i<4;i=i+1) begin: lane
    reg signed [7:0] lo,hi,wt,wq;
    reg signed [26:0] pair_in;
    wire signed [8:0] adjusted=$signed({hi[7],hi})-$signed({8'd0,lo[7]});
    (* use_dsp="yes" *) reg signed [34:0] product;
    always @(posedge clk) begin
       lo<=x0[i*8+:8];hi<=x1[i*8+:8];wt<=weight[i*8+:8];
       pair_in<={adjusted,{10{lo[7]}},lo};wq<=wt;
       product<=pair_in*wq;
    end
    assign prod[i]={product[34],product};
 end endgenerate
 (* use_dsp="no" *) reg signed [35:0] p0,p1,packed_sum;
 reg signed [17:0] part0,part1;
 // 全部合法层最多 1280 输入通道，每组累计至多 160 项，23 位有符号累加安全。
 (* use_dsp="no" *) reg signed [22:0] a0,a1;
 always @(posedge clk) begin
    p0<=prod[0]+prod[1]; p1<=prod[2]+prod[3];
    packed_sum<=p0+p1;
    part0<=packed_sum[17:0];
    part1<=packed_sum[35:18]+{17'b0,packed_sum[17]};
    if(valid)begin
       a0<=(first?23'sd0:a0)+part0;
       a1<=(first?23'sd0:a1)+part1;
    end
 end
 assign sum0={{9{a0[22]}},a0};
 assign sum1={{9{a1[22]}},a1};
endmodule
