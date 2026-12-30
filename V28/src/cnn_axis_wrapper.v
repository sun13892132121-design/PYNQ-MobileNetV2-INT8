`timescale 1ns/1ps
// V28 固定 387 包整网的点卷积、融合深度卷积与第一个独立 DW。
// 头字保留原协议。每 4 个系数从一拍 DDR 读出，行、列和通道均以真实接收为准。
// 量化后的 8 像素整拍进入深度卷积或写回，两个弹性队列独立计入在途结果。
module cnn_axis_wrapper(
 input wire w_fire,w_available,input wire [8:0] w_addr,w_rbase,
 input wire stem,stem_issue,input wire [647:0] stem_pixels,input wire [863:0] stem_weights,
 output wire stem_valid,output wire [1023:0] stem_sums,
 input wire [3:0] w_bank,input wire [127:0] w_data,
 output wire retire,output wire [5:0] retire_lines,
 input wire clk,resetn,soft_reset,arm,direct_dw,
 input wire [15:0] frame_out_words,
 input wire s_four,s_eight,s_planes,s_pair,s_last,s_valid,
 input wire [511:0] bus_data,
 output wire s_ready,take_two,
 output wire [255:0] m_block,output wire m_eight,m_valid,m_last,input wire m_ready,
 output wire [31:0] status,output reg [31:0] run_cycles,stall_cycles,tx_words,error_code
);
 localparam IDLE=0,HDR=1,DECODE=2,ACT=3,BIAS=5,MULT=6,SHIFT=7,FLOAD=34,PWLOAD=42,DOT=33,DIRECT=43;
 reg [5:0] state;
 wire direct=state==DIRECT;
 wire wide=!direct_dw;
 reg [31:0] head[0:15];
 reg [4:0] hi;
 reg [15:0] area,idx,act_need;
 reg [10:0] cin,nw;
 reg [5:0] tail_channels;
 reg [5:0] cout;
 reg [3:0] fgroups;
 reg relu6,fused,done;
 reg [3:0] flags;
 reg [4:0] cols;
 reg [8:0] rows;
 wire [31:0] s_data=bus_data[31:0];
 wire [127:0] chunk=bus_data[127:0];
 wire alive=resetn&&!soft_reset;
 wire dot_mode=state==DOT;
 wire flow=direct||dot_mode;
 wire stream_dw=direct||(dot_mode&&fused);
 assign status={21'b0,|error_code,done,state!=IDLE,2'b0,state};
 wire load_act=alive && state==ACT && s_valid;
 wire [2:0] grp,scale_group;
 wire exhausted,matrix_valid;
 wire [1023:0] matrix_acc;
 reg [5:0] rp,wp,drp,dwp;
 reg [6:0] used,d_used;
 // 每组权重写入完成后独立启动，不再等待包头、激活和权重串行送入。
 wire rd9=dot_mode && w_available && !exhausted && used<32;
 assign stem_sums=matrix_acc;
 assign stem_valid=matrix_valid && stem;
 v28_matrix mat(clk,resetn,soft_reset,load_act,rd9,
    w_fire,w_addr,w_rbase,stem,stem_issue,stem_pixels,stem_weights,w_bank,w_data,retire,retire_lines,
    tail_channels,cout,area,bus_data,nw,grp,exhausted,scale_group,matrix_valid,matrix_acc);
 // 一组点积在同一拍使用四个通道的偏置、乘数和移位。先将这些值和累加结果同步锁存。
 (* ram_style="distributed" *) reg [127:0] biases[0:7],mul[0:7],shifts[0:7];
 reg [127:0] bq,mq,sq;
 reg [1023:0] aq;
 reg issue;
 always @(posedge clk)begin
   if(s_valid && alive)begin
     if(state==BIAS)biases[idx[4:2]]<=chunk;
     if(state==MULT)mul[idx[4:2]]<=chunk;
     if(state==SHIFT)shifts[idx[4:2]]<=chunk;
   end
   bq<=biases[scale_group];mq<=mul[scale_group];sq<=shifts[scale_group];
   issue<=matrix_valid && dot_mode;aq<=matrix_acc;
 end
 wire [31:0] quantized;
 wire [255:0] pw_out;
 genvar p;
 generate for(p=0;p<32;p=p+1)begin:pw8
   localparam integer k=p%4;
   v28_scale scale(clk,issue,relu6,aq[32*p+:32],bq[32*k+:32],mq[32*k+:32],
      sq[32*k+:6],quantized[p],pw_out[8*p+:8]);
 end endgenerate
 // 21 个 DW 参数不一定从四字边界开始。每组完成时，先锁存最后 24 字，
 // 按跨组余数对齐，再一次写入组表。下一组使用独立地址，不阻塞运算。
 reg [767:0] history,group_buffer;
 reg [4:0] fill;
 reg [2:0] fg,group_index;
 wire [5:0] collected={1'b0,fill}+(direct_dw ? 6'd1 : 6'd4);
 wire [767:0] joined=direct_dw?{s_data,history[767:32]}:{chunk,history[767:128]};
 reg store_group;
 reg [1:0] align_group;
 (* ram_style="distributed" *) reg [671:0] dw_table[0:7];
 wire [671:0] payload=group_buffer[align_group*32+:672];
 wire end_group=collected>=21;
 wire dw_load=alive && state==FLOAD && s_valid;
 always @(posedge clk)begin
   if(dw_load)history<=joined;
   store_group<=dw_load&&end_group;
   if(dw_load&&end_group)begin
     group_index<=fg;
     group_buffer<=joined;
     align_group<=6'd24-collected;
   end
   if(store_group)dw_table[group_index]<=payload;
 end
 // d_step 仅在窗口行前进时更新，首尾补零不消耗 PW 队列。步长二每拍交付四个位置。
 (* ram_style="distributed" *) reg [255:0] pw_fifo[0:63],dw_fifo[0:63];
 reg [4:0] dx;
 reg [8:0] dy;
 reg [2:0] dfg;
 reg d_finished;
 wire d_pad=(!flags[0] && dx==cols-1) || (flags[1]&&dy==0) || (flags[2]&&dy==rows-1);
 wire ready_window=stream_dw && !d_finished && d_used<32;
 wire d_step=ready_window && (d_pad || (direct?s_valid:used!=0));
 wire d_window=dy>=2 && (flags[0] ? !dy[0] : dx!=0);
 wire [255:0] next_pixels=d_pad?256'd0:direct?bus_data[255:0]:pw_fifo[rp];
 reg [255:0] pixels;
 reg [671:0] params;
 reg [4:0] col;
 reg sample,fire;
 wire [255:0] dw_out;
 wire dw_valid;
 always @(posedge clk)begin
   col<=dx;sample<=d_step;fire<=d_window;params<=dw_table[dfg];pixels<=next_pixels;
   if(!alive || !stream_dw)begin dx<=0;dy<=0;dfg<=0;d_finished<=0;end
   else if(d_step)begin
     if(dx==cols-1)begin
       dx<=0;
       if(dy==rows-1)begin
         dy<=0;dfg<=dfg+1'b1;
         if({1'b0,dfg}+1'b1==fgroups)d_finished<=1;
       end else dy<=dy+1'b1;
     end else dx<=dx+1'b1;
   end
 end
 v28_dw dw(clk,sample,fire,flags[0],flags[3],col,pixels,params,dw_valid,dw_out);
 wire push=dot_mode&&quantized[0];
 wire pop=dot_mode&&(used!=0)&&(fused?(ready_window&&!d_pad):m_ready);
 wire d_push=stream_dw&&dw_valid;
 wire d_pop=stream_dw&&d_used!=0&&m_ready;
 assign m_valid=stream_dw ? d_used!=0 : dot_mode&&used!=0;
 assign m_block=stream_dw ? dw_fifo[drp] : pw_fifo[rp];
 assign m_eight=!(stream_dw && flags[0]);
 wire [3:0] step_out=m_eight?4'd8:4'd4;
 assign m_last=tx_words+step_out==frame_out_words;
 always @(posedge clk)begin
   if(!alive || !flow)begin
     wp<=0;rp<=0;used<=0;dwp<=0;drp<=0;d_used<=0;
   end else begin
     if(push)begin pw_fifo[wp]<=pw_out;wp<=wp+1'b1;end
     if(pop)rp<=rp+1'b1;
     if(push!=pop)used<=push?used+1'b1:used-1'b1;
     if(d_push)begin dw_fifo[dwp]<=dw_out;dwp<=dwp+1'b1;end
     if(d_pop)drp<=drp+1'b1;
     if(d_push!=d_pop)d_used<=d_push?d_used+1'b1:d_used-1'b1;
   end
 end
 assign s_ready=state==HDR||state==ACT||state==BIAS||state==MULT||state==SHIFT||
                state==FLOAD||(direct&&ready_window&&!d_pad);
 assign take_two=s_four;
 // 只保留当前冻结网络的合法尺寸和参数范围。任何不匹配都让调度器排空并报错。
 function invalid_scale;
    input [31:0] m,s;
    begin invalid_scale=m==0||m[31]||s<33||s>53;end
 endfunction
 function invalid_bias;
    input [31:0] b;
    begin invalid_bias=b[31:20]!={12{b[19]}};end
 endfunction
 wire [3:0] bad_coeff,bad_dw;
 generate for(p=0;p<4;p=p+1)begin:checks
    wire [31:0] d=chunk[32*p+:32];
    assign bad_coeff[p]=(state==BIAS && invalid_bias(d))||(state==MULT && (!d || d[31]))||
                         (state==SHIFT && (d<33 || d>53));
    assign bad_dw[p]=invalid_bias(payload[288+32*p+:32]) ||
                       invalid_scale(payload[416+32*p+:32],payload[544+32*p+:32]);
 end endgenerate
 reg bad_group;
 reg resident,shape_match;
 reg [31:0] saved_tag;
 reg [3:0] saved_op;
 reg [10:0] saved_ci;
 reg [8:0] saved_h,saved_w;
 reg [17:0] plane;
 reg [28:0] bytes_in;
 reg [14:0] weights;
 reg [8:0] padded_rows;
 reg bad_shape;
 reg [10:0] cin_q;
 always @(posedge clk)begin
    if(!resetn)resident<=0;
    else if(alive)begin
      if(state==DECODE && !head[14][0])resident<=0;
      if(load_act && idx+16==act_need)begin
        resident<=1;saved_tag<=head[15];saved_ci<=cin;saved_h<=head[6][8:0];saved_w<=head[7][8:0];saved_op<=head[1][3:0];
      end
      if(error_code!=0)resident<=0;
    end
    if(state==HDR)begin
      if(hi==8)begin
        plane<=head[6][8:0]*head[7][8:0];cin_q<=head[4][10:0];
        weights<=head[4][10:0]*head[5][5:2];
        // 冻结网络的 12 种输入宽度。直接解码 48 通道的行数与尾行数，省去除法器。
        case(head[4])
          16:begin nw<=1;tail_channels<=16;end
          24:begin nw<=1;tail_channels<=24;end
          32:begin nw<=1;tail_channels<=32;end
          64:begin nw<=2;tail_channels<=16;end
          96:begin nw<=2;tail_channels<=48;end
          144:begin nw<=3;tail_channels<=48;end
          160:begin nw<=4;tail_channels<=16;end
          192:begin nw<=4;tail_channels<=48;end
          320:begin nw<=7;tail_channels<=32;end
          384:begin nw<=8;tail_channels<=48;end
          576:begin nw<=12;tail_channels<=48;end
          960:begin nw<=20;tail_channels<=48;end
          default:begin nw<=0;tail_channels<=0;end
        endcase
      end
      if(hi==10)bytes_in<=plane*cin_q;
      if(hi==14)begin
        padded_rows<=head[6][8:0]+head[13][1]+head[13][2];
        shape_match<=head[4]==saved_ci && head[6]==saved_h && head[7]==saved_w && head[1]==saved_op;
      end
      if(hi==15)begin
        if(direct_dw)bad_shape<=head[0]!=32'h50414331 || head[1]!=9 || head[2]!=16900 ||
          head[3]!=9 || head[4]!=1 || head[5]!=4 || head[6]!=130 || head[7]!=130 ||
          head[8]!=128 || head[9]!=128 || head[10]!=3 || head[11]!=1 || head[12]!=1 || head[14]!=0;
        else bad_shape<=head[0]!=32'h50414342 || (head[1]!=10 && head[1]!=12) ||
          !head[2] || head[2]>32768 || (head[2]<<2)!=bytes_in || head[3]!=weights || weights>8192 ||
          !nw || !head[4] || head[4]>960 || head[4][1:0]!=0 || !head[5] || head[5]>32 || head[5][1:0]!=0 ||
          !head[6] || head[6]>128 || !head[7] || head[7]>128 || head[7][2:0]!=0 || plane[3:0]!=0 ||
          head[6]!=head[8] || head[7]!=head[9] || head[10]!=1 || head[11]!=1 || head[12]>1 ||
          head[14]>1 || (head[1]==12 && (head[13]>15 || padded_rows<3 ||
            (head[13][0]&&!padded_rows[0]) || (head[5]!=16 && head[5]!=32)));
      end
    end
 end
 wire configuration=state==BIAS||state==MULT||state==SHIFT||(state==FLOAD&&!direct_dw);
 // 现在矩阵包在量化参数或融合 DW 参数的最后一拍结束。
 wire param_last=!direct_dw && ((state==SHIFT && !fused && idx+4==cout) ||
                   (state==FLOAD && end_group && {1'b0,fg}+1'b1==fgroups));
 always @(posedge clk)begin
   if(!alive)begin
     state<=IDLE;done<=0;error_code<=0;stall_cycles<=0;run_cycles<=0;tx_words<=0;
     idx<=0;hi<=0;fill<=0;fg<=0;cin<=0;cout<=0;fgroups<=0;flags<=0;fused<=0;
     rows<=0;cols<=0;act_need<=0;area<=0;relu6<=0;bad_group<=0;
   end else begin
     bad_group<=store_group&&(|bad_dw);
     if(flow)run_cycles<=run_cycles+1;
     if(m_valid&&!m_ready)stall_cycles<=stall_cycles+1;
     if(m_valid&&m_ready)tx_words<=tx_words+step_out;
     if(bad_group)error_code<=20;
     else if(s_valid && s_ready && ((s_four&&!s_pair) || (s_planes!=(state==ACT)) ||
             (s_eight!=direct) || (s_four!=(state==ACT || configuration || direct))))error_code<=27;
     else if(s_valid && s_ready && !direct && s_last!=param_last)error_code<=22;
     else if(s_valid && configuration && (|bad_coeff))error_code<=9;
     else case(state)
       IDLE:if(arm)begin state<=HDR;hi<=0;done<=0;end
       HDR:if(s_valid)begin
         head[hi]<=s_data;
         if(hi==15)state<=DECODE;else hi<=hi+1;
       end
       DECODE:begin
         act_need<=head[2];area<=plane[17:2];idx<=0;
         cin<=head[4];cout<=head[5];fgroups<=head[5][5:2];
         flags<=direct_dw ? 4'd14 : head[13][3:0];
         cols<=direct_dw ? 17 : head[7][7:3]+!head[13][0];
         rows<=direct_dw ? 130 : padded_rows;
         relu6<=head[12][0];fused<=head[1]==12;
         if(bad_shape)error_code<=18;
         else if(head[14][0] && (!resident || !shape_match || !head[15] || head[15]!=saved_tag))error_code<=16;
         else state<=direct_dw ? FLOAD : head[14][0] ? BIAS : ACT;
       end
       ACT:if(s_valid)begin
         if(idx+16==act_need)begin idx<=0;state<=BIAS;end
         else idx<=idx+16;
       end
       BIAS,MULT,SHIFT:if(s_valid)begin
         if(idx+4==cout)begin
           idx<=0;
           state<=state==BIAS ? MULT : state==MULT ? SHIFT : fused ? FLOAD : PWLOAD;
         end else idx<=idx+4;
       end
       FLOAD:if(s_valid)begin
         if(end_group)begin
           fill<=collected-21;fg<=fg+1'b1;
           if({1'b0,fg}+1'b1==fgroups)begin
             if(collected!=21)error_code<=21;
             state<=PWLOAD;
           end
         end else fill<=collected[4:0];
       end
       PWLOAD:state<=direct_dw?DIRECT:DOT;
       DIRECT,DOT:begin
         if(direct&&s_ready&&s_valid)begin
           if(s_last!=(idx==16376))error_code<=28;
           idx<=idx+8;
         end
         if(m_valid&&m_ready&&m_last)begin
           if(direct?(idx!=16384):!exhausted)error_code<=23;
           else begin state<=IDLE;done<=1;end
         end
       end
       default:error_code<=30;
     endcase
   end
 end
 // synthesis translate_off
 always @(posedge clk)if(alive)begin
   if(used>63 || d_used>63)$fatal(1,"V28 result queue overflow");
   if(push && quantized!==32'hffffffff)$fatal(1,"V28 PW valid skew");
   if(d_step && (dx>=cols || dy>=rows))$fatal(1,"V28 DW window bounds");
   if(m_valid&&m_ready&&m_last&&stream_dw&&(!d_finished||used!=0))$fatal(1,"V28 DW count");
   if(m_valid&&m_ready&&m_last&&(stream_dw ? d_used!=1:d_used!=0||used!=1))$fatal(1,"V28 tail mismatch");
 end
 // synthesis translate_on
endmodule
