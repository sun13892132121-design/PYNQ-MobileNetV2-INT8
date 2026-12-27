"""从已经过逐字仿真的 B16 生成高频 R16 与双像素 P16 变体。

R16 仅在等待状态利用空闲拍捕获数据，调度顺序、组装结果、计算周期保持不变。
P16 叠加跨层 stride=2 的双像素通路，另发 ID，便于通过同一频率的对照实验拆分收益。
本脚本不读取模型参数或图像，也不会改写输入目录。
"""
from pathlib import Path
from hashlib import sha256
import argparse
import json
import shutil

ROOT=Path(__file__).resolve().parent
B16=ROOT.parent/'banks/b16'
CODES={'r16':'0B13','p16':'0C13','m16':'0D13'}


def check(ok,reason):
    if not ok:
        raise ValueError(reason)


def sha(path):
    return sha256(path.read_bytes()).hexdigest()


def one(source,old,new):
    # 仅当原始位置唯一存在时才允许生成。代码变动后应重新审核替换点和流水延迟。
    check(source.count(old)==1,'unexpected source: '+old[:80])
    return source.replace(old,new)


def retime(source):
    """增加两处数据寄存器，不改 VALID 的位置，不添加原始接口之外的等待拍。"""
    source=one(source,'wire vector_mode=(opcode==1||opcode==2);','''wire vector_mode=(opcode==1||opcode==2);
 // R16。原 H125 布线最差路径由输入 BRAM 输出经 8 选 1 到重量化 DSP。
 // VWAIT 发第二个地址，后续 VREQ、VWAITQ 等待第一组量化结果时 BRAM 保持不变。
 // 在 VWAITQ 提前锁存第二个输入字。非阻塞赋值保证 VREQB 看到上一沿捕获的字。
 // 普通卷积和 VPIPE 残差并行通路不使用本字，不改变其时序。
 always @(posedge clk) if(state==VWAITQ) vec_word_b<=act_read;''')
    source=one(source,'wire[31:0]vword=(state==VREQ)?vec_word_a:act_read;',
                 'wire[31:0]vword=(state==VREQ)?vec_word_a:vec_word_b;')
    source=one(source,'always @(posedge clk) if(state==HDR&&hi>9)chw_check<=head[4][10:0]*plane_check;',
                 '''// 原 H100 的关键路径之一通往 chw_check 的乘法 DSP。
 // 第 4 号字段是 cin，收到第 8 号字段前数据已稳定。用独立寄存器隔离头字多路选择。
 // 即使输入被暂停，hi==8 时也只是重复锁存已经稳定的 cin。第 15 字的合法性检查仍用原结果。
 reg [10:0] cin_chk;
 always @(posedge clk)if(state==HDR&&hi==8)cin_chk<=head[4][10:0];
 always @(posedge clk)if(state==HDR&&hi>9)chw_check<=cin_chk*plane_check;''')
    return source


def twin(source):
    """将 stride=2 窗口每拍移过两列，保持原 PW 重量化、激活和 DW 累加表达式。"""
    source=one(source,'wire stream_dw=fused && state==DOT;', '''wire stream_dw=fused && state==DOT;
 // P16。只对 opcode=12 且 DW stride=2 的分块启用。头字保证 iw 为 4 的倍数。
 // 每个 32 位像素含 4 个 INT8 通道。横向相邻两个像素合成一项，独立输出 64 位。
 // 残差、首层、单独 PW、stride=1 DW 都走原路径。控制在进入 DOT 前已经稳定。
 wire twin_raster=fused && head[13][0];
 wire [31:0] twin_packed;
 wire [3:0] twin_valid;
 (* ram_style="distributed" *) reg [31:0] twin_fifo [0:63];
 reg [31:0] twin_data;''')
    source=one(source,'wire d_pad=(dx==0)||(!head[13][0]&&dx==d_width-1)||',
                      'wire d_pad=(!twin_raster&&dx==0)||(!head[13][0]&&dx==d_width-1)||')
    source=one(source,'d_width<=iw+(head[13][0]?1:2);','''// 双像素模式下 dx 遍历 [0, iw/2)。最左列虚拟零由窗口逻辑补入，
   // 因而没有消耗 FIFO 的独立左填充拍。上下零行仍由 d_pad 注入。
   d_width<=twin_raster?(iw>>1):iw+(head[13][0]?1:2);''')
    source=one(source,'d_data<=d_pad?32\'b0:outq[qr];','''d_data<=d_pad?32'b0:outq[qr];
    twin_data<=d_pad?32'b0:twin_fifo[qr];''')
    source=one(source,'d_window<=dx>=2&&dy>=2&&(!head[13][0]||(!dx[0]&&!dy[0]));',
                      '''d_window<=twin_raster?(dy>=2&&!dy[0]):
              (dx>=2&&dy>=2&&(!head[13][0]||(!dx[0]&&!dy[0])));''')
    source=one(source,'wire [31:0] win_word=d_sample?d_data:scan_data;',
                      '''wire [31:0] win_word=d_sample?d_data:scan_data;
 // 两行各 256×64 位，物理上由 LUT RAM 保存。读地址为上拍 d_step 锁存的 col。
 // 若当前输入行编号是 y，移位前 pair0 保存 y-1 行，pair1 保存 y-2 行。
 // 同址先读后写由时钟沿的非阻塞赋值完成。首两行只装填，不使用残留的历史行。
 (* ram_style="distributed" *) reg [63:0] pair0 [0:255],pair1 [0:255];
 wire [63:0] pair_mid=pair0[win_col[7:0]];
 wire [63:0] pair_top=pair1[win_col[7:0]];''')
    source=one(source,'end else if(sampled||d_sample)begin','''end else if(d_sample&&twin_raster)begin
   // 第 k 对输入 x=2k,2k+1。3×3 窗口三列依次为 2k-1、2k、2k+1。
   // k=0 直接补左边界零，阻断上一行的最后一列。只有 d_sample 为真才推进两行和窗口。
   pair0[win_col[7:0]]<={twin_data,d_data};
   pair1[win_col[7:0]]<=pair_mid;
   tap9[0]<=(win_col==0)?32'd0:tap9[2]; {tap9[2],tap9[1]}<=pair_top;
   tap9[3]<=(win_col==0)?32'd0:tap9[5]; {tap9[5],tap9[4]}<=pair_mid;
   tap9[6]<=(win_col==0)?32'd0:tap9[8]; tap9[7]<=d_data; tap9[8]<=twin_data;
  end else if(sampled||d_sample)begin''')
    source=one(source,'if(push)begin outq[qp]<=','''// 两个 FIFO 共用读写指针、使能和余量。部分和未完成或下游反压时一起暂停。
   if(push && twin_raster)twin_fifo[qp]<=twin_packed;
   if(push)begin outq[qp]<=''')
    source=one(source,'if(paired && nw<8)cooldown<=8-nw;else if(!paired && nw<4)cooldown<=4-nw;',
                 '''// 原 DOT 每次提交 8 或 4 个空间点，每拍输出一个。
     // 当前模式每拍同时重量化两个点，4 拍或 2 拍即可排空。nw 为完成这批点所需的通道组数。
     if(twin_raster)begin
      if(paired&&nw<4)cooldown<=4-nw;else if(!paired&&nw<2)cooldown<=2-nw;
     end else begin
      if(paired&&nw<8)cooldown<=8-nw;else if(!paired&&nw<4)cooldown<=4-nw;
     end''')
    source=one(source,"emit9<=paired?8'hff:8'h0f;",
                 "emit9<=twin_raster?(paired?8'h0f:8'h03):(paired?8'hff:8'h0f);")
    source=one(source,'for(z9=0;z9<28;z9=z9+1)dotacc[z9]<=dotacc[z9+4];',
                 '''// 低 4 项是第一个像素的 4 个输出通道，高 4 项是相邻像素。
    if(twin_raster)begin
     for(z9=0;z9<24;z9=z9+1)dotacc[z9]<=dotacc[z9+8];
    end else begin
     for(z9=0;z9<28;z9=z9+1)dotacc[z9]<=dotacc[z9+4];
    end''')
    source=one(source,'requantize u_rq(.clk(clk),.resetn(resetn&&!soft_reset),.in_valid(rq_go),.acc(value),',
                 '''// 第二像素使用同一输出组的偏置、乘数、右移量及激活标志。
  // 保留逐像素的有符号 INT32 加法与原 8 级 requantize，禁止把量化跨过 DW 再做。
  wire signed [31:0] twin_acc=$signed(dotacc[4+lane])+bias_q;
  wire signed [31:0] twin_result;
  requantize u_hi(.clk(clk),.resetn(resetn&&!soft_reset),.in_valid(rq_go&&twin_raster),
   .acc(twin_acc),.multiplier(mult_mem[coeff]),.shift(shift_mem[coeff]),.clip8(1'b1),
   .out_valid(twin_valid[lane]),.result(twin_result));
  assign twin_packed[lane*8+:8]=(relu6&&twin_result[31])?8'd0:twin_result[7:0];
  requantize u_rq(.clk(clk),.resetn(resetn&&!soft_reset),.in_valid(rq_go),.acc(value),''')
    # 指令流和帧完成由原逻辑检查。额外仿真断言在第一处错误立即停下。
    source=one(source,'wire last_pixel=(x==ow-1', '''// synthesis translate_off
 always @(posedge clk) if(resetn && !soft_reset && stream_dw && twin_raster) begin
  if(used>63 || d_used>63)$fatal(1,"P16 FIFO overflow");
  if(rq_valid[0]!==twin_valid[0])$fatal(1,"P16 quantizer skew");
  if(d_step && dx>=d_width)$fatal(1,"P16 horizontal range");
 end
 // synthesis translate_on
 wire last_pixel=(x==ow-1''')
    return source


def mac_operand(source):
    """把 U1344 的最慢 BRAM→字节选择→DSP 输入路径拆成两拍。
    原有字节索引和通道号仍从 byte_ram / lane_ram 取，必须和同拍 BRAM 输出一起锁存。
    在 REQ 等待尾项写回时额外多等一拍，稳态输入仍为一拍一组。
    """
    source=one(source,"wire[7:0]act_byte=act_read>>{byte_ram,3'b000};", """// M16。只调整普通 MAC 支路。BRAM 数据到达时先锁存完整 32 位字，
 // 同拍保存权重、字节序号和 DW 通道号。数据寄存器无复位，mac_stage=0 时内容无效。
 // FC 的输入为有符号 18 位，普通卷积取选定的 INT8 字节并扩展符号。
 reg mac_stage;
 reg [31:0] sampled_a,sampled_w;
 reg [1:0] sampled_byte,sampled_lane;
 wire [7:0] act_byte=sampled_a>>{sampled_byte,3'b000};""")
    source=one(source,'activation=fc?$signed(act_read[17:0])','activation=fc?$signed(sampled_a[17:0])')
    source=one(source,'mac_q<=resetn&&!soft_reset&&mac_ram;', """// mac_ram 标记 RAM 输出，mac_stage 标记整字寄存器，mac_q 标记 DSP 输入。
   // 非阻塞赋值允许下一项读数与当前项的有符号字节选择重叠。
   mac_stage<=resetn&&!soft_reset&&mac_ram;
   mac_q<=resetn&&!soft_reset&&mac_stage;""")
    source=one(source,'a_q<=act_read;w_q<=weight_read;av_q<=activation;lane_q<=lane_ram;',"""sampled_a<=act_read;sampled_w<=weight_read;
     sampled_byte<=byte_ram;sampled_lane<=lane_ram;
   end
   if(mac_stage)begin
     a_q<=sampled_a;w_q<=sampled_w;av_q<=activation;lane_q<=sampled_lane;""")
    source=one(source,'wire mac_drained=!mac_ram&&!mac_q&&!mac_p;',"""// REQ 只有等到末项通过 mac_p 累加后才能触发重量化。漏掉 mac_stage 会漏算孤立的尾项。
 wire mac_drained=!mac_ram&&!mac_stage&&!mac_q&&!mac_p;""")
    return source


def build(variant, output):
    check(not output.exists(),'use a fresh path')
    data=json.loads((B16/'stats.json').read_bytes())
    check(data['rtl_sha256']['cnn_axis_wrapper.v']=='fadfc0ef4b930a09136d5230b7d7661f76c24ccf61a0af895fb3db9f3cb3b3ae',
          'unexpected B16 revision')
    for f,want in data['rtl_sha256'].items():
        check(sha(B16/'rtl'/f)==want,'unexpected B16 file '+f)
    src=B16/'rtl'
    v=retime((src/'cnn_axis_wrapper.v').read_text(encoding='utf-8'))
    if variant in ('p16','m16'):
        v=twin(v)
    if variant=='m16':
        v=mac_operand(v)
    c=one((src/'v18_control.v').read_text(encoding='utf-8'),"32'h0021_0A13","32'h0021_"+CODES[variant])
    dst=output/'rtl'
    dst.mkdir(parents=True)
    for p in sorted(src.glob('*.v')):
        if p.name=='cnn_axis_wrapper.v':
            (dst/p.name).write_bytes(v.encode('utf-8'))
        elif p.name=='v18_control.v':
            (dst/p.name).write_bytes(c.encode('utf-8'))
        else:
            shutil.copyfile(p,dst/p.name)
    meta=dict(tag=variant,parent={'m16':'p16','p16':'r16','r16':'b16'}[variant],
              nominal_mhz=100,id='0x0021'+CODES[variant],banks=16,two_pixels=variant in ('p16','m16'),
              source_b16=sha(src/'cnn_axis_wrapper.v'),
              rtl_sha256={f.name:sha(f) for f in sorted(dst.glob('*.v'))})
    (output/'stats.json').write_bytes((json.dumps(meta,indent=2)+'\n').encode())
    print('PASS created',variant,meta['id'],meta['rtl_sha256']['cnn_axis_wrapper.v'])


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--variant',choices=tuple(CODES),required=True)
    p.add_argument('--out',type=Path,required=True)
    args=p.parse_args()
    build(args.variant,args.out)
