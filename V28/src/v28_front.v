`timescale 1ns/1ps
// 257 列输入，3 个按行交错的存储体。第 0 列另外保存为每行的首像素，
// 列 1..256 分成 32 个 8 像素块。每次并行读三行，四个窗口共享左侧一列。
// 拆分的首尾 AXI 拍仍按实际字数推进，跨行、暂停时不复制也不跳过像素。
module v28_front(
 input wire raw300,input wire [1:0] band,
 input wire gray_we,input wire [1:0] gray_bank,input wire [6:0] gray_row,
 input wire [4:0] gray_col,input wire [63:0] gray_value,
 output wire stem_issue,output wire [647:0] stem_pixels,output wire [863:0] stem_weights,
 input wire stem_valid,input wire [1023:0] stem_sums,
 input wire clk,resetn,clear,arm,
 input wire s_valid,s_last,s_pair,s_four,input wire [127:0] chunk,
 output wire s_ready,take_two,output wire m_valid,m_last,input wire m_ready,
 output wire [127:0] m_block,output wire [31:0] status,
 output reg [31:0] run_cycles,stall_cycles,tx_words,error_code
);
 localparam IDLE=0,HDR=1,ACT=2,KERNEL=3,PARAM=4,SCAN=5,FIN=6;
 reg [2:0] state;
 reg [5:0] ptr;
 reg [15:0] remaining;
 reg [5:0] oh,saved_oh;
 reg [31:0] saved_tag,tag;
 reg resident,reuse;
 wire [31:0] d=chunk[31:0];
 wire alive=resetn&&!clear;
 wire [2:0] n=s_four?4:s_pair?2:1;
 wire take=s_valid && s_ready;
 wire feed=take && state==ACT;
 assign take_two=state==ACT && s_pair;
 assign s_ready=state==HDR||state==ACT||state==KERNEL||state==PARAM;
 assign status={21'b0,|error_code,state==FIN,state!=IDLE && state!=FIN,5'b0,state};
 reg [863:0] weights;
 reg [383:0] params;
 reg [8:0] x;
 reg [1:0] wr_rot;
 reg [5:0] wr_row;
 wire [9:0] endcol=x+n-1;
 wire [9:0] bound=x==0 ? 10'd8 : (x+10'd7)&10'h3f8;
 wire hit=feed && endcol>=bound;
 wire advance=feed && endcol>=256;
 wire [1:0] next_rot=wr_rot==2?0:wr_rot+1'b1;
 wire [5:0] next_row=wr_row+(wr_rot==2);
 wire [95:0] packed_in={chunk[119:96],chunk[87:64],chunk[55:32],chunk[23:0]};
 wire [1:0] lead_pos=(9'd257-x);
 wire has_start=feed && (x==0 || endcol>256);
 wire [23:0] lead_data=x==0 ? packed_in[23:0] : packed_in[lead_pos*24+:24];
 reg [263:0] history,gather;
 wire [263:0] join_in=s_four ? {packed_in,history[263:96]} :
           s_pair ? {packed_in[47:0],history[263:48]} : {packed_in[23:0],history[263:24]};
 reg [1:0] trim,wr_lane;
 reg [10:0] wr_addr;
 reg commit;
 reg [191:0] wr_data;
 reg [10:0] waddr;
 reg [1:0] wsel;
 reg write;
 always @(posedge clk)begin
    if(!alive || state!=ACT)begin x<=0;wr_rot<=0;wr_row<=0;end
    else if(feed)begin
      x<=advance ? endcol-256 : endcol+1;
      if(advance)begin wr_rot<=next_rot;wr_row<=next_row;end
      history<=join_in;
    end
    commit<=alive&&hit;
    if(hit)begin
      gather<=join_in;trim<=2'd3-(endcol-bound);
      wr_addr<={wr_row,bound[7:3]-5'd1};wr_lane<=wr_rot;
    end
    write<=commit&&alive;wsel<=wr_lane;waddr<=wr_addr;
    case(trim)
      0:wr_data<=gather[0+:192];
      1:wr_data<=gather[24+:192];
      2:wr_data<=gather[48+:192];
      3:wr_data<=gather[72+:192];
    endcase
 end
 wire [1:0] first_bank=x==0 ? wr_rot : next_rot;
 wire [5:0] first_row=x==0 ? wr_row : next_row;
 wire [191:0] strip[0:2];
 wire [23:0] initial_x[0:2];
 reg [5:0] iy;
 reg [4:0] ix;
 reg [1:0] rot;
 wire [1:0] next_read=rot==0 ? 2 : rot-1'b1;
 reg finished;
 reg [6:0] used;
 wire issue=state==SCAN && !finished && used<32;
 genvar b,p,j;
 // 每个存储体的 192 位按 3×64 位切分。普通输入存 8 个 RGB 像素，
 // 原图输入在低两段分别存偶数和奇数行的 8 个灰度值。同一物理空间分时使用。
 genvar s;
 generate for(b=0;b<3;b=b+1)begin:lines
   (* ram_style="distributed" *) reg [23:0] first_pixel[0:42];
   reg [6:0] rrow;
   wire [191:0] q;
   reg [191:0] selected;
   reg [23:0] first,first_d;
   reg odd,top_pad;
   wire [10:0] read_addr=raw300 ? {rrow[6:1],ix} : {rrow[5:0],ix};
   wire [10:0] write_addr=raw300 ? {gray_row[6:1],gray_col} : waddr;
   for(s=0;s<3;s=s+1)begin:segments
     (* ram_style="block" *) reg [63:0] pixels[0:1375];
     reg [63:0] data_out;
     wire we=raw300 ? (gray_we && gray_bank==b && gray_row[0]==s) : (write && wsel==b);
     always @(posedge clk)begin
       if(we)pixels[write_addr]<=raw300 ? gray_value : wr_data[64*s+:64];
       if(issue)data_out<=pixels[read_addr];
     end
     assign q[s*64+:64]=data_out;
   end
   wire [63:0] gray8=odd?q[127:64]:q[63:0];
   wire [191:0] expanded;
   for(s=0;s<8;s=s+1)begin:lut
      v28_lut normalize(gray8[8*s+:8],expanded[24*s+:24]);
   end
   always @(posedge clk)begin
     if(has_start && first_bank==b)first_pixel[first_row]<=lead_data;
     if(issue)begin
       odd<=rrow[0];top_pad<=(b==0 && rrow==0);
       if(!raw300)first<=first_pixel[rrow[5:0]];
     end
     selected<=raw300 ? (top_pad ? 192'd0 : expanded) : q;
     first_d<=raw300 ? 24'd0 : first;
     if(!alive||state!=SCAN)rrow<=!raw300 || band==0 ? 0 : band==1 ? 42 : 84;
     else if(issue&&ix==31&&next_read!=b)rrow<=rrow+1'b1;
   end
   assign strip[b]=selected;
   assign initial_x[b]=first_d;
 end endgenerate
 reg [1:0] read_rot,rot_delay;
 reg read_valid,first_col,rv,rv_first,issue_delay,col_delay;
 reg [215:0] chosen[0:2],raster[0:2];
 integer l;
 always @(posedge clk)begin
   if(!alive||state!=SCAN)begin
      ix<=0;iy<=0;rot<=0;finished<=0;read_valid<=0;issue_delay<=0;rv<=0;
   end else begin
      issue_delay<=issue;read_valid<=issue_delay;
      first_col<=col_delay;read_rot<=rot_delay;
      if(issue)begin
         ix<=ix+1'b1;col_delay<=ix==0;rot_delay<=rot;
         if(ix==31)begin
           rot<=next_read;iy<=iy+1'b1;
           if(iy+1'b1==oh)finished<=1;
         end
      end
      rv<=read_valid;rv_first<=first_col;
      if(read_valid)begin
        case(read_rot)
          0:begin chosen[0]<={strip[0],initial_x[0]};chosen[1]<={strip[1],initial_x[1]};chosen[2]<={strip[2],initial_x[2]};end
          1:begin chosen[0]<={strip[1],initial_x[1]};chosen[1]<={strip[2],initial_x[2]};chosen[2]<={strip[0],initial_x[0]};end
          2:begin chosen[0]<={strip[2],initial_x[2]};chosen[1]<={strip[0],initial_x[0]};chosen[2]<={strip[1],initial_x[1]};end
        endcase
      end
      if(rv)for(l=0;l<3;l=l+1)
        raster[l]<={chosen[l][215:24],rv_first?chosen[l][23:0]:raster[l][215:192]};
   end
 end
 // 复用矩阵中的双乘与加法树，首层的 4×4 个结果按像素优先顺序取回。
 assign stem_issue=rv && state==SCAN;
 assign stem_pixels={raster[2],raster[1],raster[0]};
 assign stem_weights=weights;
 wire [15:0] scaled;
 wire [127:0] data;
 generate for(p=0;p<4;p=p+1)begin: window
   for(j=0;j<4;j=j+1)begin: channel
     localparam Z=4*p+j/2+16*(j%2);
     v28_scale scale(clk,stem_valid,1'b1,stem_sums[32*Z+:32],params[32*j+:32],
              params[128+32*j+:32],params[256+32*j+:6],scaled[4*p+j],data[8*(4*p+j)+:8]);
   end
 end endgenerate
 (* ram_style="distributed" *) reg [127:0] fifo[0:63];
 reg [5:0] wp,rp;
 wire push=state==SCAN && scaled[0];
 wire pop=m_valid&&m_ready;
 assign m_valid=state==SCAN && used!=0;
 assign m_last=tx_words+4=={oh,7'd0};
 assign m_block=fifo[rp];

 always @(posedge clk)begin
    if(!resetn)resident<=0;
    if(!alive)begin
      ptr<=0;state<=IDLE;used<=0;wp<=0;rp<=0;error_code<=0;tx_words<=0;
      run_cycles<=0;stall_cycles<=0;
    end else begin
      if(push)begin fifo[wp]<=data;wp<=wp+1'b1;end
      if(pop)begin rp<=rp+1'b1;tx_words<=tx_words+4;end
      if(push!=pop)used<=push?used+1'b1:used-1'b1;
      if(state==SCAN)run_cycles<=run_cycles+1;
      if(m_valid&&!m_ready)stall_cycles<=stall_cycles+1;
      if(take && (s_last!=(state==PARAM && ptr==11) || (s_four && (!s_pair||state!=ACT))))error_code<=61;
      else case(state)
        IDLE:if(arm)state<=HDR;
        HDR:if(take)begin
          ptr<=ptr+1'b1;
          case(ptr)
            0:if(d!=32'h50414331)error_code<=62;
            1:if(d!=11)error_code<=63;
            2:begin
              if(d!=32639 && d!=1285)error_code<=64;
              remaining<=d[15:0];oh<=d==32639?63:2;
            end
            3:if(d!=27)error_code<=65;
            4,10:if(d!=3)error_code<=66;
            5:if(d!=4)error_code<=67;
            6:if(d!=2*oh+1)error_code<=68;
            7:if(d!=257)error_code<=69;
            8:if(d!=oh)error_code<=70;
            9:if(d!=128)error_code<=71;
            11:if(d!=2)error_code<=72;
            12:if(d!=1)error_code<=73;
            13:if(d!=0)error_code<=74;
            14:begin reuse<=d[0];if(d>1)error_code<=75;end
            15:begin
              ptr<=0;
              if(!d || (reuse && (!resident || saved_tag!=d || saved_oh!=oh)))error_code<=76;
              else begin
                if(!reuse)begin
                  resident<=raw300;saved_oh<=oh;saved_tag<=d;
                end
                tag<=d;state<=(raw300 || reuse)?KERNEL:ACT;
              end
            end
          endcase
        end
        ACT:if(feed)begin
          remaining<=remaining-n;
          if(remaining<n)error_code<=77;
          if(remaining==n)begin
            if(endcol!=256)error_code<=78;
            resident<=1;saved_oh<=oh;saved_tag<=tag;state<=KERNEL;
          end
        end
        KERNEL:if(take)begin
          weights[32*ptr+:32]<=d;
          if(ptr==26)begin ptr<=0;state<=PARAM;end else ptr<=ptr+1'b1;
        end
        PARAM:if(take)begin
          params[32*ptr+:32]<=d;
          if((ptr<4 && d[31:24]!={8{d[23]}}) || (ptr>=4&&ptr<8&&(!d||d[31])) ||
             (ptr>=8&&(d<33||d>53)))error_code<=79;
          if(ptr==11)begin ptr<=0;state<=SCAN;end else ptr<=ptr+1'b1;
        end
        SCAN:if(pop && m_last)state<=FIN;
        FIN:;
        default:error_code<=80;
      endcase
    end
 end
 // synthesis translate_off
 always @(posedge clk)if(alive)begin
   if(gray_we && (issue || !raw300 || gray_row>85 || gray_bank>2))$fatal(1,"V28 gray write");
   if(write && (waddr>=1376 || issue))$fatal(1,"V28 stem bank conflict");
   if(used>63 || (push && scaled!==16'hffff))$fatal(1,"V28 stem output");
   if(pop&&m_last&&(!finished||used!=1))$fatal(1,"V28 stem output count");
 end
 // synthesis translate_on
endmodule
