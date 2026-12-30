`timescale 1ns/1ps
// V28 同一调度入口。首个深度卷积与融合卷积共用八窗口单元。
// 残差和池化经独立窄流水线，四字并行读取，无需先写入卷积输入缓存。
module v28_engine(
 input wire w_fire,w_available,input wire [8:0] w_addr,w_rbase,
 input wire raw300,input wire [1:0] band,
 input wire gray_we,input wire [1:0] gray_bank,input wire [6:0] gray_row,
 input wire [4:0] gray_col,input wire [63:0] gray_value,
 input wire [3:0] w_bank,input wire [127:0] w_data,
 output wire retire,output wire [5:0] retire_lines,
 input wire clk,resetn,soft_reset,arm,output wire m_four,output wire [63:0] m_upper,
 input wire stem,fc,direct_dw,residual,pool,tap_valid,s_eight,
 output wire m_eight,output wire [127:0] m_ext,
 input wire [12:0] tap_addr,b_base,tap_step,input wire [511:0] tap_data,
 input wire [15:0] frame_out_words,input wire s_four,input wire [63:0] s_upper,
 input wire s_planes,input wire [383:0] s_extra,
 input wire [31:0] s_data,s_hi,input wire s_pair,output wire take_two,input wire [3:0] s_keep,
 input wire s_last,s_valid,output wire s_ready,
 output wire [31:0] m_data,m_hi,output wire m_pair,output wire [3:0] m_keep,
 output wire m_last,m_valid,input wire m_ready,
 output wire [31:0] status,run_cycles,stall_cycles,tx_words,error_code
);
 wire side=residual||pool;
 wire conv=!side&&!stem&&!fc;
 wire c_take,c_ready,c_eight,c_last,c_valid,b_ready,b_valid,b_last;
 wire f_ready,f_take,f_valid,f_last,k_ready,k_valid,k_last;
 wire [255:0] c_result;
 wire [127:0] b_result,f_result;
 wire [31:0] k_result;
 wire [31:0] cs,cr,ct,cw,ce,bs,br,bt,bw,be,fs,fr,ft,fw,fe,ks,kr,kt,kw,ke;
 wire [511:0] bus_data={s_extra,s_upper,s_hi,s_data};
 wire stem_issue,stem_valid;
 wire [647:0] stem_pixels;
 wire [863:0] stem_weights;
 wire [1023:0] stem_sums;
 cnn_axis_wrapper core(
  .stem(stem),.stem_issue(stem_issue),.stem_pixels(stem_pixels),
  .stem_weights(stem_weights),.stem_valid(stem_valid),.stem_sums(stem_sums),
  .w_fire(w_fire),.w_available(w_available),.w_addr(w_addr),.w_rbase(w_rbase),
  .w_bank(w_bank),.w_data(w_data),.retire(retire),.retire_lines(retire_lines),
  .clk(clk),.resetn(resetn),.soft_reset(soft_reset),.arm(arm&&conv),.direct_dw(direct_dw),
  .frame_out_words(frame_out_words),.s_four(s_four),.s_eight(s_eight),.s_planes(s_planes),
  .bus_data(bus_data),.s_pair(s_pair),.take_two(c_take),
  .s_last(s_last),.s_valid(s_valid&&conv),.s_ready(c_ready),
  .m_block(c_result),.m_eight(c_eight),.m_last(c_last),.m_valid(c_valid),.m_ready(m_ready&&conv),
  .status(cs),.run_cycles(cr),.stall_cycles(ct),.tx_words(cw),.error_code(ce));
 v28_front front(raw300,band,gray_we,gray_bank,gray_row,gray_col,gray_value,
  stem_issue,stem_pixels,stem_weights,stem_valid,stem_sums,clk,resetn,soft_reset,arm&&stem,s_valid&&stem,s_last,s_pair,s_four,bus_data[127:0],
  f_ready,f_take,f_valid,f_last,m_ready&&stem,f_result,fs,fr,ft,fw,fe);
 v28_fc classifier(clk,resetn,soft_reset,arm&&fc,s_valid&&fc,s_last,s_four,bus_data[127:0],
  k_ready,k_valid,k_last,m_ready&&fc,k_result,ks,kr,kt,kw,ke);
 v28_bypass bypass(
  .clk(clk),.resetn(resetn),.clear(soft_reset),.arm(arm && side),.residual(residual),
  .tap_valid(tap_valid),.tap_addr(tap_addr),.tap_step(tap_step),.b_base(b_base),.tap_data(tap_data),
  .out_count(frame_out_words),.s_valid(s_valid && side),.s_four(s_four),.s_pair(s_pair),
  .s_last(s_last),.s_block({s_upper,s_hi,s_data}),.s_ready(b_ready),
  .m_valid(b_valid),.m_last(b_last),.m_ready(m_ready && side),.m_block(b_result),
  .status(bs),.run_cycles(br),.stall_cycles(bt),.tx_words(bw),.error_code(be)
 );

 assign s_ready=side?b_ready:stem?f_ready:fc?k_ready:c_ready;
 assign take_two=stem?f_take:conv?c_take:s_four;
 assign {m_upper,m_hi,m_data}=side?b_result:stem?f_result:fc?{96'b0,k_result}:c_result[127:0];
 assign m_ext=c_result[255:128];
 assign m_eight=conv&&c_eight;
 assign m_pair=residual||stem||conv;
 assign m_four=m_pair;
 assign {m_last,m_valid}=side?{b_last,b_valid}:stem?{f_last,f_valid}:fc?{k_last,k_valid}:{c_last,c_valid};
 assign m_keep=15;
 assign {status,run_cycles,stall_cycles,tx_words,error_code}=side ? {bs,br,bt,bw,be} :
    stem ? {fs,fr,ft,fw,fe} : fc ? {ks,kr,kt,kw,ke} : {cs,cr,ct,cw,ce};
endmodule
