`timescale 1ns/1ps
// 第 32~384 包的参数和权重均为只读。第二个计划读口提前发出完整的参数包，
// 头字和量化参数进顺序队列，权重独立写入原来的 48 组双口 BRAM。
// 只在整组权重写完后允许矩阵使用，最后一拍点积取数后才回收对应空间。
module v28_prefetch(
 input wire clk,resetn,start,input wire [31:0] base,
 output wire cmd_valid,input wire cmd_ready,output reg [31:0] cmd_addr,cmd_words,
 input wire valid,four,done,input wire [127:0] data,output wire ready,
 output wire meta_valid,meta_last,output wire [8:0] meta_id,output wire [127:0] meta_data,
 input wire meta_pop,
 output wire w_fire,w_available,output wire [8:0] w_addr,w_rbase,
 output wire [3:0] w_bank,output wire [127:0] w_data,
 input wire retire,input wire [5:0] retire_lines,
 output wire finished,output reg error
);
 localparam IDLE=0,FETCH=1,PREP=2,ISSUE=3,READ=4,WAIT_DONE=5,END_ALL=6;
 reg [2:0] state;
 reg [8:0] pid;
 wire [223:0] plan;
 v18_plan pre_rom(.clk(clk),.index(pid),.row(plan));
 reg [15:0] left,weight_words;
 reg [10:0] channels,group_word;
 reg [1:0] header;
 reg matrix,phase_weights;
 wire last_meta=left==weight_words+16'd4;
 wire group_last=group_word+11'd4==channels;
 reg [3:0] slot;
 wire end_row=group_last || slot==11;
 // 指针额外保留一位，区分相同地址下的满和空。最后一行可不足 48 个输入通道。
 reg [9:0] producer,consumer,available;
 reg commit;
 wire [9:0] used=producer-consumer;
 wire [9:0] rows_retired={4'd0,retire_lines};
 assign w_available=available!=0;
 assign w_addr=producer[8:0];
 assign w_rbase=start ? 9'd0 : consumer[8:0];
 assign w_bank=slot;
 assign w_data=data;
 assign w_fire=valid && ready && phase_weights;
 always @(posedge clk)begin
   if(!resetn || start)begin
     producer<=0;consumer<=0;commit<=0;available<=0;slot<=0;
   end else begin
     if(w_fire)slot<=end_row ? 0 : slot+1'b1;
     if(w_fire && end_row)producer<=producer+1'b1;
     if(retire)consumer<=consumer+rows_retired;
     // 矩阵写口有一级寄存器，延后一拍再发布新组。
     commit<=w_fire && group_last;
     if(commit!=retire)available<=commit ? available+1'b1 : available-1'b1;
   end
 end

 // 同步预读的目录队列保留包号和尾标记，输出堵塞时所有 138 位保持不变。
 (* ram_style="block" *) reg [137:0] mem[0:511];
 reg [137:0] q;
 reg [9:0] put,get;
 reg full;
 wire [9:0] queued=put-get;
 wire next_entry=(!full || meta_pop) && put!=get;
 wire meta_push=valid && ready && !phase_weights;
 assign {meta_last,meta_id,meta_data}=q;
 assign meta_valid=full;
 always @(posedge clk)begin
   if(meta_push)mem[put[8:0]]<={last_meta,pid,data};
   if(next_entry)q<=mem[get[8:0]];
   if(!resetn || start)begin put<=0;get<=0;full<=0;end
   else begin
     if(meta_push)put<=put+1'b1;
     if(next_entry)get<=get+1'b1;
     if(!full || meta_pop)full<=next_entry;
   end
 end

 assign cmd_valid=state==ISSUE;
 assign ready=state==READ && (phase_weights ? !used[9] : !queued[9]);
 assign finished=state==END_ALL && !full && put==get && producer==consumer && !commit && !w_available;
 always @(posedge clk)begin
   if(!resetn || start)begin
     state<=resetn && start ? FETCH : IDLE;
     pid<=32;error<=0;phase_weights<=0;left<=0;
     header<=0;matrix<=0;group_word<=0;channels<=0;weight_words<=0;
   end else begin
     if(retire && (!w_available || !retire_lines || rows_retired>used))error<=1;
     if(meta_pop && !full)error<=1;
     case(state)
       FETCH:state<=PREP;
       PREP:begin
         cmd_addr<=base+{8'd0,plan[23:0]};
         cmd_words<=16+{16'd0,plan[39:24]};
         left<=16'd16+plan[39:24];
         matrix<=plan[185:184]==1;
         phase_weights<=0;weight_words<=0;group_word<=0;header<=0;
         state<=ISSUE;
       end
       ISSUE:if(cmd_ready)state<=READ;
       READ:if(valid && ready)begin
         if(!four || left<4)error<=1;
         left<=left-16'd4;
         if(!phase_weights)begin
           if(header==0)begin
             // 长度来自只读计划，包头只能决定载荷的切分点，不能改变总线地址。
             if(matrix ? (data[127:96]==0 || data[127:96]>8192 ||
                 data[97:96]!=0 || data[111:96]>=left-16) : data[127:96]!=0)error<=1;
             weight_words<=matrix ? data[111:96] : 0;
             header<=1;
           end else if(header==1)begin
             if(matrix && (data[31:0]==0 || data[31:0]>960 || data[1:0]!=0))error<=1;
             channels<=data[10:0];header<=2;
           end
           if(last_meta && matrix)phase_weights<=1;
         end else begin
           group_word<=group_last ? 0 : group_word+11'd4;
           if(left==4 && !group_last)error<=1;
         end
         if(left==4)state<=WAIT_DONE;
       end
       WAIT_DONE:if(done)begin
         if(pid==384)state<=END_ALL;
         else begin pid<=pid+1'b1;state<=FETCH;end
       end
       default:state<=state;
     endcase
   end
 end
 // synthesis translate_off
 always @(posedge clk)if(resetn && !start)begin
   if(used>512 || queued>512 || available>512)$fatal(1,"V28 prefetch overflow");
   if(done && state!=WAIT_DONE)$fatal(1,"V28 prefetch short read pid=%0d left=%0d",pid,left);
 end
 // synthesis translate_on
endmodule
