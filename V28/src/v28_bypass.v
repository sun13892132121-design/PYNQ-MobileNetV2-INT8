`timescale 1ns/1ps
// 片上投影旁路。只接受冻结计划中 11 个残差包和 1 个末端池化包。
// 上一层的 CHW 写回在提交时同时进入 128 KiB 循环缓存。对齐的整段最长 96 KiB，
// 不需要再次占用主 URAM 读口。地址按字节地址 [16:4] 循环，每项包含 16 个 INT8。
module v28_bypass(
 input wire clk, resetn, clear, arm, residual,
 input wire tap_valid, input wire [12:0] tap_addr,b_base,tap_step,input wire [511:0] tap_data,
 input wire [15:0] out_count,
 input wire s_valid,s_four,s_pair,s_last,input wire [127:0] s_block,
 output wire s_ready,output wire m_valid,m_last,input wire m_ready,output wire [127:0] m_block,
 output wire [31:0] status,output reg [31:0] run_cycles,stall_cycles,tx_words,error_code
);
 localparam WAIT_ARM=0, META=1, FEED=2, FLUSH=3, FINISHED=4;
 reg [2:0] phase;
 reg [4:0] word_no;
 reg [15:0] received;
 reg [31:0] mul_a,mul_b;
 reg [5:0] shr_a,shr_b;
 wire [31:0] w=s_block[31:0];
 wire alive=resetn && !clear;
 reg [5:0] prod,cons;
 wire [5:0] used=prod-cons;
 assign s_ready=(phase==META) || (phase==FEED && used<32);
 wire accept=s_valid && s_ready;
 wire feed=accept && phase==FEED;
 wire read_b=feed && residual;
 wire [15:0] limit=residual ? out_count : 16'd20480;
 assign status={21'b0,|error_code,phase==FINISHED,phase!=FINISHED && phase!=WAIT_ARM,8'b0};
 assign m_valid=used!=0;
 assign m_last=tx_words+(residual ? 32'd4:32'd1)==out_count;
 wire pop=m_ready && m_valid;
 // 投影块一次写回 4 个通道。环形地址先扣除 0x84080 字节的原点。
 // 以 16 字节为单位，按通道跨距的 2 位异或选 bank，各通道允许同拍写入。
 function [1:0] bank_id(input [12:0] u);
    begin bank_id=u[3:2]^u[5:4]^u[7:6]^u[9:8]^u[11:10];end
 endfunction
 wire [12:0] read_index=b_base-13'h408+received[14:2];
 wire [1:0] wr_bank=bank_id(tap_addr),rd_bank=bank_id(read_index);
 reg [1:0] bank0,bank1,bank2;
 reg [127:0] a0,a1,a2;
 reg [2:0] valid_a;
 wire [511:0] b_all;
 wire [127:0] b2=b_all[128*bank2+:128];
 reg wr_q;
 always @(posedge clk)begin
    wr_q<=resetn&&tap_valid;
    if(read_b)a0<=s_block;
    a1<=a0;a2<=a1;
    bank0<=rd_bank;bank1<=bank0;bank2<=bank1;
    valid_a<=alive ? {valid_a[1:0],read_b} : 0;
 end
 genvar t;
 generate for(t=0;t<4;t=t+1)begin: forward
   wire [1:0] lane=wr_bank^t;
   wire [12:0] u=tap_addr|(lane[0]?tap_step:13'd0)|(lane[1]?(tap_step<<1):13'd0);
   reg [10:0] addr_q;
   reg [127:0] tap_q;
   always @(posedge clk)begin
     tap_q<=tap_data[128*lane+:128];addr_q<={u[12:4],u[1:0]};
   end
   xpm_memory_sdpram #(
     .MEMORY_SIZE(262144),.MEMORY_PRIMITIVE("ultra"),.CLOCKING_MODE("common_clock"),
     .ADDR_WIDTH_A(11),.ADDR_WIDTH_B(11),.WRITE_DATA_WIDTH_A(128),.BYTE_WRITE_WIDTH_A(128),
     .READ_DATA_WIDTH_B(128),.READ_LATENCY_B(3),.CASCADE_HEIGHT(1),
     .USE_MEM_INIT(0),.WRITE_MODE_B("read_first"),.SIM_ASSERT_CHK(1)
   ) forward_store (
     .clka(clk),.ena(wr_q),.wea(wr_q),.addra(addr_q),.dina(tap_q),
     .clkb(clk),.enb(read_b && rd_bank==t),.regceb(1'b1),.rstb(1'b0),
     .addrb({read_index[12:4],read_index[1:0]}),.doutb(b_all[128*t+:128]),
     .sleep(1'b0),.injectdbiterra(1'b0),.injectsbiterra(1'b0),.sbiterrb(),.dbiterrb());
 end endgenerate
 // 保持 A、B 分别舍入再求和的原有语义，最后只执行一次 Q14 舍入与饱和。
 wire [127:0] packed_sum;
 wire [15:0] va,vb;
 reg [2:0] final_q;
 genvar i;
 generate for(i=0;i<16;i=i+1) begin: lane
   wire signed [31:0] x={{24{a2[i*8+7]}},a2[i*8+:8]};
   wire signed [31:0] y={{24{b2[i*8+7]}},b2[i*8+:8]};
   wire signed [31:0] ax,by;
   v28_rescale8 left_scale(clk,alive,valid_a[2],x[7:0],mul_a,shr_a,va[i],ax);
   v28_rescale8 right_scale(clk,alive,valid_a[2],y[7:0],mul_b,shr_b,vb[i],by);
   reg signed [31:0] sum;
   always @(posedge clk)sum<=ax+by;
   add_q14_lane last_scale(clk,final_q[0],sum,packed_sum[8*i+:8]);
 end endgenerate
 always @(posedge clk) final_q<=alive ? {final_q[1:0],va[0]} : 0;
 // 末级 8×8 池化每 4 拍收齐一个通道，16 个带符号字节做四级归约。
 // 这里输出整型和，原网络的缩放由下一个全连接层完成。
 reg signed [8:0] sum2[0:7];
 reg signed [9:0] sum4[0:3];
 reg signed [10:0] sum8[0:1];
 reg signed [11:0] sum16;
 reg signed [15:0] acc;
 reg [1:0] part;
 reg [3:0] g_valid;
 integer k;
 always @(posedge clk)begin
   for(k=0;k<8;k=k+1)
    sum2[k]<=$signed(s_block[16*k+:8])+$signed(s_block[16*k+8+:8]);
   for(k=0;k<4;k=k+1)sum4[k]<=sum2[2*k]+sum2[2*k+1];
   for(k=0;k<2;k=k+1)sum8[k]<=sum4[2*k]+sum4[2*k+1];
   sum16<=sum8[0]+sum8[1];
   if(!alive)begin acc<=0; part<=0; g_valid<=0;end
   else begin
     g_valid<={g_valid[2:0],feed && !residual};
     if(g_valid[3])begin
       acc<=part==3 ? 16'sd0 : acc+sum16;
       part<=part+1'b1;
     end
   end
 end
 wire signed [31:0] pooled=acc+sum16;
 wire push=residual ? final_q[2] : (g_valid[3] && part==3);
 (* ram_style="distributed" *) reg [127:0] fifo[0:63];
 assign m_block=fifo[cons];
 always @(posedge clk)begin
   if(!alive)begin
     phase<=WAIT_ARM;word_no<=0;received<=0;prod<=0;cons<=0;
     stall_cycles<=0;run_cycles<=0;error_code<=0;tx_words<=0;
   end else begin
     if(push)begin
       fifo[prod]<=residual ? packed_sum : {96'b0,pooled};
       prod<=prod+1'b1;
     end
     if(m_valid && !m_ready)stall_cycles<=stall_cycles+1'b1;
     if(pop)begin
       cons<=cons+1'b1;
       tx_words<=tx_words+(residual ? 4:1);
       if(m_last)phase<=FINISHED;
     end
     if(phase==FEED || phase==FLUSH)run_cycles<=run_cycles+1'b1;
     if(arm)phase<=META;
     if(accept && phase==META)begin
       word_no<=word_no+1'b1;
       if(s_last || s_four)error_code<=40;
       case(word_no)
        0: if(w!=32'h50414331)error_code<=41;
        1: if(w!=(residual ? 2:4))error_code<=42;
        2: if(residual ? (w!=2*out_count || out_count>16384 || out_count[1:0]!=0):
                         (w!=20480 || out_count!=1280))error_code<=43;
        3: if(w!=0)error_code<=44;
        4: if(!residual && w!=1280)error_code<=45;
        6,7: if(!residual && w!=8)error_code<=46;
        13: if(residual && w!=out_count)error_code<=47;
        14: if(w!=0)error_code<=48;
        15: if(!residual)phase<=FEED;
        16,17,18,19: if(w!=0)error_code<=49;
        20: begin mul_a<=w;if(!w || w[31])error_code<=50;end
        21: begin mul_b<=w;if(!w || w[31])error_code<=51;end
        22: if(w!=1)error_code<=52;
        24: begin shr_a<=w[5:0];if(w<16 || w>18)error_code<=53;end
        25: begin shr_b<=w[5:0];if(w<16 || w>18)error_code<=54;end
        26: if(w!=14)error_code<=55;
        27: phase<=FEED;
        default: ;
       endcase
     end
     if(feed)begin
       if(!s_four || !s_pair || s_last!=(received+4==limit))error_code<=56;
       received<=received+4;
       if(s_last)phase<=FLUSH;
     end
     if(used==63 && push)error_code<=57;
   end
 end
 // synthesis translate_off
 always @(posedge clk)if(alive)begin
    if(used==63 && push)$fatal(1,"V28 bypass overflow");
    if(read_b && wr_q)$fatal(1,"V28 residual bank conflict");
    if(valid_a[2] && ^b2===1'bx)$fatal(1,"V28 unwritten projection");
    if(va!==vb || va!=={16{va[0]}})$fatal(1,"V28 quantizer mismatch");
 end
 // synthesis translate_on
endmodule

// 残差的两侧都是有符号 8 位，乘数是正 31 位，计划只用 16、17、18 三种右移。
// 先取绝对值再分解 31 位乘数。每通道两个 DSP，无损保留乘积和舍入进位。
module v28_rescale8(
 input wire clk,resetn,valid,input wire signed [7:0] x,input wire [31:0] factor,
 input wire [5:0] shift,output wire done,output reg signed [31:0] result
);
 reg [5:0] pipe;
 reg [4:0] neg;
 reg [7:0] mag;
 reg [15:0] lo;
 reg [14:0] hi;
 reg [1:0] sh0,sh1,sh2,sh3;
 (* use_dsp="yes" *) reg [23:0] pl;
 (* use_dsp="yes" *) reg [22:0] ph;
 (* use_dsp="no" *) reg [38:0] prod,rounded;
 reg [22:0] scaled;
 assign done=pipe[5];
 always @(posedge clk)begin
    pipe<=resetn?{pipe[4:0],valid}:0;
    neg<={neg[3:0],x[7]};
    mag<=x[7] ? (~x[7:0]+8'd1) : x[7:0];
    lo<=factor[15:0];hi<=factor[30:16];sh0<=shift[1:0];
    pl<=mag*lo;ph<=mag*hi;sh1<=sh0;
    prod<={ph,16'd0}+{15'd0,pl};sh2<=sh1;
    rounded<=prod+(39'd32768<<sh2);sh3<=sh2;
    scaled<=rounded[38:16]>>sh3;
    result<=neg[4] ? -$signed({9'd0,scaled}) : $signed({9'd0,scaled});
 end
 // synthesis translate_off
 reg signed [63:0] refp;
 reg [63:0] absp;
 reg signed [31:0] expected[0:5];
 integer j;
 always @(posedge clk)begin
    if(valid)begin
      if(shift<16 || shift>18 || factor[31])$fatal(1,"V28 residual scale");
      refp=$signed(x)*$signed(factor);
      absp=refp<0 ? -refp : refp;
      expected[0]<=refp<0 ? -((absp+(64'd1<<(shift-1)))>>shift) : ((absp+(64'd1<<(shift-1)))>>shift);
    end
    for(j=1;j<6;j=j+1)expected[j]<=expected[j-1];
    if(done && result!==expected[5])$fatal(1,"V28 residual exactness");
 end
 // synthesis translate_on
endmodule
