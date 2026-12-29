`timescale 1ns/1ps
// V24 同一调度入口。首个深度卷积与融合卷积共用四窗口单元。
// 残差和池化经独立窄流水线，四字并行读取，无需先写入卷积输入缓存。
module v24_engine(
 input wire clk,resetn,soft_reset,arm,output wire m_four,output wire [63:0] m_upper,
 input wire direct_dw,residual,pool,tap_valid,
 input wire [12:0] tap_addr,b_base,input wire [127:0] tap_data,
 input wire [15:0] frame_out_words,input wire s_four,input wire [63:0] s_upper,
 input wire [31:0] s_data,s_hi,input wire s_pair,output wire take_two,input wire [3:0] s_keep,
 input wire s_last,s_valid,output wire s_ready,
 output wire [31:0] m_data,m_hi,output wire m_pair,output wire [3:0] m_keep,
 output wire m_last,m_valid,input wire m_ready,
 output wire [31:0] status,run_cycles,stall_cycles,tx_words,error_code
);
 wire side=residual || pool;
 wire c_take,c_ready,c_pair,c_four,c_last,c_valid,b_ready,b_valid,b_last;
 wire [127:0] c_result,b_result;
 wire [31:0] cs,cr,ct,cw,ce,bs,br,bt,bw,be;
 cnn_axis_wrapper core(
  .clk(clk),.resetn(resetn),.soft_reset(soft_reset),.arm(arm && !side),.direct_dw(direct_dw),
  .frame_out_words(frame_out_words),.s_four(s_four),.s_upper(s_upper),
  .s_data(s_data),.s_hi(s_hi),.s_pair(s_pair),.take_two(c_take),.s_keep(s_keep),
  .s_last(s_last),.s_valid(s_valid && !side),.s_ready(c_ready),
  .m_data(c_result[31:0]),.m_hi(c_result[63:32]),.m_pair(c_pair),.m_four(c_four),.m_upper(c_result[127:64]),
  .m_keep(),.m_last(c_last),.m_valid(c_valid),.m_ready(m_ready && !side),
  .status(cs),.run_cycles(cr),.stall_cycles(ct),.tx_words(cw),
  .error_code(ce),.core_cycles(),.load_cycles(),.tx_cycles(),.rx_words(),.argmax(),.job_count()
 );
 v24_bypass bypass(
  .clk(clk),.resetn(resetn),.clear(soft_reset),.arm(arm && side),.residual(residual),
  .tap_valid(tap_valid),.tap_addr(tap_addr),.b_base(b_base),.tap_data(tap_data),
  .out_count(frame_out_words),.s_valid(s_valid && side),.s_four(s_four),.s_pair(s_pair),
  .s_last(s_last),.s_block({s_upper,s_hi,s_data}),.s_ready(b_ready),
  .m_valid(b_valid),.m_last(b_last),.m_ready(m_ready && side),.m_block(b_result),
  .status(bs),.run_cycles(br),.stall_cycles(bt),.tx_words(bw),.error_code(be)
 );
 assign s_ready=side ? b_ready : c_ready;
 assign take_two=side ? s_four : c_take;
 assign {m_upper,m_hi,m_data}=side ? b_result : c_result;
 assign {m_pair,m_four,m_last,m_valid}=side ? {residual,residual,b_last,b_valid} :
                                                {c_pair,c_four,c_last,c_valid};
 assign m_keep=4'hf;
 assign {status,run_cycles,stall_cycles,tx_words,error_code}=side ? {bs,br,bt,bw,be} : {cs,cr,ct,cw,ce};
endmodule
