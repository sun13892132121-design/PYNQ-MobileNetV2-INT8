`timescale 1ns/1ps
// 可变形状四路整数算子引擎：PS仅做分块、补零和搬运，所有算术在PL。
// 卷积输出固定4通道/块，DW按4个通道依次取数；FC为5组共20物理路，19有效。
// 输入CHW小端打包，权重G,IC,KY,KX,LANE。每个任务16个头字。
// K16：同一输入激活对应两个输出卷积核。在 DSP48E2 输入侧将两个权重打包。
// 一个有效激活为有符号 8 位，两个有符号权重来自相邻输出通道。
// 数学上 packed_w = weight_lo + 65536 * weight_hi。
// low 为负时先做 16 位符号扩展，再让高 9 位减 1，避免拼接后给有符号值多加 65536。
// 系数在激活到达的前一拍装好。首层先写系数，再写偏置和量化参数，提供足够的装载时间。
module v21_kernel_pair(
    input wire clk, valid, stem_en,
    input wire signed [7:0] pixel, weight_lo, weight_hi,
    output reg signed [15:0] prod_lo, prod_hi
);
    wire signed [8:0] upper = $signed({weight_hi[7],weight_hi}) - $signed({8'd0,weight_lo[7]});
    reg signed [24:0] packed_w;
    (* use_dsp="yes" *) reg signed [32:0] product;
    always @(posedge clk) begin
        packed_w <= {upper,{8{weight_lo[7]}},weight_lo};
        // 第 1 拍只做一次有符号 25×8 乘法。DW 模式下这 18 个额外位置的贡献必须为零。
        if (valid) product <= stem_en ? packed_w * pixel : 33'sd0;
        // 第 2 拍恢复低、高乘积。低乘积为负时，它会向高半部借 1，需要补回。
        // 非阻塞赋值让这里读取上一拍 product，和 9 个单乘支路等长，沿用 stv 有效位。
        prod_lo <= product[15:0];
        prod_hi <= product[31:16] + {15'd0,product[15]};
    end
endmodule

module cnn_axis_wrapper(
 input wire clk,resetn,soft_reset,arm,
 input wire [15:0] frame_out_words,
 input wire s_four, input wire [63:0] s_upper,
 input wire[31:0]s_data,s_hi,input wire s_pair,output wire take_two,input wire[3:0]s_keep,input wire s_last,s_valid,output wire s_ready,
 output wire[31:0]m_data,m_hi,output wire m_pair,output wire[3:0]m_keep,output wire m_last,m_valid,input wire m_ready,
 output wire[31:0]status,output reg[31:0]core_cycles,run_cycles,load_cycles,tx_cycles,stall_cycles,rx_words,tx_words,
 output wire[31:0]argmax,output reg[31:0]error_code,job_count
);
 localparam IDLE=0,HDR=1,DECODE=2,ACT=3,WEIGHT=4,BIAS=5,MULT=6,SHIFT=7,
 INIT=8,READ=9,MAC=10,REQ=11,RWAIT=12,OUT=13,NEXT=14,
 VREAD=15,VWAIT=16,VREQ=17,VWAITQ=18,VREQB=19,VWAITB=20,VSUM=21,VFINAL=22,
 GREAD=23,GADD=24,GOUT=25,ARGOUT=26,EREAD=27,EOUT=28,ERROR=29,
 VDATA=37,GWAIT=38,GSUM=39,EWAIT=40,COORD=41;
 reg[5:0]state;
 wire wait_data=(state>=VDATA && state<=COORD);reg[31:0]head[0:15];reg[4:0]hi;
 reg[3:0]opcode;reg[15:0]act_need,weight_need,idx,plane,area,gpos;
 reg[10:0]cin,ic;reg[5:0]cout,group_id;reg[8:0]iw,ih,ow,oh,x,y;
 reg[1:0]kernel,stride,kx,ky,dwlane;reg relu6;
 reg[17:0]channel_base;reg[1:0]byte_sel;
 reg signed[31:0]accum[0:3],vec_a[0:3],vec_b[0:3];
 reg[31:0]qword[0:3],packed_out,vec_word_a,vec_word_b;
 reg[2:0]emit_lane;reg[31:0]vec_index;reg[15:0]gindex;
 reg signed[31:0]gap_acc,gap_result,best_score;reg[4:0]best_class;reg done;
 wire [31:0] act_read,weight_read;
 (* ram_style="distributed" *)reg signed[31:0]bias_mem[0:31];
 (* ram_style="distributed" *)reg[31:0]mult_mem[0:31];
 (* ram_style="distributed" *)reg[5:0]shift_mem[0:31];
 // V6 opcode 8: four adjacent pixels by four outputs per cycle.
 // Opcode 9: an input word packs the four depthwise channels of one pixel.
  wire fused=opcode==12;
 wire wide=opcode==10||fused; wire pw4=opcode==8, dw4=opcode==9;
 reg signed [31:0] extra[0:11];
 // V16C: Register synchronous BRAM data and products. Valid follows
 // every original MAC beat through two stages. REQ drains them before
 // presenting the final accumulator, including in stream or tap mode.
 reg mac_q,mac_p;
 // Address registered before RAM. Delay byte and DW lane with RAM read.
 reg mac_ram;
 reg [1:0] byte_ram,lane_ram;
 reg[1:0]lane_q,lane_p;
 reg[31:0]a_q,w_q;
 reg signed[17:0]av_q;
 reg[103:0]products_q;
 reg[311:0]more_q;
 reg signed[15:0]dw_q[0:3];
 wire [311:0] more;
 genvar px;
 generate for(px=0;px<3;px=px+1)begin:spatial
  wire signed [17:0] av={{10{a_q[px*8+15]}},a_q[px*8+8+:8]};
  mac_array u_parallel(.activation(av),.weights(w_q),.products(more[px*104+:104]));
 end endgenerate
 wire fc=opcode==5,dw=opcode==7,addop=opcode==2;
 wire[5:0]oc_base={group_id[3:0],2'b00};
 reg[17:0] raster;
 wire [17:0] rowadd=ky==0?18'd0:ky==1?{9'd0,iw}:{8'd0,iw,1'b0};
 wire[17:0]byte_address=channel_base+raster+rowadd+kx;
 reg [17:0] raster_row;
 always @(posedge clk)begin
  if(state==INIT)raster_row<=y*iw;
  if(state==COORD)raster<=(raster_row+x)*stride;
 end
 wire[14:0]act_address=(state==READ)?(fc?{4'b0,ic}:dw4?byte_address[14:0]:byte_address[16:2]):
   (state==VREAD)?vec_index[14:0]:(state==VWAIT)?(vec_index+head[13]):
   (state==GREAD)?gindex[14:0]:idx[14:0];
 // V4 pointwise: successive groups reuse act_mem and advance by cin weight words.
 wire grouped = pw4 || fc || (opcode==0 && kernel==1);
 // group_id and cin are stable before the first READ beat.
 reg [13:0] group_wbase;
 always @(posedge clk)if(state==INIT)group_wbase<=group_id*cin;
 wire[13:0]waddr=grouped?(group_wbase+ic):(dw||dw4)?(ky*3+kx):((kernel==1)?ic:(ic*9+ky*3+kx));
 // M16。只调整普通 MAC 支路。BRAM 数据到达时先锁存完整 32 位字，
 // 同拍保存权重、字节序号和 DW 通道号。数据寄存器无复位，mac_stage=0 时内容无效。
 // FC 的输入为有符号 18 位，普通卷积取选定的 INT8 字节并扩展符号。
 reg mac_stage;
 reg [31:0] sampled_a,sampled_w;
 reg [1:0] sampled_byte,sampled_lane;
 wire [7:0] act_byte=sampled_a>>{sampled_byte,3'b000};
 wire signed[17:0]activation=fc?$signed(sampled_a[17:0]):$signed({{10{act_byte[7]}},act_byte});
 wire stream_mac=(state==MAC)&&(fc||(!dw&&kernel==1));
 wire[17:0]next_byte_address=channel_base+plane+raster;
 wire[14:0]next_act_address=fc?({4'b0,ic}+15'd1):next_byte_address[16:2];
 wire[103:0]products;
 mac_array u_mac(.activation(av_q),.weights(w_q),.products(products));
 integer pipe_lane;
 always @(posedge clk)begin
   mac_ram<=resetn&&!soft_reset&&state==MAC;
   byte_ram<=byte_sel;lane_ram<=dwlane;
   // mac_ram 标记 RAM 输出，mac_stage 标记整字寄存器，mac_q 标记 DSP 输入。
   // 非阻塞赋值允许下一项读数与当前项的有符号字节选择重叠。
   mac_stage<=resetn&&!soft_reset&&mac_ram;
   mac_q<=resetn&&!soft_reset&&mac_stage;
   mac_p<=resetn&&!soft_reset&&mac_q;
   if(mac_ram)begin
     sampled_a<=act_read;sampled_w<=weight_read;
     sampled_byte<=byte_ram;sampled_lane<=lane_ram;
   end
   if(mac_stage)begin
     a_q<=sampled_a;w_q<=sampled_w;av_q<=activation;lane_q<=sampled_lane;
   end
   if(mac_q)begin
     products_q<=products;more_q<=more;lane_p<=lane_q;
     for(pipe_lane=0;pipe_lane<4;pipe_lane=pipe_lane+1)
       dw_q[pipe_lane]<=$signed(a_q[8*pipe_lane+:8])*$signed(w_q[8*pipe_lane+:8]);
   end
 end
 // REQ 只有等到末项通过 mac_p 累加后才能触发重量化。漏掉 mac_stage 会漏算孤立的尾项。
 wire mac_drained=!mac_ram&&!mac_stage&&!mac_q&&!mac_p;
 wire rq_valid[0:3];wire signed[31:0]rq_value[0:3];
 wire [31:0] rq_packed;
 // Streaming output queue. Reserve 32 entries for all in-flight arithmetic.
 localparam WIN=32, DOT=33, FLOAD=34, VPIPE=36, PWLOAD=42;
 // V19: separate raster consumer for fused pointwise and depthwise convolution.
 (* ram_style="distributed" *) reg [31:0] dw_params[0:255];
 reg [2:0] fg;
 reg [3:0] fgroups;
 reg [4:0] fi;
 // Separate the high-fanout DMA bus from the coefficient memory.
 // The final FLOAD word commits in PWLOAD, before the last shift is consumed.
 reg [7:0] dw_addr_q;
 (* keep="true" *) reg [31:0] dw_data_q;
 reg dw_we_q;
 always @(posedge clk) begin
   dw_we_q<=resetn && !soft_reset && state==FLOAD && s_valid && s_keep==15;
   dw_addr_q<={fg,fi};
   dw_data_q<=s_data;
   if(resetn && !soft_reset && dw_we_q)dw_params[dw_addr_q]<=dw_data_q;
 end
 wire stream_dw=fused && state==DOT;
 // D16 对所有 PW 和融合块同拍量化两个像素。步长 2 的 DW 每两列仍只产生一个位置，
 // 步长 1 的 DW 同时生成左右两个位置。空间输入宽度由包头校验为 4 的倍数。
 // S16。只有第一层之后的 8 个独立 DW 包具备这个已填零的 130×130 光栅。
 // 不改变其它布局的独立 DW 窗口，也不把刚收到的命令组合译码放进发射路径。
 reg first_dw_pair;
 always @(posedge clk)begin
   if(!resetn||soft_reset) first_dw_pair<=0;
   else if(state==DECODE)first_dw_pair<=head[1]==9 && head[2]==16900 &&
     head[5]==4 && head[6]==130 && head[7]==130 && head[8]==128 && head[9]==128 &&
     head[10]==3 && head[11]==1;
 end
 wire twin_raster=wide||first_dw_pair;
 wire paired_dw=fused && !head[13][0];
 assign m_pair=((opcode==10 || paired_dw) && state==DOT)||(first_dw_pair && state==WIN);
 wire [1:0] out_step=m_pair ? 2'd2 : 2'd1;
 wire [31:0] twin_packed;
 wire [3:0] twin_valid;
 (* ram_style="distributed" *) reg [31:0] twin_fifo [0:63];
 reg [31:0] twin_data;
 wire last_group=!fused || ({1'b0,fg}+4'd1==fgroups);
 wire [9:0] padded_h={1'b0,ih}+head[13][1]+head[13][2];
 wire [9:0] header_h={1'b0,head[6][8:0]}+head[13][1]+head[13][2];
 wire vp=state==VPIPE;

 wire [127:0] vacc; wire [1:0] vcoeff;
 // U: Q14 is a property of the received packet, not a fixed-model
 // assumption. Keep both branches on the original signed INT32 requantizer.
 reg add_one,add_q14;
 always @(posedge clk)begin
  if(!resetn||soft_reset||state==DECODE)begin add_one<=0;add_q14<=0;end
  else if(opcode==2 && s_valid && idx==2)begin
   if(state==MULT)add_one<=(s_data==1);
   if(state==SHIFT)add_q14<=add_one && (s_data==14);
  end
 end
 wire [31:0] q14_packed;
 wire vissue,vfinal,vread;wire [14:0] vaddr;
 // A16。加法包先写连续 A，再写等长 B，最后才获得量化参数。
 // 因而分区置换只依赖已知的长度，不能依赖尚未收到的 Q14 标志。
 wire swap_bank=addop && head[13][2:0]==0;
 wire fast_add=vp && swap_bank && add_q14;
 wire [14:0] addr_b;
 wire [31:0] act_read_b;
 wire [127:0] vacc_b,vresult_b;
 reg [14:0] addr_b_q;
 reg re_act_b;
 // T16。是否临时翻转分区位单独送入线性通路。首层行填充只从原始索引计算。
 wire swap_write_bit=swap_bank && idx>=head[13][15:0];
 wire [127:0] vresult={rq_value[3],rq_value[2],rq_value[1],rq_value[0]};
 wire flow=state==WIN||state==DOT||vp;
 wire stem9=opcode==11;
 // Two adjacent 32-bit words only when both fit the current field. For
 // wide ACT, a pair also stays inside the same even-sized channel plane.
 reg tail_one;
 reg [15:0] act_end3;
 wire act_pair_ok=state==ACT && !idx[0] && (!wide || !area[0]) && !tail_one;
 // B: PW parameters are ready before the matrix arrives. A group contains
 // four output channels (cin words). One registered writethrough stage
 // separates its AXI handshake from the actual BRAM write. Do not release
 // DOT for that group until the write has committed. Groups never wrap.
 reg loading,commit_group;
 reg [3:0] ready_groups;
 reg [13:0] load_idx;
 reg [10:0] group_word;
 wire accepting=loading && state==DOT;
 wire wt_pair_ok=accepting && !load_idx[0]; // cin is a multiple of 4
 // 对齐的四字标记只由片上适配器产生。take_two 表示无需拆分下半字。
 // 未请求四字的 ACT/矩阵均保留原单字、双字握手。
 assign take_two=s_four || (s_pair && (act_pair_ok || wt_pair_ok));
 wire [15:0] input_step=s_four ? 16'd4 : (take_two ? 16'd2 : 16'd1);
 wire load_fire=accepting && resetn&&!soft_reset&&s_valid&&s_keep==4'hf;
 wire [13:0] load_next=load_idx+input_step[13:0];
 wire [10:0] word_next=group_word+input_step[10:0];
 // Precompute thresholds once per header. Counters advance by one, two or four
 // only on acceptance.  Modulo-width comparisons match the ADD and EQ.
 reg [17:0] plane_check;
 reg [15:0] act_end1,act_end2,wt_end1,wt_end2,plane_end1,plane_end2;
 reg [15:0] act_end4,plane_end4;
 reg [10:0] group_end1,group_end2;
 always @(posedge clk)if(state==DECODE)begin
   act_end4<=head[2][15:0]-16'd4;plane_end4<=plane_check[17:2]-16'd4;
   act_end1<=head[2][15:0]-16'd1; act_end2<=head[2][15:0]-16'd2;
   wt_end1<=head[3][15:0]-16'd1; wt_end2<=head[3][15:0]-16'd2;
   group_end1<=head[4][10:0]-11'd1; group_end2<=head[4][10:0]-11'd2;
   plane_end1<=plane_check[17:2]-16'd1;plane_end2<=plane_check[17:2]-16'd2;
 end
 wire load_last=take_two ? (load_idx==wt_end2[13:0]) : (load_idx==wt_end1[13:0]);
 wire group_last=take_two ? (group_word==group_end2) : (group_word==group_end1);
 always @(posedge clk)begin
  if(!resetn||soft_reset||state!=DOT)begin
   loading<=resetn&&!soft_reset&&state==PWLOAD;
   commit_group<=0;ready_groups<=0;load_idx<=0;group_word<=0;
  end else begin
   commit_group<=load_fire&&group_last;
   if(commit_group)ready_groups<=ready_groups+1'b1;
   if(load_fire)begin
    load_idx<=load_next;group_word<=group_last?0:word_next;
    if(load_last)loading<=0;
   end
  end
 end
 // tail_one tracks whether exactly one activation word remains on entry.
 // Holds across stalls. A new header seeds the predicate before ACT.
 always @(posedge clk)begin
  if(state==DECODE)begin
   tail_one<=head[2][15:0]==16'd1;
   act_end3<=head[2][15:0]-16'd3;
  end else if(state==ACT && s_valid && s_ready)
   tail_one<=!s_four && (take_two ? (idx==act_end3) : (idx==act_end2));
 end
 wire act_last=s_four ? (idx==act_end4) : (take_two ? (idx==act_end2) : (idx==act_end1));
 wire weight_last=idx==wt_end1; // WEIGHT accepts only scalar input under PACB
 reg [31:0] outq[0:63];
 reg [5:0] qp,qr;
 reg [6:0] used;
 reg [15:0] sent,expected,pixel_count;
 // Opcode 12: PW emits the original, quantized, four-channel raster.
 // A second quantizer lets DW advance without stealing PW output slots.
 // The 64-word queue reserves 28 credits for window and quantizer latency.
 reg d_setup,d_scan,d_sample,d_window;
 reg [2:0] dfg,d_gap;
 reg [4:0] dfi;
 reg [8:0] dx,dy,d_width,d_height;
 reg [31:0] d_data;
 reg [15:0] d_expected,d_sent;
 reg [31:0] d_bias[0:3],d_mult[0:3];
 reg [5:0] d_shift[0:3];
 wire [31:0] d_param=dw_params[{dfg,dfi}];
 wire d_pad=(!twin_raster&&dx==0)||(!head[13][0]&&dx==d_width-1)||
            (head[13][1]&&dy==0)||(head[13][2]&&dy==d_height-1);
 (* ram_style="distributed" *) reg [31:0] d_fifo[0:63];
 reg [5:0] d_qp,d_qr;
 reg [6:0] d_used;
 wire [3:0] d_valid;
 wire [31:0] d_packed,d_packed_hi;
 wire [3:0] high_valid;
 (* ram_style="distributed" *) reg [31:0] d_high[0:63];
 wire d_push=stream_dw&&d_valid[0];
 wire d_pop=stream_dw&&d_used!=0&&m_ready;
 wire d_take=d_scan&&(d_used<36);
 wire d_step=stream_dw&&d_take&&(d_pad||used!=0);
 wire pop=flow&&used!=0&&(stream_dw?(d_take&&!d_pad):m_ready);
 always @(posedge clk)begin
  if(!resetn||soft_reset||!stream_dw)begin
   d_setup<=1;d_scan<=0;dfi<=0;dfg<=0;d_gap<=0;dx<=0;dy<=0;d_sample<=0;
   d_qp<=0;d_qr<=0;d_used<=0;d_sent<=0;
   // 步长 1 时在每行末尾注入一个零对，给最靠右的窗口补零，不从 FIFO 消耗真实位置。
   // 步长 2 时最左列由 tap9 显式置零，沿用 P16 的列数和垂直取样。
   d_width<=(iw>>1)+(head[13][0] ? 9'd0 : 9'd1);d_height<=padded_h[8:0];
   d_expected<=frame_out_words;
  end else begin
   if(d_push)begin d_high[d_qp]<=d_packed_hi;d_fifo[d_qp]<=d_packed;d_qp<=d_qp+1;end
   if(d_pop)begin d_qr<=d_qr+1;d_sent<=d_sent+out_step;end
   if(d_push&&!d_pop)d_used<=d_used+1;
   else if(d_pop&&!d_push)d_used<=d_used-1;
   if(d_gap!=0)begin d_gap<=d_gap-1;if(d_gap==1)d_setup<=1;end
   if(d_setup)begin
    if(dfi>=9&&dfi<=12)d_bias[dfi-9]<=d_param;
    if(dfi>=13&&dfi<=16)d_mult[dfi-13]<=d_param;
    if(dfi>=17)d_shift[dfi-17]<=d_param[5:0];
    if(dfi==20)begin d_setup<=0;dfi<=0;d_scan<=1;end else dfi<=dfi+1;
   end
   d_sample<=d_step;
   if(d_step)begin
    d_data<=d_pad?32'b0:outq[qr];
    twin_data<=d_pad?32'b0:twin_fifo[qr];
    d_window<=dy>=2 && (head[13][0] ? !dy[0] : dx!=0);
    if(dx==d_width-1)begin
     dx<=0;
     if(dy==d_height-1)begin
      dy<=0;d_scan<=0;
      // Drain taps before kernel update. Bias is not overwritten until
      // five gap clocks and nine kernel words have passed.
      if({1'b0,dfg}+4'd1<fgroups)begin dfg<=dfg+1;d_gap<=5;end
     end else dy<=dy+1;
    end else dx<=dx+1;
   end
  end
 end
 wire push=flow&&((vp&&add_q14)?vfinal:(rq_valid[0]&&(!vp||vfinal)));
 wire room=used<28; // in-flight DOT bursts + 8-stage quantizer
 reg exhausted;
 add_pipeline add3(.clk(clk),.fixed_q14(add_q14),.q14_packed(q14_packed),.enable(vp && !soft_reset && resetn),.room(room),
   .fast_add(fast_add),.swap_bank(swap_bank),.data_b(act_read_b),
   .addr_b(addr_b),.acc_b(vacc_b),.result_b(vresult_b),
   .nwords(head[13][14:0]),.rd(vread),.addr(vaddr),.data(act_read),
   .issue(vissue),.acc(vacc),.coeff(vcoeff),.result(vresult),.final_valid(vfinal));

 // Two row delays generate a 3x3 window from a raster scan.
 reg [31:0] row0[0:511],row1[0:511],tap9[0:8],kw9[0:26];
 reg [8:0] col,line;
 // B: update the shared address at the preceding edge. A state decode
 // must not feed the distributed row0 read -> row1 write path.
 wire [8:0] win_col=col;
 reg [31:0] scan_data,scan_data_hi;
 reg scan_reg;
 always @(posedge clk)begin
   scan_data<=act_read;
   scan_data_hi<=act_read_b;
 end
 wire [31:0] win_word=d_sample?d_data:scan_data;
 // 两行各 256×64 位，物理上由 LUT RAM 保存。读地址为上拍 d_step 锁存的 col。
 // 若当前输入行编号是 y，移位前 pair0 保存 y-1 行，pair1 保存 y-2 行。
 // 同址先读后写由时钟沿的非阻塞赋值完成。首两行只装填，不使用残留的历史行。
 (* ram_style="distributed" *) reg [63:0] pair0 [0:255],pair1 [0:255];
 wire [63:0] pair_mid=pair0[win_col[7:0]];
 wire [63:0] pair_top=pair1[win_col[7:0]];
 // 上一对的两个位置，再附加它左侧一列，供下一次窗口发射。
 reg [95:0] prev_top,prev_mid,prev_bot;
 reg [31:0] tap_hi[0:8];
 reg [14:0] ra9;
 // All 24 frozen stem packets have a 257-word logical row. Keep the
 // ordinary scalar window for depthwise and other legal stem layouts.
 wire stem_layout=stem9 && iw==257 && stride==2 && ow==128 &&
                  oh!=0 && oh<=63 && ih==2*oh+1;
 wire stem_valid,stem_done;
 wire [287:0] stem_taps;
 wire scan=state==WIN&&!stem_layout&&!exhausted&&room;
 reg sampled,active9,scan_ram;
 // 一行共 65 对输入。首对装填，每个后续输入对生成两个相邻的输出。
 wire in_window=first_dw_pair ? (col!=0 && line>=2) :
                              (col>=2&&line>=2&&(stride==1||(!col[0]&&!line[0])));
 always @(posedge clk)begin
   addr_b_q<=first_dw_pair ? {ra9[14:1],1'b1} : addr_b;
   re_act_b<=resetn&&!soft_reset&&((vread&&fast_add)||(scan&&first_dw_pair));
 end
 // E: isolate the coefficient broadcast (including the legacy kernel RAM).
 // The final accepted weight commits in BIAS, before any coefficient read.
 reg kernel_we_q,kw9_we_q;
 reg [12:0] kernel_addr_q;
 (* DONT_TOUCH="true" *) reg [31:0] kernel_data_q;
 wire take_weight=resetn&&!soft_reset&&state==WEIGHT&&s_valid&&s_keep==4'hf;
 always @(posedge clk) begin
  kernel_we_q<=take_weight&&!wide;
  kw9_we_q<=take_weight&&idx<27;
  kernel_addr_q<=idx[12:0];
  kernel_data_q<=s_data;
  if(kw9_we_q)kw9[kernel_addr_q[4:0]]<=kernel_data_q;
  if(stream_dw&&d_setup&&dfi<9)kw9[dfi]<=d_param;
  if(stem_valid)begin
   {tap9[8],tap9[7],tap9[6],tap9[5],tap9[4],tap9[3],tap9[2],tap9[1],tap9[0]}<=stem_taps;
  end else if(sampled&&first_dw_pair)begin
   // 输入已经包含边框。假设前拍读取 (x0,x1)，当前读入 (x2,x3)。
   // 左输出使用 x0..x2，右输出使用 x1..x3。列 0 不发射，跨行不复用最后一对。
   pair0[win_col[7:0]]<={scan_data_hi,scan_data};
   pair1[win_col[7:0]]<=pair_mid;
   prev_top<={pair_top,32'd0};
   prev_mid<={pair_mid,32'd0};
   prev_bot<={scan_data_hi,scan_data,32'd0};
   {tap9[2],tap9[1],tap9[0]}<={pair_top[31:0],prev_top[95:32]};
   {tap9[5],tap9[4],tap9[3]}<={pair_mid[31:0],prev_mid[95:32]};
   {tap9[8],tap9[7],tap9[6]}<={scan_data,prev_bot[95:32]};
   {tap_hi[2],tap_hi[1],tap_hi[0]}<={pair_top,prev_top[95:64]};
   {tap_hi[5],tap_hi[4],tap_hi[3]}<={pair_mid,prev_mid[95:64]};
   {tap_hi[8],tap_hi[7],tap_hi[6]}<={scan_data_hi,scan_data,prev_bot[95:64]};
  end else if(d_sample&&twin_raster)begin
   // 第 k 对输入 x=2k,2k+1。3×3 窗口三列依次为 2k-1、2k、2k+1。
   // k=0 直接补左边界零，阻断上一行的最后一列。只有 d_sample 为真才推进两行和窗口。
   pair0[win_col[7:0]]<={twin_data,d_data};
   pair1[win_col[7:0]]<=pair_mid;
   if(paired_dw)begin
    // 读到 (x2,x3) 时，上一组寄存器含 (0,x0,x1)。两路 3×3 窗口的三列分别是
    // (0,x0,x1) 与 (x0,x1,x2)。每行第一拍只装填。行末的零对补齐 W-1 的右邻居。
    // 只有 d_sample 才更新，反压时上一组和两条历史行均保持不变。
    prev_top<={pair_top,win_col==0 ? 32'd0 : prev_top[95:64]};
    prev_mid<={pair_mid,win_col==0 ? 32'd0 : prev_mid[95:64]};
    prev_bot<={twin_data,d_data,win_col==0 ? 32'd0 : prev_bot[95:64]};
    {tap9[2],tap9[1],tap9[0]}<=prev_top;
    {tap9[5],tap9[4],tap9[3]}<=prev_mid;
    {tap9[8],tap9[7],tap9[6]}<=prev_bot;
    {tap_hi[2],tap_hi[1],tap_hi[0]}<={pair_top[31:0],prev_top[95:32]};
    {tap_hi[5],tap_hi[4],tap_hi[3]}<={pair_mid[31:0],prev_mid[95:32]};
    {tap_hi[8],tap_hi[7],tap_hi[6]}<={d_data,prev_bot[95:32]};
   end else begin
    tap9[0]<=(win_col==0)?32'd0:tap9[2]; {tap9[2],tap9[1]}<=pair_top;
    tap9[3]<=(win_col==0)?32'd0:tap9[5]; {tap9[5],tap9[4]}<=pair_mid;
    tap9[6]<=(win_col==0)?32'd0:tap9[8]; tap9[7]<=d_data; tap9[8]<=twin_data;
   end
  end else if(sampled||d_sample)begin
   row0[win_col]<=win_word;row1[win_col]<=row0[win_col];
   tap9[0]<=tap9[1];tap9[1]<=tap9[2];tap9[2]<=row1[win_col];
   tap9[3]<=tap9[4];tap9[4]<=tap9[5];tap9[5]<=row0[win_col];
   tap9[6]<=tap9[7];tap9[7]<=tap9[8];tap9[8]<=win_word;
  end
 end
 reg [6:0] stv;
 wire [127:0] winacc,winacc_hi;
 // 首层位置 9..26 的像素值对所有输出通道相同。按两个通道一组，每个位置只需要两次 DSP 乘法。
 // 在 DW 阶段仅用前 9 个位置，单独的权重和激活不能误用首层共享假设。
 wire signed [15:0] stem_products [0:71];
 genvar pair_pos,pair_lane;
 generate for(pair_pos=9; pair_pos<27; pair_pos=pair_pos+1) begin:stem_shared
   for(pair_lane=0; pair_lane<2; pair_lane=pair_lane+1) begin:lanes
     localparam integer pos=(pair_pos-9)*4+pair_lane*2;
     v21_kernel_pair dual(
       .clk(clk),.valid(active9),.stem_en(stem9),
       .pixel(tap9[pair_pos%9][8*(pair_pos/9)+:8]),
       .weight_lo(kw9[pair_pos][16*pair_lane+:8]),
       .weight_hi(kw9[pair_pos][16*pair_lane+8+:8]),
       .prod_lo(stem_products[pos]),.prod_hi(stem_products[pos+1]));
   end
 end endgenerate
 genvar g9,k9;
 generate for(g9=0;g9<4;g9=g9+1)begin:window_lanes
  wire signed [15:0] prod[0:26];
  reg signed [17:0] s2[0:13];
  reg signed [19:0] s4[0:6];
  reg signed [20:0] s8[0:3];
  reg signed [21:0] s16[0:1];
  reg signed [22:0] s27;
  for(k9=0;k9<27;k9=k9+1)begin:mults
   wire signed [7:0] din=(k9<9&&!stem9)?tap9[k9%9][8*g9+:8]:tap9[k9%9][8*(k9/9)+:8];
   wire signed [7:0] coef=kw9[k9][8*g9+:8];
   if(k9>=9)begin:shared
    assign prod[k9]=stem_products[(k9-9)*4+g9];
   end else begin:single
    // 前 9 个位置在 DW 模式中每个输出通道使用自己的激活，沿用四路独立乘法。
    (* use_dsp="yes" *) reg signed [15:0] product;
    reg signed [15:0] product_q;
    always @(posedge clk)begin
     if(active9)product<=din*coef;
     product_q<=product;
    end
    assign prod[k9]=product_q;
   end
  end
  integer a9;
  always @(posedge clk)begin
   for(a9=0;a9<13;a9=a9+1)s2[a9]<=prod[2*a9]+prod[2*a9+1];
   s2[13]<=prod[26];
   for(a9=0;a9<7;a9=a9+1)s4[a9]<=s2[2*a9]+s2[2*a9+1];
   for(a9=0;a9<3;a9=a9+1)s8[a9]<=s4[2*a9]+s4[2*a9+1];
   s8[3]<=s4[6]; s16[0]<=s8[0]+s8[1];s16[1]<=s8[2]+s8[3];
   s27<=s16[0]+s16[1];
  end
  assign winacc[g9*32+:32]={{9{s27[22]}},s27};
 end endgenerate

 // V17: 4 input channels x 8 positions x 4 outputs on even word planes.
 // For odd planes the original 4-position issue reads the selected half.
 // A plane is an integer number of 32-bit words for every legal DOT packet.
 wire paired = !area[0];
 wire [1:0] advance = paired ? 2'd2 : 2'd1;
 reg odd_read;

 // A new dot product begins immediately after the preceding final input.
 reg [12:0] rdpos,basepos;
 reg [10:0] wtpos,wtbase,ci9;
 reg [2:0] grp,g0,g1,g2,g3,g4,go9;
 reg [2:0] cooldown;
 reg end9,v1,v2,v3,v4;
 reg [7:0] emit9;
 reg [31:0] dotacc[0:31];
 reg [31:0] psum0[0:255];
 reg [31:0] psum1[0:127];
 reg [31:0] psum2[0:63];

 wire rd9=state==DOT&&({1'b0,grp}<ready_groups)&&!exhausted&&room&&cooldown==0;
 wire [127:0] dotbus;
 wire [511:0] pix,wts,pix_upper;
 always @(posedge clk) if(rd9) odd_read<=rdpos[0];
 reg v5,v6,v7,v8;
 reg [2:0] g5,g6,g7,g8;
 // V21 B16。卷积矩阵按输入通道分散存入 16 个分区。每拍取 16 个输入通道，
 // 每分区的 16 个 mac2 同时处理两组各 4 像素，输出 4 个通道，极限 512 次乘加/拍。
 // 有效通道不满一组时向上取整。每一输出组的末行单独对齐，DDR 参数无需补齐。
 wire [10:0] nw=(cin+16'd15)>>4;
 reg [10:0] load_filter_base;
 always @(posedge clk) begin
   if(!resetn || soft_reset || state!=DOT) load_filter_base<=0;
   else if(load_fire && group_last) load_filter_base<=load_filter_base+nw;
 end
 reg [3:0] bank;
 reg [12:0] offset,bankbase;
 wire [31:0] part9[0:511];
 genvar b,t;
 generate for(b=0;b<16;b=b+1)begin:bank16
  // Each bank retains its own write register. The two write enables are
  // mutually exclusive. Address, enable and data advance on the same edge.
  reg pixel_we,pixel_pair,pixel_four,filter_we;
  (* DONT_TOUCH="true" *) reg [63:0] act_extra;
  reg high_slot;
  always @(posedge clk) if(rd9) high_slot<=rdpos[1];
  (* DONT_TOUCH="true" *) reg [10:0] pixel_addr;
  (* DONT_TOUCH="true" *) reg [8:0] filter_addr;
  (* DONT_TOUCH="true" *) reg [31:0] bank_data;
  (* DONT_TOUCH="true" *) reg [31:0] upper_data;
  always @(posedge clk) begin
   pixel_we<=resetn&&!soft_reset&&wide&&s_valid&&state==ACT&&bank==b;
   pixel_addr<=bankbase+offset;
   pixel_pair<=take_two; upper_data<=s_hi;
   pixel_four<=s_four;act_extra<=s_upper;
   filter_we<=load_fire&&(group_word[3:0]==b || (take_two && (group_word[3:0]+4'd1)==b));
   filter_addr<=load_filter_base+(group_word>>4);
   bank_data<=(b%2==1 && accepting && take_two)?s_hi:s_data;
  end
  // 由 ci9 和 cin 求当前分区是否有真实数据。掩码与 BRAM 输出一起延迟一拍。
  // 例如 cin=24 且 N=16 时，最后一组的分区 8..15 均送零，防止旧激活污染新的点积。
  // 乘数与被乘数同时清零，仿真中未初始化的存储内容也不参与算术。
  wire [31:0] even_word,odd_word,filter_out;
  reg lane_ok;
  always @(posedge clk) if(rd9)
    lane_ok<=(ci9!=nw-1 || cin[3:0]==0 || b<cin[3:0]);
  // 相同的 2048 个 32 位字，改成 4 × 512。ACT 一拍最多收四字，
  // 点积仍按 rdpos[1:0] 取原来的两个位置。读出的半组选择延迟和 BRAM 一致。
  wire [31:0] p0,p1,p2,p3;
  v6_store #(.AW(9)) pixels0(clk,pixel_we&&(pixel_addr[1:0]==0),pixel_addr[10:2],bank_data,
    rd9,rdpos[10:2],p0);
  v6_store #(.AW(9)) pixels1(clk,pixel_we&&!pixel_addr[1]&&(pixel_addr[0]||pixel_pair),
    pixel_addr[10:2],pixel_pair?upper_data:bank_data,rd9,rdpos[10:2],p1);
  v6_store #(.AW(9)) pixels2(clk,pixel_we&&(pixel_four||pixel_addr[1:0]==2),
    pixel_addr[10:2],pixel_four?act_extra[31:0]:bank_data,rd9,rdpos[10:2],p2);
  v6_store #(.AW(9)) pixels3(clk,pixel_we&&(pixel_four||(pixel_addr[1]&&(pixel_addr[0]||pixel_pair))),
    pixel_addr[10:2],pixel_four?act_extra[63:32]:(pixel_pair?upper_data:bank_data),rd9,rdpos[10:2],p3);
  assign even_word=high_slot?p2:p0;
  assign odd_word=high_slot?p3:p1;
  assign pix[32*b+:32]=lane_ok ? (odd_read ? odd_word : even_word) : 32'd0;
  assign pix_upper[32*b+:32]=lane_ok ? odd_word : 32'd0;
  assign wts[32*b+:32]=lane_ok ? filter_out : 32'd0;
  v6_store #(.AW(9)) filters(clk,filter_we,filter_addr,bank_data,
    rd9,wtpos[8:0],filter_out);
  // rd9 -> synchronous RAM -> signed operands -> product -> accumulator.
  // Propagate bubbles too. Only issue stops when outq applies backpressure.
  // F16 防止等价寄存器被折成一根跨 16 个分区的控制长线。
  // 1 个共享 *_ram 驱动 16 个 *_in，每个 *_in 再驱动局部 4 个控制点。
  // 保持原先两拍时序，只限制物理共享。*_ram 本身仍可由实现工具优化。
  reg first_ram,valid_ram;
  (* DONT_TOUCH="true" *) reg first_in,valid_in;
  (* DONT_TOUCH="true" *) reg [3:0] local_first,local_valid;
  always @(posedge clk)begin
    first_ram<=ci9==0;
    first_in<=first_ram;
    local_first<={4{first_in}};
    if(!resetn||soft_reset||state!=DOT)begin
      valid_ram<=0;valid_in<=0;local_valid<=0;
    end else begin
      valid_ram<=rd9;
      valid_in<=valid_ram;
      local_valid<={4{valid_in}};
    end
  end
  (* DONT_TOUCH="true" *) reg [3:0] first_pack,valid_pack,valid_product;
  // One copy of the existing first stage per dot. Same D, same edge.
  (* DONT_TOUCH="true" *) reg [15:0] first_product;
  always @(posedge clk)begin
    first_pack<=local_first; first_product<={{4{first_pack[3]}},{4{first_pack[2]}},{4{first_pack[1]}},{4{first_pack[0]}}};
    valid_pack<=local_valid; valid_product<=valid_pack;
    if(!resetn||soft_reset||state!=DOT)begin
      valid_pack<=0;valid_product<=0;
    end
  end
  for(t=0;t<16;t=t+1)begin:dot
   v17_mac2 u_pair(.clk(clk),
     .lo(pix[32*b+8*(t/4)+:8]),.hi(pix_upper[32*b+8*(t/4)+:8]),
     .wt(wts[32*b+8*(t%4)+:8]),.first(first_product[t]),.valid(valid_product[t/4]),
     .sum0(part9[16*b+t]),.sum1(part9[256+16*b+t]));
  end
 end endgenerate
 generate for(t=0;t<4;t=t+1)begin:emit4
  assign dotbus[t*32+:32]=dotacc[t];
 end endgenerate
 integer z9;
 always @(posedge clk)begin
  if(state==DECODE)begin bank<=0;bankbase<=0;offset<=0;end
  else if(wide&&state==ACT&&s_valid)begin
   if(s_four ? (offset==plane_end4) : (take_two ? (offset==plane_end2) : (offset==plane_end1)))begin
    offset<=0;bank<=bank+1;
    if(bank==15)bankbase<=bankbase+area;
   end else offset<=offset+input_step;
  end
  if(!resetn||soft_reset||!flow)begin
   qp<=0;qr<=0;used<=0;sent<=0;exhausted<=0;
   ra9<=0;col<=0;line<=0;sampled<=0;scan_ram<=0;scan_reg<=0;active9<=0;stv<=0;
   rdpos<=0;basepos<=0;wtpos<=0;wtbase<=0;ci9<=0;grp<=0;
   end9<=0;v1<=0;v2<=0;v3<=0;v4<=0;v5<=0;v6<=0;v7<=0;v8<=0;emit9<=0;cooldown<=0;
   pixel_count<=oh*ow; expected<=addop?head[13][15:0]:pixel_count*(cout>>2);
  end else begin
   // 两个 FIFO 共用读写指针、使能和余量。部分和未完成或下游反压时一起暂停。
   if(push && twin_raster)twin_fifo[qp]<=twin_packed;
   if(push)begin outq[qp]<=(vp&&add_q14)?q14_packed:rq_packed;qp<=qp+1;end
   if(pop)begin qr<=qr+1;sent<=sent+out_step;end
   if(push&&!pop)used<=used+1;else if(pop&&!push)used<=used-1;
   scan_ram<=scan;scan_reg<=scan_ram;sampled<=scan_reg;
   if(scan)begin
    if(first_dw_pair)begin ra9<=ra9+2;if(ra9==act_end2)exhausted<=1;end
    else begin ra9<=ra9+1;if(ra9==act_end1)exhausted<=1;end
   end
   active9<=stem_valid||(sampled&&in_window)||(d_sample&&d_window);stv<={stv[5:0],active9};
   if(d_step)col<=dx;
   else if(sampled)begin
    if(first_dw_pair ? (col==64) : (col==iw-1))begin col<=0;line<=line+1;end else col<=col+1;
   end
   if(cooldown!=0)cooldown<=cooldown-1;
   if(rd9)begin
    if(ci9==nw-1)begin
     ci9<=0;
     // 原 DOT 每次提交 8 或 4 个空间点，每拍输出一个。
     // 当前模式每拍同时重量化两个点，4 拍或 2 拍即可排空。nw 为完成这批点所需的通道组数。
     if(twin_raster)begin
      if(paired&&nw<4)cooldown<=4-nw;else if(!paired&&nw<2)cooldown<=2-nw;
     end else begin
      if(paired&&nw<8)cooldown<=8-nw;else if(!paired&&nw<4)cooldown<=4-nw;
     end
     if(basepos==area-advance)begin
      rdpos<=0;basepos<=0;wtbase<=wtbase+nw;wtpos<=wtbase+nw;
      if(grp==(cout>>2)-1)exhausted<=1;else grp<=grp+1;
     end else begin
      rdpos<=basepos+advance;basepos<=basepos+advance;wtpos<=wtbase;
     end
    end else begin ci9<=ci9+1;wtpos<=wtpos+1;rdpos<=rdpos+area;end
   end
   // n 发地址，n+1 锁存有符号操作数，n+2 拼接，n+3 乘法，n+4 借位校正，
   // n+5 完成各通道局部累加；随后每拍将分区数减半。valid 与组号必须等长延迟。
   end9<=rd9&&ci9==nw-1;g0<=grp;
   v1<=end9;g1<=g0;v2<=v1;g2<=g1;
   v3<=v2;g3<=g2;v4<=v3;g4<=g3;
   v5<=v4;g5<=g4;
   v6<=v5;g6<=g5;
   v7<=v6;g7<=g6;
   v8<=v7;g8<=g7;
   if(v5)begin
    for(z9=0;z9<128;z9=z9+1)begin
     psum0[z9]<=part9[z9]+part9[z9+128];
     psum0[z9+128]<=part9[z9+256]+part9[z9+384];
    end
   end
   if(v6)begin
    for(z9=0;z9<64;z9=z9+1)begin
     psum1[z9]<=psum0[z9]+psum0[z9+64];
     psum1[z9+64]<=psum0[z9+128]+psum0[z9+192];
    end
   end
   if(v7)begin
    for(z9=0;z9<32;z9=z9+1)begin
     psum2[z9]<=psum1[z9]+psum1[z9+32];
     psum2[z9+32]<=psum1[z9+64]+psum1[z9+96];
    end
   end
   if(v8)begin
    for(z9=0;z9<16;z9=z9+1)begin
     dotacc[z9]<=psum2[z9]+psum2[z9+16];
     dotacc[z9+16]<=psum2[z9+32]+psum2[z9+48];
    end
    emit9<=twin_raster?(paired?8'h0f:8'h03):(paired?8'hff:8'h0f);go9<=g8;
   end else begin
    emit9<=emit9>>1;
    // 低 4 项是第一个像素的 4 个输出通道，高 4 项是相邻像素。
    if(twin_raster)begin
     for(z9=0;z9<24;z9=z9+1)dotacc[z9]<=dotacc[z9+8];
    end else begin
     for(z9=0;z9<28;z9=z9+1)dotacc[z9]<=dotacc[z9+4];
    end
   end
  end
 end
 wire [4:0] qbase=state==DOT?{go9,2'b00}:oc_base[4:0];
 // V19 C: sample the bias in parallel with the last DOT reduction.
 // g8 becomes go9 on the same edge. While emit9 shifts or stalls,
 // keep the bias for that output group. WIN and REQ have stable
 // group_id well before their first rq_go. Vector ops bypass bias.
 wire [4:0] bias_next=(state==DOT)?{g8,2'b00}:oc_base[4:0];
 wire [127:0] stream_acc=state==DOT?dotbus:winacc;

 generate for(t=0;t<4;t=t+1)begin:pack4
  assign rq_packed[t*8+:8]=(relu6&&rq_value[t]<0)?8'd0:rq_value[t][7:0];
 end endgenerate


 wire rq_go=vissue||(state==DOT&&emit9[0])||(state==WIN&&stv[6])||((state==REQ&&mac_drained)||state==VREQ||state==VREQB||state==VFINAL);
 wire vector_mode=(opcode==1||opcode==2);
 // R16。原 H125 布线最差路径由输入 BRAM 输出经 8 选 1 到重量化 DSP。
 // VWAIT 发第二个地址，后续 VREQ、VWAITQ 等待第一组量化结果时 BRAM 保持不变。
 // 在 VWAITQ 提前锁存第二个输入字。非阻塞赋值保证 VREQB 看到上一沿捕获的字。
 // 普通卷积和 VPIPE 残差并行通路不使用本字，不改变其时序。
 always @(posedge clk) if(state==VWAITQ) vec_word_b<=act_read;
 genvar lane;
 generate for(lane=0;lane<4;lane=lane+1)begin:rq
  wire[31:0]vword=(state==VREQ)?vec_word_a:vec_word_b;
  reg signed [31:0] bias_q;
  always @(posedge clk) if(state!=DOT || v8)
   bias_q<=bias_mem[bias_next+lane];
  wire signed[31:0]value=vp?vacc[lane*32+:32]:vector_mode?((state==VREQ||state==VREQB)?
   $signed({{24{vword[lane*8+7]}},vword[lane*8+:8]}):accum[lane]):(flow?stream_acc[lane*32+:32]:accum[lane])+bias_q;
  wire[4:0]coeff=vp?{3'b0,vcoeff}:vector_mode?((state==VREQB)?1:(state==VFINAL)?2:0):qbase+lane;
  // 第二像素使用同一输出组的偏置、乘数、右移量及激活标志。
  // 保留逐像素的有符号 INT32 加法与原 8 级 requantize，禁止把量化跨过 DW 再做。
  // 首个 DW 和 PW 使用同一条宽输出通道，按已锁存的包类型选右窗口或 PW 点积。
  wire signed [31:0] upper_acc=first_dw_pair ? winacc_hi[32*lane+:32] : dotacc[4+lane];
  wire signed [31:0] twin_acc=upper_acc+bias_q;
  wire signed [31:0] twin_result;
   // stride=2 PW 与 Add 分属不同状态。并行残差借用第二重量化器，
   // 支路 B 固定用系数 1，不加偏置、不截成 INT8。也不施加 PW 的激活。
   wire [4:0] upper_coeff=fast_add ? 5'd1 : coeff;
   assign vresult_b[lane*32+:32]=twin_result;
   requantize u_hi(.clk(clk),.resetn(resetn&&!soft_reset),.in_valid(rq_go&&(twin_raster||fast_add)),
    .acc(fast_add ? vacc_b[lane*32+:32] : twin_acc),
    .multiplier(mult_mem[upper_coeff]),.shift(shift_mem[upper_coeff]),.clip8(!fast_add),
   .out_valid(twin_valid[lane]),.result(twin_result));
  assign twin_packed[lane*8+:8]=(relu6&&twin_result[31])?8'd0:twin_result[7:0];
  requantize u_rq(.clk(clk),.resetn(resetn&&!soft_reset),.in_valid(rq_go),.acc(value),
   .multiplier(mult_mem[coeff]),.shift(shift_mem[coeff]),.clip8(!fc&&(!addop||(vp&&vcoeff==2)||state==VFINAL)),
   .out_valid(rq_valid[lane]),.result(rq_value[lane]));
 end endgenerate
 // synthesis translate_off
 always @(posedge clk) if(resetn&&!soft_reset&&state==WIN&&first_dw_pair)begin
   if(scan&&(ra9[0]||ra9>=16900))$fatal(1,"S16 pair read out of range");
   if(sampled&&(col>64||line>=130))$fatal(1,"S16 pair counters");
   if({rq_valid[3],rq_valid[2],rq_valid[1],rq_valid[0]}!==twin_valid || used>63)$fatal(1,"S16 quantizer skew");
 end
 always @(posedge clk) if(resetn && !soft_reset && fast_add)begin
   if(used>63 || (twin_valid[0]!==rq_valid[0]))$fatal(1,"A16 output credit or quantizer skew");
   if(vissue && vcoeff!=0)$fatal(1,"A16 coefficient A");
 end
 always @(posedge clk) if(resetn && !soft_reset && stream_dw && twin_raster) begin
  if(used>63 || d_used>63)$fatal(1,"P16 FIFO overflow");
  if(rq_valid[0]!==twin_valid[0])$fatal(1,"P16 quantizer skew");
  if(paired_dw && (d_valid!==high_valid))$fatal(1,"D16 DW quantizer skew");
  if(d_step && dx>=d_width)$fatal(1,"P16 horizontal range");
 end
 // synthesis translate_on
 wire last_pixel=(x==ow-1&&y==oh-1&&group_id==(cout>>2)-1);
 // D16 步长 1 的右列窗口与左列共用卷积核、偏置和量化参数。两列采用独立激活，
 // 不能套用首层同像素、不同卷积核的打包方式。保留两拍乘法和五拍归约，匹配 stv[6]。
 genvar dg,dk;
 generate for(dg=0;dg<4;dg=dg+1)begin:right_lanes
    reg signed [17:0] level2[0:4];
    reg signed [19:0] level4[0:2];
    reg signed [20:0] level8[0:1];
    reg signed [21:0] level16;
    reg signed [22:0] final_q;
    wire signed [15:0] values[0:8];
    for(dk=0;dk<9;dk=dk+1)begin:tap
        wire signed [7:0] x=tap_hi[dk][8*dg+:8];
        wire signed [7:0] w=kw9[dk][8*dg+:8];
        (* use_dsp="yes" *) reg signed [15:0] product;
        reg signed [15:0] q;
        always @(posedge clk)begin
            if(active9 && (first_dw_pair||paired_dw))product<=x*w;
            q<=product;
        end
        assign values[dk]=q;
    end
    integer k;
    always @(posedge clk)begin
        for(k=0;k<4;k=k+1)level2[k]<=values[k*2]+values[k*2+1];
        level2[4]<=values[8];
        level4[0]<=level2[0]+level2[1];
        level4[1]<=level2[2]+level2[3];
        level4[2]<=level2[4];
        level8[0]<=level4[0]+level4[1];
        level8[1]<=level4[2];
        level16<=level8[0]+level8[1];
        final_q<=level16;
    end
    assign winacc_hi[32*dg+:32]={{9{final_q[22]}},final_q};
 end endgenerate

 genvar di;
 generate for(di=0;di<4;di=di+1)begin:dw_rq
  reg signed [31:0] acc_q,acc_q_hi;
  reg [31:0] coeff_q;
  reg [5:0] shift_q;
  reg take_q;
  wire signed [31:0] result;
  always @(posedge clk)begin
   take_q<=resetn&&!soft_reset&&stream_dw&&stv[6];
   acc_q<=winacc[32*di+:32]+d_bias[di];
   acc_q_hi<=winacc_hi[32*di+:32]+d_bias[di];
   coeff_q<=d_mult[di];shift_q<=d_shift[di];
  end
  requantize u_rq(.clk(clk),.resetn(resetn&&!soft_reset),.in_valid(take_q),
   .acc(acc_q),.multiplier(coeff_q),.shift(shift_q),.clip8(1'b1),
   .out_valid(d_valid[di]),.result(result));
  // 两路使用相同的输出通道参数，各自执行原来的 INT32 乘法、舍入及限幅。
  wire signed [31:0] result_hi;
  requantize u_q_right(.clk(clk),.resetn(resetn&&!soft_reset),.in_valid(take_q&&paired_dw),
   .acc(acc_q_hi),.multiplier(coeff_q),.shift(shift_q),.clip8(1'b1),
   .out_valid(high_valid[di]),.result(result_hi));
  assign d_packed_hi[8*di+:8]=(head[13][3]&&result_hi[31])?8'b0:result_hi[7:0];
  assign d_packed[8*di+:8]=(head[13][3]&&result[31])?8'b0:result[7:0];
 end endgenerate

 assign m_valid=stream_dw ? (d_used!=0) : flow ? (used!=0) : (state==OUT||state==GOUT||state==ARGOUT||state==EOUT||state==ERROR);
 // 对外汇报的 core_tx 和输出长度按 32 位字计。未配对时 m_hi 固定为零。
 assign m_hi=m_pair ? (stream_dw ? d_high[d_qr] : twin_fifo[qr]) : 32'd0;
 assign m_data=stream_dw ? d_fifo[d_qr] : flow ? outq[qr] : (state==ERROR)?(32'he00d0000|error_code):(state==ARGOUT)?{27'b0,best_class}:
   (state==GOUT)?gap_result:(state==EOUT)?act_read:fc?qword[emit_lane]:packed_out;
 assign m_last=stream_dw ? (d_sent==d_expected-out_step) : flow ? (sent==expected-out_step) : (state==ERROR||state==ARGOUT)||(state==GOUT&&gindex==act_end1)||
   (state==EOUT&&idx==act_end1)||(state==OUT&&!fc&&(vector_mode?vec_index==head[13]-1:last_pixel));
 assign m_keep=15;assign s_ready=(accepting||state==HDR||state==ACT||state==WEIGHT||state==BIAS||state==MULT||state==SHIFT||state==FLOAD);
 assign status={26'b0,state}|((state!=IDLE)?32'h100:0)|(done?32'h200:0)|((error_code!=0)?32'h400:0);
 assign argmax={27'b0,best_class};
 (* DONT_TOUCH="true" *) reg [31:0] gap_input;
 always @(posedge clk)gap_input<=act_read;
 wire signed[31:0]ga0={{24{gap_input[7]}},gap_input[7:0]},ga1={{24{gap_input[15]}},gap_input[15:8]},ga2={{24{gap_input[23]}},gap_input[23:16]},ga3={{24{gap_input[31]}},gap_input[31:24]};
 // One synchronous read port per store. Keep the previous word when read is disabled.
 // Stage the next 3x3 tap during MAC, including the transition to a new plane.
 wire tap=(state==MAC)&&(dw4||(opcode==0&&kernel==3))&&
          (kx!=2||ky!=2||(!dw4&&ic!=cin-1));
 reg[17:0] tapbase;
 wire [17:0] tapaddr=tapbase+((kx!=2)?18'd1:(ky!=2)?iw-2:plane-(iw<<1)-2);
 always @(posedge clk) if(state==READ)tapbase<=byte_address;else if(tap)tapbase<=tapaddr;
 wire prefetch=(stream_mac&&!wide&&ic!=cin-1)||tap;
 wire load_act=vread||scan||state==READ||state==VREAD||state==VWAIT||state==GREAD||state==EREAD||prefetch;
 wire [14:0] ar= vp?vaddr:scan?ra9: tap?(dw4?tapaddr[14:0]:tapaddr[16:2]):prefetch ? next_act_address : act_address;
 // READ seeds wr_q. A contiguous MAC train always advances by one
 // kernel word, including a 3x3 tap or input-channel transition.
 reg [12:0] wr_q;
 wire [12:0] wr= prefetch ? wr_q+13'd1 : waddr[12:0];

 // A: registered addresses with matching enables on both legacy stores.
 reg [14:0] ar_q;
 reg re_act,re_weight;
 always @(posedge clk)begin
  ar_q<=ar;wr_q<=wr;
  re_act<=resetn&&!soft_reset&&load_act;
  re_weight<=resetn&&!soft_reset&&(state==READ||prefetch);
 end
 // Register the sum of four signed bytes before global accumulation.
 reg signed [10:0] gap_word;
 always @(posedge clk) gap_word<=ga0+ga1+ga2+ga3;
 reg [3:0] gap_pipe;
 always @(posedge clk)
   if(!resetn||soft_reset) gap_pipe<=0;
   else gap_pipe<={gap_pipe[2:0],state==GREAD};
 wire act_wr=s_valid&&s_ready&&state==ACT&&!wide;
 // The final staged write commits before the first registered read.
 reg act_wr_q,act_pair_q;
 (* DONT_TOUCH="true" *) reg [31:0] act_d0,act_d1;
 always @(posedge clk)begin
  act_wr_q<=act_wr&&resetn&&!soft_reset;
  act_pair_q<=take_two;
  act_d0<=s_data;act_d1<=s_hi;
 end
 v20_inputs #(.EARLY_WA(1)) inputs_ram(.clk(clk),.we(act_wr_q),.wa(idx[14:0]),.swap_write_bit(swap_write_bit),.din(act_d0),
   .re_b(re_act_b),.ra_b(addr_b_q),.dout_b(act_read_b),
   .pair(act_pair_q),.din_hi(act_d1),.re(re_act),.ra(ar_q),.dout(act_read),
   .stem_layout(stem_layout),.resetn(resetn),.soft_reset(soft_reset),
   .enable(state==WIN&&stem_layout),.room(room),.oh(oh),
   .taps(stem_taps),.valid(stem_valid),.issued_done(stem_done));
 v6_store #(.AW(13)) kernel_ram(clk,kernel_we_q,kernel_addr_q,kernel_data_q,re_weight,wr_q,weight_read);


 reg [28:0] chw_check;
 (* use_dsp="no" *) reg [21:0] out_check;
 always @(posedge clk)if(state==HDR&&hi>9)out_check<=head[5][5:2]*plane_check;
 // 原 H100 的关键路径之一通往 chw_check 的乘法 DSP。
 // 第 4 号字段是 cin，收到第 8 号字段前数据已稳定。用独立寄存器隔离头字多路选择。
 // 即使输入被暂停，hi==8 时也只是重复锁存已经稳定的 cin。第 15 字的合法性检查仍用原结果。
 reg [10:0] cin_chk;
 always @(posedge clk)if(state==HDR&&hi==8)cin_chk<=head[4][10:0];
 always @(posedge clk)if(state==HDR&&hi>9)chw_check<=cin_chk*plane_check;
 always @(posedge clk)if(state==HDR&&hi>=9)plane_check<=head[6][8:0]*head[7][8:0];

 // A normal packet fills one resident tile. Retain it across the command
 // reset only. Changing shape, opcode or tag requires a full reload.
 reg resident;
 reg [3:0] saved_op;
 reg [15:0] saved_count;
 reg [10:0] saved_ci;
 reg [8:0] saved_h,saved_w;
 reg [31:0] saved_tag;
 reg shape_match;
 always @(posedge clk)begin
  if(!resetn)resident<=0;
  else if(!soft_reset)begin
   if(state==HDR&&hi==14)shape_match<=saved_op==head[1]&&saved_count==head[2]&&
     saved_ci==head[4]&&saved_h==head[6]&&saved_w==head[7];
   if(state==DECODE&&!head[14][0])resident<=0;
   if(state==ERROR || (state==FLOAD && s_valid && s_keep!=15))resident<=0;
   if(state==ACT&&s_valid&&s_keep==15&&!s_last&&act_last&&(wide||stem9))begin
    resident<=1;saved_op<=opcode;saved_count<=act_need;saved_ci<=cin;
    saved_h<=ih;saved_w<=iw;saved_tag<=head[15];
   end
  end
 end
 // V16B. During the header, latch the bounded PW weight count after
 // CIN and COUT arrive. Never put a 32x32 multiply on DECODE -> state.
 (* use_dsp="no" *) reg [14:0] pw_weight_count;
 reg [7:0] invalid;
 // Retain 32-bit header semantics. Intermediate values are ready before
 // word 15 even with stalls between header beats.
 reg [31:0] check_h,check_w;
 reg bad_window;
 always @(posedge clk)begin
  if(state==HDR&&hi==12)begin
   check_h<=(head[11]==2)?2*head[8]+1:head[8]+2;
   check_w<=(head[11]==2)?2*head[9]+1:head[9]+2;
  end
  if(state==HDR&&hi==14)bad_window<=(head[6]!=check_h)||(head[7]!=check_w);
 end
 always @(posedge clk) begin
   if(state==HDR && hi==9)
     pw_weight_count<=head[4][10:0]*head[5][5:2];
   // Word 15 (resident tag) is the only header field not yet available.
   if(state==HDR && hi==15)begin
     invalid[0]<= head[1]==12 && (head[13]>15 || head[14]>1 || head[6]>509 || head[7]>508 ||
         header_h<3 || (head[13][0] && !header_h[0]) || out_check>32768 ||
         head[3]>8192 || head[2]>32768 || head[4]>1280 || head[4]==0 ||
         head[4][1:0]!=0 || head[2]*4!=chw_check || head[12]>1);
     invalid[1]<= head[1]==2 && (head[13]==0 || head[13]>16384 || head[2]!=2*head[13] ||
           head[3]!=0 || head[5]!=4 || head[12]!=0);
     invalid[2]<= 1'b0;
     invalid[3]<= (head[1]==8||head[1]==10||head[1]==12) && (head[10]!=1 || head[11]!=1 || head[7][1:0]!=0 ||
        head[6]!=head[8] || head[7]!=head[9] || head[7]==0 || head[6]==0 ||
        (head[1]==10&&head[4][1:0]!=0) || head[2]*4!=chw_check);
     invalid[4]<= (head[1]==9||head[1]==11)&&(head[5]!=4||head[10]!=3||
        (head[11]!=1&&head[11]!=2)||head[8]==0||head[9]==0||
        bad_window||
        head[2]!=plane_check||(head[1]==11&&(head[4]!=3||head[3]!=27)));
     invalid[5]<= head[1]==9 && (head[4]!=1 || head[5]!=4 || head[10]!=3 ||
        head[3]!=9 || head[2]!=plane_check || (head[11]!=1 && head[11]!=2));
     invalid[6]<= (head[1]==0||head[1]==8||head[1]==10||head[1]==12) && head[10]==1 &&
        (head[5]<4 || head[5]>32 || head[5][1:0]!=0 || head[4]>1280 || head[3]!=pw_weight_count);
     invalid[7]<= head[0]!=((head[1]==10||head[1]==12)?32'h50414342:32'h50414331)||head[2]==0||head[2]>32768||head[3]>8192||head[4]==0||head[4]>1280||
      (head[1]!=0&&head[1]!=1&&head[1]!=2&&head[1]!=4&&head[1]!=5&&head[1]!=6&&head[1]!=7&&head[1]!=8&&head[1]!=9&&head[1]!=10&&head[1]!=11&&head[1]!=12);
   end
 end
 reg bias_wr,mult_wr,shift_wr;
 reg [4:0] coeff_index;
 (* DONT_TOUCH="true" *) reg [31:0] coeff_payload;
 always @(posedge clk)begin
   bias_wr<=resetn&&!soft_reset&&s_valid&&state==BIAS;
   mult_wr<=resetn&&!soft_reset&&s_valid&&state==MULT;
   shift_wr<=resetn&&!soft_reset&&s_valid&&state==SHIFT;
   coeff_index<=idx[4:0]; coeff_payload<=s_data;
   if(bias_wr)bias_mem[coeff_index]<=coeff_payload;
   if(mult_wr)mult_mem[coeff_index]<=coeff_payload;
   if(shift_wr)shift_mem[coeff_index]<=coeff_payload[5:0];
 end
 integer j;
 always @(posedge clk)begin
  if(!resetn||soft_reset)begin
   state<=IDLE;fg<=0;fi<=0;fgroups<=1;hi<=0;idx<=0;opcode<=0;act_need<=0;weight_need<=0;cin<=1;cout<=4;ic<=0;group_id<=0;
   iw<=1;ih<=1;ow<=1;oh<=1;x<=0;y<=0;kernel<=1;stride<=1;kx<=0;ky<=0;dwlane<=0;relu6<=0;
   channel_base<=0;byte_sel<=0;plane<=1;area<=1;gpos<=0;gindex<=0;vec_index<=0;
   packed_out<=0;emit_lane<=0;gap_acc<=0;gap_result<=0;best_score<=32'sh80000000;best_class<=0;done<=0;
   error_code<=0;job_count<=0;core_cycles<=0;run_cycles<=0;load_cycles<=0;tx_cycles<=0;stall_cycles<=0;rx_words<=0;tx_words<=0;
   for(j=0;j<4;j=j+1)begin accum[j]<=0;qword[j]<=0;vec_a[j]<=0;vec_b[j]<=0;end
  end else begin
   if((state>=HDR&&state<=SHIFT)||state==FLOAD||state==PWLOAD||accepting)load_cycles<=load_cycles+1;
   if((state>=INIT&&state<=EOUT)||flow||wait_data)run_cycles<=run_cycles+1;
   if((flow||wait_data||(state>=INIT&&state<=EOUT))&&state!=OUT&&state!=GOUT&&state!=ARGOUT&&state!=EOUT)core_cycles<=core_cycles+1;
   if(s_valid&&s_ready)rx_words<=rx_words+input_step;
   if(m_valid)tx_cycles<=tx_cycles+1;
   if(m_valid&&!m_ready)stall_cycles<=stall_cycles+1;
   if(m_valid&&m_ready)tx_words<=tx_words+out_step;
   if(mac_p)begin
     if(pw4)for(j=0;j<12;j=j+1)extra[j]<=extra[j]+$signed(more_q[j*26+:26]);
     for(j=0;j<4;j=j+1)begin
      if(dw4)accum[j]<=accum[j]+dw_q[j];
      else if(!dw||lane_p==j)accum[j]<=accum[j]+$signed(products_q[j*26+:26]);
     end
   end
   if(s_valid&&s_ready&&s_keep!=15)begin state<=ERROR;error_code<=1;end
   else if(load_fire&&s_last!=load_last)begin state<=ERROR;error_code<=22;end
   else case(state)
    IDLE:if(arm)begin state<=HDR;hi<=0;done<=0;error_code<=0;end
    HDR:if(s_valid)begin
     head[hi]<=s_data;
     if(s_last)begin state<=ERROR;error_code<=2;end
     else if(hi==15)state<=DECODE;else hi<=hi+1;
    end
    DECODE:begin
     opcode<=head[1][3:0];act_need<=head[2][15:0];weight_need<=head[3][15:0];cin<=head[4][10:0];cout<=head[5][5:0];
     ih<=head[6][8:0];iw<=head[7][8:0];oh<=head[8][8:0];ow<=head[9][8:0];kernel<=head[10][1:0];stride<=head[11][1:0];relu6<=head[12][0];
     plane<=plane_check[15:0];area<=plane_check[17:2];idx<=0;state<=head[14][0]?((head[1]==10||head[1]==12)?BIAS:WEIGHT):ACT;
     fg<=0;fi<=0;fgroups<=head[5][5:2];
     if(invalid[0])begin state<=ERROR;error_code<=17;end
     else if(invalid[1])begin state<=ERROR;error_code<=18;end
     else if(head[14][0]&&(!resident||!shape_match||head[15]!=saved_tag||head[15]==0||
         (head[1]!=10&&head[1]!=11&&head[1]!=12)))begin state<=ERROR;error_code<=16;end
     else if(invalid[3])begin state<=ERROR;error_code<=14;end
     else if(invalid[4])begin state<=ERROR;error_code<=15;end
     else if(invalid[5])begin state<=ERROR;error_code<=15;end
     else if(invalid[6])begin state<=ERROR;error_code<=13;end
     else if(invalid[7])begin state<=ERROR;error_code<=3;end

    end
    ACT:if(s_valid)begin
     if(act_last)begin idx<=0;
      if(opcode==4||opcode==6)begin
       if(!s_last)begin state<=ERROR;error_code<=4;end else state<=opcode==4?GREAD:EREAD;
      end else if(s_last)begin state<=ERROR;error_code<=5;end
      else state<=(opcode==1||opcode==2||wide)?BIAS:WEIGHT;
     end else if(s_last)begin state<=ERROR;error_code<=6;end else idx<=idx+input_step;
    end
    WEIGHT:if(s_valid)begin
     if(s_last)begin state<=ERROR;error_code<=7;end
     else if(weight_last)begin idx<=0;state<=BIAS;end else idx<=idx+16'd1;
    end
    BIAS:if(s_valid)begin 
     if(s_last)begin state<=ERROR;error_code<=8;end else if(idx==cout-1)begin idx<=0;state<=MULT;end else idx<=idx+1;
    end
    MULT:if(s_valid)begin 
     if(s_last||s_data==0||s_data[31])begin state<=ERROR;error_code<=9;end else if(idx==cout-1)begin idx<=0;state<=SHIFT;end else idx<=idx+1;
    end
    SHIFT:if(s_valid)begin 
     if(s_data<1||s_data>62)begin state<=ERROR;error_code<=10;end
     else if(idx==cout-1 && fused)begin
      if(s_last)begin state<=ERROR;error_code<=11;end
      else begin idx<=0;fg<=0;fi<=0;state<=FLOAD;end
     end else if(idx==cout-1 && wide)begin
      if(s_last)begin state<=ERROR;error_code<=11;end
      else begin idx<=0;state<=PWLOAD;end
     end else if(idx==cout-1)begin if(!s_last)begin state<=ERROR;error_code<=11;end else begin idx<=0;state<=(dw4||stem9)?WIN:addop?VPIPE:vector_mode?VREAD:INIT;end end
     else if(s_last)begin state<=ERROR;error_code<=12;end else idx<=idx+1;
    end
    FLOAD:if(s_valid)begin
     // Writes are pipelined above.
     if(s_last)begin state<=ERROR;error_code<=19;end
     else if((fi>=13&&fi<=16&&(s_data==0||s_data[31])) ||
             (fi>=17&&(s_data==0||s_data>62)))begin state<=ERROR;error_code<=20;end
     else if(fi==20)begin
      fi<=0;fg<=fg+1;
      if(last_group)begin fg<=0;state<=PWLOAD;end
     end else fi<=fi+1;
    end
    PWLOAD:state<=DOT;
    DOT,WIN,VPIPE:if(stream_dw?(m_valid&&m_ready&&m_last):(pop&&sent==expected-out_step))begin
     if(state==DOT&&(loading||ready_groups!=fgroups))begin state<=ERROR;error_code<=23;end
     else begin state<=IDLE;done<=1;job_count<=job_count+1;end
    end
    INIT:begin for(j=0;j<12;j=j+1)extra[j]<=0;for(j=0;j<4;j=j+1)accum[j]<=0;ic<=0;kx<=0;ky<=0;channel_base<=0;dwlane<=0;state<=COORD;end
    COORD:state<=READ;
    READ:begin byte_sel<=byte_address[1:0];state<=MAC;end
    MAC:begin
     if(tap)byte_sel<=tapaddr[1:0];
     if(dw&&dwlane!=3)begin dwlane<=dwlane+1;channel_base<=channel_base+plane;state<=READ;end
     else begin
      dwlane<=0;if(dw)channel_base<=0;
      if(fc||kernel==1)begin
       if(ic==cin-1)state<=REQ;else begin
        ic<=ic+1;channel_base<=channel_base+plane;
        if(fc||(!dw&&kernel==1))begin byte_sel<=next_byte_address[1:0];state<=MAC;end
        else state<=READ;
       end
      end else if(kx==2)begin kx<=0;
       if(ky==2)begin ky<=0;if(dw||ic==cin-1)state<=REQ;else begin ic<=ic+1;channel_base<=channel_base+plane;state<=tap?MAC:READ;end end
       else begin ky<=ky+1;state<=tap?MAC:READ;end
      end else begin kx<=kx+1;state<=tap?MAC:READ;end
     end
    end
    REQ:if(mac_drained)state<=RWAIT;
    RWAIT:if(rq_valid[0])begin
     for(j=0;j<4;j=j+1)begin qword[j]<=rq_value[j];packed_out[j*8+:8]<=(relu6&&rq_value[j]<0)?8'd0:rq_value[j][7:0];end
     emit_lane<=0;state<=OUT;
    end
    OUT:if(m_ready)begin
     if(fc)begin
      if($signed(qword[emit_lane])>best_score)begin best_score<=qword[emit_lane];best_class<=oc_base+emit_lane;end
      if(oc_base+emit_lane==18)state<=ARGOUT;
      else if(emit_lane==3)begin group_id<=group_id+1;state<=INIT;end else emit_lane<=emit_lane+1;
     end else if(vector_mode)begin
      if(vec_index==head[13]-1)begin state<=IDLE;done<=1;job_count<=job_count+1;end
      else begin vec_index<=vec_index+1;state<=VREAD;end
     end
     else if(last_pixel)begin state<=IDLE;done<=1;job_count<=job_count+1;end
     else state<=NEXT;
    end
    NEXT:if(pw4&&x[1:0]!=3)begin
     // Shift only after an accepted output. Reuse the exact four requantizers.
     for(j=0;j<4;j=j+1)accum[j]<=extra[j];
     for(j=0;j<8;j=j+1)extra[j]<=extra[j+4];
     x<=x+1;state<=REQ;
    end else begin if(x==ow-1)begin x<=0;if(y==oh-1)begin y<=0;group_id<=group_id+1;end else y<=y+1;end else x<=x+1;state<=INIT;end
    // 两个输入分别以Q14系数重标定，INT32相加，再同样的半远离零舍入。
    VREAD:state<=VWAIT;
    VWAIT:state<=VDATA;
    VDATA:begin vec_word_a<=act_read;state<=VREQ;end
    VREQ:state<=VWAITQ;
    VWAITQ:if(rq_valid[0])begin
     if(addop)begin for(j=0;j<4;j=j+1)vec_a[j]<=rq_value[j];state<=VREQB;end
     else begin for(j=0;j<4;j=j+1)packed_out[j*8+:8]<=rq_value[j][7:0];state<=OUT;end
    end
    VREQB:state<=VWAITB;
    VWAITB:if(rq_valid[0])begin for(j=0;j<4;j=j+1)vec_b[j]<=rq_value[j];state<=VSUM;end
    VSUM:begin for(j=0;j<4;j=j+1)accum[j]<=vec_a[j]+vec_b[j];state<=VFINAL;end
    VFINAL:state<=RWAIT;
    GREAD,GWAIT:begin
     if(state==GREAD)begin
      if(gpos==area-1)state<=GWAIT;
      else begin gindex<=gindex+1;gpos<=gpos+1;end
     end
     if(gap_pipe[3])begin
       gap_acc<=gap_acc+gap_word;
       if(state==GWAIT&&gap_pipe[2:0]==0)begin gap_result<=gap_acc+gap_word;state<=GOUT;end
     end
    end
    GOUT:if(m_ready)begin
     if(gindex==act_end1)begin state<=IDLE;done<=1;job_count<=job_count+1;end
     else begin gindex<=gindex+1;gpos<=0;gap_acc<=0;state<=GREAD;end
    end
    ARGOUT:if(m_ready)begin state<=IDLE;done<=1;job_count<=job_count+1;end
    EREAD:state<=EWAIT;
    EWAIT:state<=EOUT;
    EOUT:if(m_ready)begin if(idx==act_end1)begin state<=IDLE;done<=1;end else begin idx<=idx+1;state<=EREAD;end end
    ERROR:if(m_ready)begin state<=IDLE;done<=1;end
    default:state<=IDLE;
   endcase
   // 宽模式由冻结计划指定。收到与本地解码不符的四字包时显式停机，禁止静默错位。
   if(s_valid && s_ready && s_four &&
      (!wide || state!=ACT || !s_pair || area[1:0]!=0 || idx[1:0]!=0 || act_need[1:0]!=0))begin
      state<=ERROR;error_code<=24;
   end
  end
 end
endmodule

module v6_store #(parameter AW=15)(
 input wire clk,we,input wire [AW-1:0] wa,input wire [31:0] din,
 input wire re,input wire [AW-1:0] ra,output wire [31:0] dout);
 xpm_memory_sdpram #(
  .ADDR_WIDTH_A(AW),.ADDR_WIDTH_B(AW),.BYTE_WRITE_WIDTH_A(32),
  .CLOCKING_MODE("common_clock"),.MEMORY_SIZE(32*(1<<AW)),
  .MEMORY_PRIMITIVE("block"),.READ_DATA_WIDTH_B(32),.WRITE_DATA_WIDTH_A(32),
  .READ_LATENCY_B(1),.WRITE_MODE_B("no_change"),.USE_MEM_INIT(0)
 ) store(.clka(clk),.clkb(clk),.ena(we),.wea(we),.addra(wa),.dina(din),
  .enb(re),.addrb(ra),.doutb(dout),.rstb(1'b0),.regceb(1'b1),.sleep(1'b0),
  .injectdbiterra(1'b0),.injectsbiterra(1'b0),.dbiterrb(),.sbiterrb());
endmodule


