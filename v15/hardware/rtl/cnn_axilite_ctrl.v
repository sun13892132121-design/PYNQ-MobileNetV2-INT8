`timescale 1ns/1ps
// AXI4-Lite控制寄存器。AW与W分别捕获，支持两通道不同时到达；响应保持到READY。
module cnn_axilite_ctrl(
 input wire clk,resetn,
 input wire [5:0] s_axi_awaddr,input wire s_axi_awvalid,output wire s_axi_awready,
 input wire [31:0] s_axi_wdata,input wire [3:0] s_axi_wstrb,input wire s_axi_wvalid,output wire s_axi_wready,
 output wire [1:0] s_axi_bresp,output reg s_axi_bvalid,input wire s_axi_bready,
 input wire [5:0] s_axi_araddr,input wire s_axi_arvalid,output wire s_axi_arready,
 output reg [31:0] s_axi_rdata,output wire [1:0] s_axi_rresp,output reg s_axi_rvalid,input wire s_axi_rready,
 output reg soft_reset,arm,
 input wire [31:0] status,core_cycles,run_cycles,load_cycles,tx_cycles,stall_cycles,rx_words,tx_words,argmax,error_code,job_count
);
 reg aw_pending,w_pending;reg[5:0]awaddr;reg[31:0]wdata;reg[3:0]wstrb;
 assign s_axi_awready=!aw_pending&&!s_axi_bvalid;
 assign s_axi_wready=!w_pending&&!s_axi_bvalid;
 assign s_axi_bresp=2'b00;assign s_axi_rresp=2'b00;assign s_axi_arready=!s_axi_rvalid;
 function [31:0] readreg;input[5:0]addr;
  begin case(addr[5:2])
   0:readreg=0;1:readreg=status;2:readreg=core_cycles;3:readreg=run_cycles;
   4:readreg=load_cycles;5:readreg=tx_cycles;6:readreg=stall_cycles;7:readreg=rx_words;
   8:readreg=tx_words;9:readreg=argmax;10:readreg=error_code;11:readreg=job_count;
   12:readreg=32'h000f0013;default:readreg=0;
  endcase end
 endfunction
 always @(posedge clk) begin
  if(!resetn)begin aw_pending<=0;w_pending<=0;s_axi_bvalid<=0;s_axi_rvalid<=0;s_axi_rdata<=0;soft_reset<=0;arm<=0;awaddr<=0;wdata<=0;wstrb<=0;end
  else begin
   soft_reset<=0;arm<=0;
   if(s_axi_bvalid&&s_axi_bready)s_axi_bvalid<=0;
   if(s_axi_awvalid&&s_axi_awready)begin aw_pending<=1;awaddr<=s_axi_awaddr;end
   if(s_axi_wvalid&&s_axi_wready)begin w_pending<=1;wdata<=s_axi_wdata;wstrb<=s_axi_wstrb;end
   if(aw_pending&&w_pending&&!s_axi_bvalid)begin
    aw_pending<=0;w_pending<=0;s_axi_bvalid<=1;
    if(awaddr[5:2]==0 && wstrb[0])begin soft_reset<=wdata[0];arm<=wdata[1];end
   end
   if(s_axi_rvalid&&s_axi_rready)s_axi_rvalid<=0;
   if(s_axi_arvalid&&s_axi_arready)begin s_axi_rdata<=readreg(s_axi_araddr);s_axi_rvalid<=1;end
  end
 end
endmodule
