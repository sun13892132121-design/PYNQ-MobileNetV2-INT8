`timescale 1ns/1ps
// 300×300 灰度 BMP 的原始像素按文件顺序送入。第一行位于图像底部。
// 水平和垂直分别做 Q22 舍入，不融合两次舍入。每拍处理四个位置。
// 缩放系数关于图像中心对称，因此在写首层缓存时倒转行序。
module v28_blend4(
 input wire clk, input wire [95:0] p, input wire [263:0] k,
 output wire [31:0] gray
);
 genvar g;
 generate for(g=0;g<4;g=g+1)begin:channels
    (* use_dsp="yes" *) reg [29:0] a,b,c;
    reg [30:0] ab,cr;
    reg [7:0] y;
    always @(posedge clk)begin
       a<=p[24*g+:8]    * k[66*g+:22];
       b<=p[24*g+8+:8]  * k[66*g+22+:22];
       c<=p[24*g+16+:8] * k[66*g+44+:22];
       ab<={1'b0,a}+{1'b0,b};
       cr<={1'b0,c}+31'd2097152;
       y<=(ab+cr)>>22;
    end
    assign gray[g*8+:8]=y;
 end endgenerate
endmodule

module v28_resize(
 input wire clk,resetn,begin_frame,
 input wire [127:0] data,input wire valid,
 output wire ready,output reg complete,
 output wire gray_we,output reg [1:0] gray_bank,output reg [6:0] gray_row,
 output wire [4:0] gray_col,output wire [63:0] gray_value
);
 reg busy;
 // 原图最多保留 32 个 16 字节块。跨块窗口从相邻地址同时读取。
 (* ram_style="distributed" *) reg [127:0] stream[0:31];
 reg [12:0] received;
 reg [16:0] row_base;
 reg [8:0] hy,vy;
 reg [5:0] hx,vx;
 reg [14:0] hcount;
 reg [13:0] vcount;
 wire [74:0] spec[0:3];
 wire [74:0] vert;
 v28_coeff ytable(vy[7:0],vert);
 wire [8:0] first=vert[74:66];
 wire [12:0] buffered=received-row_base[16:4];
 assign ready=busy && received<5625 && buffered<32;
 // 使能只依赖行进度。每行最坏跨 20 块，最后一行仅要求接满 90000 字节。
 wire hnext=busy && hy<300 && (buffered>=20 || received==5625) && hy<(first+9'd4);
 wire vnext=busy && vy<256 && hcount[14:6]>=(first+9'd3);
 reg [6:0] hp;
 reg [3:0] vp;
 always @(posedge clk)begin
    if(!resetn||begin_frame)begin
       busy<=resetn&&begin_frame;complete<=0;received<=0;row_base<=0;
       hx<=0;hy<=0;vx<=0;vy<=0;hp<=0;vp<=0;hcount<=0;vcount<=0;
    end else begin
       if(valid&&ready)begin stream[received[4:0]]<=data;received<=received+1'b1;end
       hp<={hp[5:0],hnext};
       vp<={vp[2:0],vnext};
       if(hnext)begin
          hx<=hx+1'b1;
          if(hx==63)begin hy<=hy+1'b1;row_base<=row_base+17'd300;end
       end
       if(vnext)begin vx<=vx+1'b1;if(vx==63)vy<=vy+1'b1;end
       if(hp[6])hcount<=hcount+1'b1;
       if(vp[3])begin
          vcount<=vcount+1'b1;
          if(vcount==16383)begin busy<=0;complete<=1;end
       end
    end
 end
 // 在各级分别完成块寻址、双字拼接、局部七字节选择和三点采样。
 reg [16:0] addr;
 reg [255:0] adjacent;
 reg [3:0] sub;
 reg [55:0] window;
 always @(posedge clk)begin
    addr<=row_base+spec[0][74:66];
    sub<=addr[3:0];
    adjacent<={stream[addr[8:4]+5'd1],stream[addr[8:4]]};
    window<=adjacent[8*sub+:56];
 end
 wire [95:0] hpx,vpx;
 wire [263:0] hcoeff;
 wire [31:0] horiz,vertical;
 reg [65:0] vcoeff;
 (* ram_style="distributed" *) reg [31:0] ring[0:255];
 // 同时写入下一条水平行，垂直方向仅读取已经完成的三行。
 always @(posedge clk)if(hp[6])ring[hcount[7:0]]<=horiz;
 wire [31:0] t0=ring[{first[1:0],vx}];
 wire [31:0] t1=ring[{first[1:0]+2'd1,vx}];
 wire [31:0] t2=ring[{first[1:0]+2'd2,vx}];
 always @(posedge clk)vcoeff<=vert[65:0];
 genvar g;
 generate for(g=0;g<4;g=g+1)begin:taps
    localparam [1:0] G=g;
    v28_coeff xtable({hx,G},spec[g]);
    reg [2:0] offs0,offs1,offs2;
    reg [65:0] k0,k1,k2,k3;
    reg [23:0] triple,line;
    always @(posedge clk)begin
       offs0<=spec[g][74:66]-spec[0][74:66];offs1<=offs0;offs2<=offs1;
       k0<=spec[g][65:0];k1<=k0;k2<=k1;k3<=k2;
       triple<=window[offs2*8+:24];
       line<={t2[8*g+:8],t1[8*g+:8],t0[8*g+:8]};
    end
    assign hpx[24*g+:24]=triple;
    assign hcoeff[66*g+:66]=k3;
    assign vpx[24*g+:24]=line;
 end endgenerate
 v28_blend4 horizontal_filter(clk,hpx,hcoeff,horiz);
 v28_blend4 vertical_filter(clk,vpx,{4{vcoeff}},vertical);

 // 同一条片上写路径直接形成首层三行缓存。绝对行 256 对应第 1 个存储体的第 85 行。
 // 每行 32 个八像素字，逐行倒序存放，绝对行零留给上边界。
 reg [31:0] half;
 always @(posedge clk)if(vp[3]&&!vcount[0])half<=vertical;
 assign gray_we=vp[3]&&vcount[0];
 assign gray_col=vcount[5:1];
 assign gray_value={vertical,half};
 always @(posedge clk)begin
   if(!resetn || begin_frame)begin gray_bank<=1;gray_row<=85;end
   else if(gray_we && gray_col==31)begin
     gray_bank<=gray_bank==0 ? 2 : gray_bank-1'b1;
     if(gray_bank==0)gray_row<=gray_row-1'b1;
   end
 end
 // synthesis translate_off
 always @(posedge clk)if(resetn)begin
    if(hnext && (buffered>32 || row_base+spec[3][74:66]+2>=90000))$fatal(1,"V28 raw pointer");
    if(vnext && (hcount[14:6]>first+4 || first>297))$fatal(1,"V28 vertical range");
    if(gray_we && (3*gray_row+gray_bank!=256-(vcount>>6) || gray_row>85))$fatal(1,"V28 row mapping");
    if(gray_we&&(&vcount) && (received!=5625 || hcount!=19200 || vy!=256))$fatal(1,"V28 resize count");
 end
 // synthesis translate_on
endmodule
