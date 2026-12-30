`timescale 1ns/1ps
// V28 写回。CHW 模式逐次聚集 16 个 HWC4 像素，只用寄存器转置，
// 同拍写四个通道的各 128 位；不再等待 1024 像素的整页交换。
// RAW 模式为首层、残差、池化和分类器保留原地址及长度，外部只允许单字。
module v18_scatter(
 input wire clk,resetn,start,input wire [1:0] mode,input wire [31:0] dst,words,
 input wire [15:0] groups,pixels,input wire [31:0] pitch,
 output reg done,error,
 input wire [31:0] s_data,s_hi,input wire s_pair,s_four,s_eight,
 input wire [63:0] s_upper,input wire [127:0] s_ext,
 input wire [3:0] s_keep,input wire s_valid,s_last,output wire s_ready,
 output wire cmd_valid,output reg [31:0] cmd_addr,cmd_words,input wire cmd_ready,wr_done,wr_error,
 output wire data_four,data_pair,output wire [63:0] data_upper,
 output wire [31:0] data_hi,data,output wire valid,input wire ready,
 output reg tile_valid,output reg [18:0] tile_addr,tile_stride,output wire [511:0] tile_data
);
 localparam IDLE=0,CMD=1,RAW=2,CHW=3,DRAIN=4,FLUSH=5,FIN=6;
 localparam [18:0] ORIGIN=19'h21020;
 reg [2:0] state;
 reg [15:0] left,pixel_left,plane_size;
 reg [3:0] group_left;
 reg [18:0] group_addr,base;
 reg [511:0] gathered;
 reg width_known,eight;
 wire [3:0] step=s_eight?8:s_four?4:s_pair?2:1;
 wire [127:0] low={s_upper,s_hi,s_data};
 wire end_group=pixel_left==step;
 wire end_frame=left==step;
 wire whole=pixel_left[3:0]==step;
 wire chw=state==CHW;
 assign cmd_valid=state==CMD;
 assign valid=state==RAW && s_valid;
 assign s_ready=chw || (state==RAW && ready);
 assign data_four=s_four;
 assign data_pair=s_pair;
 assign {data_upper,data_hi,data}=low;
 wire take=s_valid&&s_ready;
 genvar c,p;
 generate for(c=0;c<4;c=c+1)begin: channel
    for(p=0;p<16;p=p+1)begin: position
       assign tile_data[128*c+8*p+:8]=gathered[32*p+8*c+:8];
    end
 end endgenerate
 wire legal_pitch=pitch==64 || pitch==256 || pitch==1024 || pitch==4096 || pitch==16384;
 wire invalid=words==0 || |words[31:16] || dst[1:0]!=0 || mode>1 ||
    (mode==1 && (!dst[31] || dst[20:2]<ORIGIN || dst[3:0]!=0 || !legal_pitch ||
     groups==0 || groups>8 || pixels==0 || pixels[3:0]!=0 || pitch<pixels || words[3:0]!=0));
 wire bad=s_keep!=15 || s_last!=end_frame || left<step ||
   (s_four!=s_pair) || (s_eight&&!s_four) || (width_known&&eight!=s_eight) ||
   (chw?(!s_four || pixel_left<step || (end_group && ((group_left==1)!=end_frame)) ||
            (end_frame && !end_group)):
          (s_eight || (s_four && (!cmd_addr[31] || cmd_addr[3:0]!=0 || cmd_words[1:0]!=0))));
 always @(posedge clk)begin
   if(!resetn)begin
     state<=IDLE;done<=0;error<=0;tile_valid<=0;
     cmd_addr<=0;cmd_words<=0;left<=0;tile_addr<=0;tile_stride<=0;
   end else begin
     done<=0;tile_valid<=0;
     if(start)begin
       error<=invalid || state!=IDLE;
       state<=mode==1?CHW:CMD;
       cmd_addr<=dst;cmd_words<=words;left<=words[15:0];
       group_left<=groups[3:0];pixel_left<=pixels;plane_size<=pixels;
       tile_stride<=pitch[20:2];width_known<=0;
       base<=dst[20:2]-ORIGIN;group_addr<=dst[20:2]-ORIGIN;
     end else begin
       if(take)begin
         if(bad)error<=1;
         left<=left-step;
         width_known<=1;eight<=s_eight;
       end
       case(state)
         CMD:if(cmd_ready)state<=RAW;
         RAW:if(take&&end_frame)state<=DRAIN;
         DRAIN:if(wr_done)begin
           state<=IDLE;done<=1;if(wr_error)error<=1;
         end
         CHW:if(take)begin
           gathered<=s_eight ? {s_ext,low,gathered[511:256]} : {low,gathered[511:128]};
           if(whole)begin tile_valid<=1;tile_addr<=base;base<=base+4;end
           if(end_group)begin
             pixel_left<=plane_size;group_left<=group_left-1'b1;
             base<=group_addr+(tile_stride<<2);group_addr<=group_addr+(tile_stride<<2);
           end else pixel_left<=pixel_left-step;
           if(end_frame)state<=FLUSH;
         end
         // 最后一组进入 SRAM 写寄存器，然后再提交，下一包才能读这片地址。
         FLUSH:state<=FIN;
         FIN:begin done<=1;state<=IDLE;end
         default:;
       endcase
     end
   end
 end
 // synthesis translate_off
 always @(posedge clk)if(resetn)begin
    if(take && bad)$fatal(1,"V28 illegal scatter beat");
    if(tile_valid && (tile_addr[1:0]!=0 || (tile_addr&(tile_stride|(tile_stride<<1)))!=0 ||
        tile_addr+3*tile_stride+4>19'h32fe0))$fatal(1,"V28 CHW address");
 end
 // synthesis translate_on
endmodule
