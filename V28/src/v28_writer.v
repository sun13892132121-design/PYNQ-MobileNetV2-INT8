`timescale 1ns/1ps
// 全网仅最后一包写 DDR，19 个原始分数及 argmax，共 80 字节。
// 五个对齐单拍，AW 与 W 分别握手。收到 B 后才允许下一拍。错误时排空剩余数据。
module v28_writer(
 input wire clk, resetn,cmd_valid, output wire cmd_ready,
 input wire [31:0] cmd_addr,cmd_words,output reg done,error,
 input wire [31:0] data,input wire valid,output wire ready,
 output reg [31:0] awaddr,output wire [7:0] awlen,output reg awvalid,input wire awready,
 output reg [127:0] wdata,output wire [15:0] wstrb,output wire wlast,output reg wvalid,
 input wire wready,input wire [1:0] bresp,input wire bvalid,output wire bready
);
 reg active,pending,fault;
 reg [1:0] slot;
 reg [2:0] index;
 assign cmd_ready=resetn && !active;
 assign ready=active && !pending;
 assign awlen=0;
 assign wstrb=16'hffff;
 assign wlast=1'b1;
 assign bready=pending && !awvalid && !wvalid;
 always @(posedge clk) begin
  if(!resetn) begin
   active<=0;pending<=0;fault<=0;slot<=0;index<=0;done<=0;error<=0;
   awaddr<=0;awvalid<=0;wvalid<=0;wdata<=0;
  end else begin
   done<=0;error<=0;
   if(cmd_valid && cmd_ready) begin
    if(cmd_words!=20 || cmd_addr[3:0]!=0 || cmd_addr>32'h7fefffb0 || cmd_addr<32'h00100000) begin
     done<=1;error<=1;
    end else begin active<=1;fault<=0;awaddr<=cmd_addr;index<=0;slot<=0;end
   end
   if(valid && ready) begin
    wdata[slot*32+:32]<=data;
    slot<=slot+1'b1;
    if(slot==3) begin awvalid<=1;wvalid<=1;pending<=1;end
   end
   if(awvalid && awready) awvalid<=0;
   if(wvalid && wready) wvalid<=0;
   if(bready && bvalid) begin
    pending<=0;fault<=fault || (bresp!=0);
    if(index==4) begin active<=0;done<=1;error<=fault || (bresp!=0);end
    else begin index<=index+1'b1;awaddr<=awaddr+32'd16;end
   end
  end
 end
endmodule
