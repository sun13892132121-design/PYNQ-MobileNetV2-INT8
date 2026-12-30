`timescale 1ns/1ps
// V28 参数专用 AXI4 INCR 读端。地址按 16 字节对齐，长度单位为 32 位字。
// 一个 ID 有序返回，每个突发不跨 128 字节。与 W16 一样预留 1 KiB 返回缓存。
// 末拍只分发 keep 标出的低位字。外部必须等 done && !error 才可启用本包参数。
module weight_reader(
 input wire clk,resetn,cmd_valid, output wire cmd_ready,
 input wire [31:0] cmd_addr,cmd_words, output reg done,error,
 output wire [127:0] data,output wire [3:0] keep, output wire last,valid,input wire ready,
 output wire [31:0] araddr,output wire [7:0] arlen,output wire arvalid,input wire arready,
 input wire [127:0] rdata,input wire [1:0] rresp,input wire rlast,rvalid,output wire rready
);
 reg active,fault,full;
 reg [31:0] addr;
 reg [16:0] left;
 reg [14:0] pending;
 reg [2:0] rpos;
 reg [6:0] reserved,received,fetched;
 (* ram_style="distributed" *) reg [127:0] fifo [0:63];
 reg [127:0] holding;
 wire [16:0] room=17'd65536-{1'b0,cmd_addr[17:2]};
 wire bad=cmd_addr[3:0]!=0 || !cmd_words || cmd_words>65536 ||
          ((&cmd_addr[31:18]) && cmd_words[16:0]>room);
 wire [3:0] space_left=4'd8-{1'b0,addr[6:4]};
 wire [3:0] burst=pending<space_left ? pending[3:0] : space_left;
 wire [6:0] used=reserved-fetched;
 assign cmd_ready=resetn && !active;
 assign araddr=addr;
 assign arlen={4'b0,burst}-8'd1;
 assign arvalid=active && pending!=0 && used<=56;
 assign rready=active && received!=reserved;
 wire expected_end=(&rpos) || (pending==0 && received+7'd1==reserved);
 assign valid=full;
 assign data=holding;
 assign last=full && left<=4;
 assign keep=!full ? 4'b0 : left>=4 ? 4'b1111 : left==3 ? 4'b0111 :
             left==2 ? 4'b0011 : 4'b0001;
 wire refill=!full || ready;
 always @(posedge clk) begin
  if(!resetn) begin
   active<=0;done<=0;error<=0;fault<=0;full<=0;
   addr<=0;pending<=0;left<=0;rpos<=0;reserved<=0;received<=0;fetched<=0;
  end else begin
   done<=0;error<=0;
   if(cmd_valid && cmd_ready) begin
    active<=!bad;done<=bad;error<=bad;fault<=0;full<=0;
    addr<=cmd_addr;left<=cmd_words[16:0];
    pending<=cmd_words[16:2]+{14'b0,|cmd_words[1:0]};
    rpos<=cmd_addr[6:4];reserved<=0;received<=0;fetched<=0;
   end else if(active) begin
    if(arvalid && arready) begin
     addr<={addr[31:7]+25'd1,7'b0};
     pending<=pending-burst;reserved<=reserved+burst;
    end
    if(rvalid && rready) begin
     fifo[received[5:0]]<=rdata;
     received<=received+7'd1;rpos<=rpos+3'd1;
     if(rresp!=0 || rlast!=expected_end) fault<=1;
    end
    if(refill) begin
     full<=fetched!=received;
     if(fetched!=received) begin
      holding<=fifo[fetched[5:0]];fetched<=fetched+7'd1;
     end
    end
    if(full && ready) begin
     if(last) begin active<=0;done<=1;error<=fault;full<=0;end
     else left<=left-17'd4;
    end
   end
  end
 end
endmodule
