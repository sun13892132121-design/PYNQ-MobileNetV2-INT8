`timescale 1ns/1ps
// 共享 128 位读引擎。冻结的 DDR 命令至少 8 字节对齐。首层第二块从高半拍起读。
// 参数和 op004 可整拍交付，其余字段维持 V21 的双字/单字协议。
module v24_reader(
 input wire clk,resetn,cmd_valid,output wire cmd_ready,
 input wire [31:0] cmd_addr,cmd_words,output wire done,error,
 input wire allow_four,output wire [31:0] data,data_hi,output wire [63:0] upper,
 output wire pair,four,valid,input wire ready,
 output wire [31:0] araddr,output wire [7:0] arlen,output wire arvalid,input wire arready,
 input wire [127:0] rdata,input wire [1:0] rresp,input wire rlast,rvalid,output wire rready
);
 wire [127:0] beat;
 wire [3:0] keep;
 wire end_beat,whole_ready;
 reg high;
 wire bad=cmd_addr[2:0]!=0 || cmd_words==0 || cmd_words>65536;
 // 仅在实际需要的半拍前加两个占位字，计数器不把占位字记入读流量。
 wire [31:0] padded=bad ? 0 : cmd_words+{30'd0,cmd_addr[3],1'b0};
 weight_reader u_axi(clk,resetn,cmd_valid,cmd_ready,{cmd_addr[31:4],4'b0},padded,
     done,error,beat,keep,end_beat,valid,whole_ready,
     araddr,arlen,arvalid,arready,rdata,rresp,rlast,rvalid,rready);
 assign {data_hi,data}=high ? beat[127:64] : beat[63:0];
 assign upper=beat[127:64];
 assign pair=high ? keep[3] : keep[1];
 assign four=allow_four && !high && (&keep);
 assign whole_ready=ready && (four || high || !keep[2]);
 always @(posedge clk) begin
  if(!resetn) high<=0;
  else if(cmd_valid && cmd_ready) high<=cmd_addr[3];
  else if(valid && ready) high<=!whole_ready;
 end
endmodule
