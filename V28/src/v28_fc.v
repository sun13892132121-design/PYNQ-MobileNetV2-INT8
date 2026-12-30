`timescale 1ns/1ps
// 最后的 1280×20 分类器。池化和只保存一次，权重从 128 位总线到达
// 当拍并行处理 4 个输入 × 4 个输出，不再先写完整权重矩阵再逐字读回。
// 第 20 个物理通道是填充，最后一个返回字仍为前 19 项的 argmax。
module v28_fc(
 input wire clk,resetn,clear,arm,
 input wire s_valid,s_last,s_four,input wire [127:0] chunk,
 output wire s_ready,output wire m_valid,m_last,input wire m_ready,
 output wire [31:0] m_data,status,
 output reg [31:0] run_cycles,stall_cycles,tx_words,error_code
);
 localparam IDLE=0,HDR=1,INPUTS=2,WEIGHTS=3,BIAS=4,MULT=5,SHIFT=6,OUT=7,FIN=8;
 reg [3:0] state;
 reg [8:0] ptr;
 reg [2:0] group_no;
 wire alive=resetn&&!clear;
 assign status={21'b0,|error_code,state==FIN,state!=IDLE && state!=FIN,4'b0,state};
 assign s_ready=state>=HDR && state<=SHIFT;
 wire take=s_ready&&s_valid;
 wire [31:0] d=chunk[31:0];
 wire load_w=state==WEIGHTS && take;
 (* ram_style="block" *) reg [71:0] act[0:319];
 reg [71:0] x;
 reg [127:0] wt;
 reg [2:0] valid,start,last;
 reg [2:0] tag[0:2];
 wire [415:0] prod;
 reg signed [25:0] p[0:15];
 reg signed [26:0] pair_a[0:3],pair_b[0:3];
 reg signed [31:0] accum[0:3];
 reg [127:0] sums[0:4],bias[0:4],mul[0:4],result[0:4];
 wire [127:0] scores;
 wire [3:0] qvalid;
 genvar k;
 generate for(k=0;k<4;k=k+1)begin: mac
   mac_array u_mac(x[18*k+:18],wt[32*k+:32],prod[104*k+:104]);
   requantize scale(clk,alive,take && state==SHIFT,
       sums[ptr][32*k+:32]+bias[ptr][32*k+:32],mul[ptr][32*k+:32],
       chunk[32*k+:6],1'b0,qvalid[k],scores[32*k+:32]);
 end endgenerate
 integer i;
 always @(posedge clk)begin
    if(take && state==INPUTS)act[ptr]<={chunk[113:96],chunk[81:64],chunk[49:32],chunk[17:0]};
    if(load_w)begin x<=act[ptr];wt<=chunk;end
    valid<=alive?{valid[1:0],load_w}:0;
    start<={start[1:0],ptr==0};last<={last[1:0],ptr==319};
    tag[0]<=group_no;tag[1]<=tag[0];tag[2]<=tag[1];
    for(i=0;i<16;i=i+1)p[i]<=prod[26*i+:26];
    for(i=0;i<4;i=i+1)begin
      pair_a[i]<=p[i]+p[i+4];pair_b[i]<=p[i+8]+p[i+12];
      if(valid[2])begin
        accum[i]<=(start[2]?32'sd0:accum[i])+pair_a[i]+pair_b[i];
        if(last[2])sums[tag[2]][32*i+:32]<=accum[i]+pair_a[i]+pair_b[i];
      end
    end
    if(take && state==BIAS)bias[ptr]<=chunk;
    if(take && state==MULT)mul[ptr]<=chunk;
 end
 reg [2:0] done_groups;
 reg signed [31:0] best;
 reg [4:0] argmax;
 wire signed [31:0] select_result=result[tx_words[4:2]][32*tx_words[1:0]+:32];
 assign m_data=m_last?{27'b0,argmax}:select_result;
 assign m_valid=state==OUT && done_groups==5;
 assign m_last=tx_words==19;
 wire [3:0] invalid;
 generate for(k=0;k<4;k=k+1)begin:check
    wire [31:0] field=chunk[32*k+:32];
    assign invalid[k]=(state==INPUTS && field[31:18]!={14{field[17]}}) ||
           (state==MULT && (field==0 || field[31])) || (state==SHIFT && (!field || field>62));
 end endgenerate
 always @(posedge clk)begin
   if(!alive)begin
     state<=IDLE;ptr<=0;group_no<=0;done_groups<=0;best<=32'sh80000000;argmax<=0;
     tx_words<=0;run_cycles<=0;stall_cycles<=0;error_code<=0;
   end else begin
     if(arm)state<=HDR;
     if(qvalid[0])begin
       result[done_groups]<=scores;done_groups<=done_groups+1'b1;
     end
     if(state>=WEIGHTS && state<FIN)run_cycles<=run_cycles+1'b1;
     if(m_valid&&!m_ready)stall_cycles<=stall_cycles+1'b1;
     if(take)begin
       if(s_four!=(state!=HDR) || s_last!=(state==SHIFT && ptr==4) || |invalid)error_code<=90;
       case(state)
         HDR:begin
           if((ptr==0&&d!=32'h50414331)||(ptr==1&&d!=5)||(ptr==2&&d!=1280)||
             (ptr==3&&d!=6400)||(ptr==4&&d!=1280)||(ptr==5&&d!=20)||
             (ptr>=6 && ptr<=11 && d!=1)||(ptr>=12&&d!=0))error_code<=91;
           if(ptr==15)begin ptr<=0;state<=INPUTS;end else ptr<=ptr+1'b1;
         end
         INPUTS,WEIGHTS:begin
           if(ptr==319)begin
             ptr<=0;
             if(state==INPUTS)state<=WEIGHTS;
             else if(group_no==4)state<=BIAS;
             else group_no<=group_no+1'b1;
           end else ptr<=ptr+1'b1;
         end
         BIAS,MULT,SHIFT:begin
           if(ptr==4)begin ptr<=0;state<=state+1'b1;end else ptr<=ptr+1'b1;
         end
         default:error_code<=92;
       endcase
     end
     if(m_valid&&m_ready)begin
       if(!m_last && select_result>best)begin best<=select_result;argmax<=tx_words[4:0];end
       if(m_last)state<=FIN;
       tx_words<=tx_words+1'b1;
     end
   end
 end
endmodule
