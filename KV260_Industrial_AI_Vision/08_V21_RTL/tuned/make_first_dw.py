"""从 F16 单独导出 S16，只为首个独立 DW 增加双像素路径。"""
import argparse
from hashlib import sha256
from pathlib import Path
import json

SOURCE=Path(__file__).resolve().parent/'f16'
PARENT='907dacd46024f878fd94fdc399d22f44f37c508bdb89da5ea276c36e592efe82'


def one(text,anchor,update):
    if text.count(anchor)!=1:
        raise ValueError('Expected a unique source block: '+anchor[:60])
    return text.replace(anchor,update)


def inputs(body):
    body=one(body," assign dout_b=data[sel ^ 3'd4];",""" // S16 残差 B 与 A 分区号异或 4，独立深度卷积同组读的两项相差 1。
 // 第二口独立记录已接受的分区选择。两个读指令在同一拍生效。
 reg [2:0] sel_b;
 always @(posedge clk) if(re_b)sel_b<=ra_b[2:0];
 assign dout_b=data[sel_b];""")
    return one(body,"""   if (!re || request || ra_b[2:0]!=(ra[2:0]^3'd4)) $fatal(1,"A16 bank conflict");""",
                 """   if (!re || request || ra_b[2:0]==ra[2:0]) $fatal(1,"S16 bank conflict");
   if (ra_b[2:0]!=(ra[2:0]^3'd4) && (ra[0] || ra_b!=ra+15'd1))
      $fatal(1,"S16 unsupported dual read");""")


def core(body):
    body=one(body,' wire twin_raster=wide;',""" // S16。只有第一层之后的 8 个独立 DW 包具备这个已填零的 130×130 光栅。
 // 不改变其它布局的独立 DW 窗口，也不把刚收到的命令组合译码放进发射路径。
 reg first_dw_pair;
 always @(posedge clk)begin
   if(!resetn||soft_reset) first_dw_pair<=0;
   else if(state==DECODE)first_dw_pair<=head[1]==9 && head[2]==16900 &&
     head[5]==4 && head[6]==130 && head[7]==130 && head[8]==128 && head[9]==128 &&
     head[10]==3 && head[11]==1;
 end
 wire twin_raster=wide||first_dw_pair;""")
    body=one(body," assign m_pair=(opcode==10 || paired_dw) && state==DOT;",
             " assign m_pair=((opcode==10 || paired_dw) && state==DOT)||(first_dw_pair && state==WIN);")
    old=""" // 并行读使能与 A 的地址寄存器在相同的边沿推进。复位不会使挂起请求跨包。
 always @(posedge clk)begin
   addr_b_q<=addr_b;
   re_act_b<=resetn&&!soft_reset&&vread&&fast_add;
 end
"""
    body=one(body,old,'')
    body=one(body,' reg [31:0] scan_data;',' reg [31:0] scan_data,scan_data_hi;')
    body=one(body,' always @(posedge clk) scan_data<=act_read;',""" always @(posedge clk)begin
   scan_data<=act_read;
   scan_data_hi<=act_read_b;
 end""")
    body=one(body,' wire in_window=col>=2&&line>=2&&(stride==1||(!col[0]&&!line[0]));',
             """ // 一行共 65 对输入。首对装填，每个后续输入对生成两个相邻的输出。
 wire in_window=first_dw_pair ? (col!=0 && line>=2) :
                              (col>=2&&line>=2&&(stride==1||(!col[0]&&!line[0])));
 always @(posedge clk)begin
   addr_b_q<=first_dw_pair ? {ra9[14:1],1'b1} : addr_b;
   re_act_b<=resetn&&!soft_reset&&((vread&&fast_add)||(scan&&first_dw_pair));
 end""")
    body=one(body,'  end else if(d_sample&&twin_raster)begin',"""  end else if(sampled&&first_dw_pair)begin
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
  end else if(d_sample&&twin_raster)begin""")
    body=one(body,'   if(scan)begin ra9<=ra9+1;if(ra9==act_end1)exhausted<=1;end',
             """   if(scan)begin
    if(first_dw_pair)begin ra9<=ra9+2;if(ra9==act_end2)exhausted<=1;end
    else begin ra9<=ra9+1;if(ra9==act_end1)exhausted<=1;end
   end""")
    body=one(body,'    if(col==iw-1)begin col<=0;line<=line+1;end else col<=col+1;',
                  '    if(first_dw_pair ? (col==64) : (col==iw-1))begin col<=0;line<=line+1;end else col<=col+1;')
    body=one(body,' wire [127:0] winacc_hi;\n','')
    body=one(body,' wire [127:0] winacc;', ' wire [127:0] winacc,winacc_hi;')
    body=one(body,'if(active9 && paired_dw)product<=x*w;','if(active9 && (first_dw_pair||paired_dw))product<=x*w;')
    body=one(body,'  wire signed [31:0] twin_acc=$signed(dotacc[4+lane])+bias_q;', """  // 首个 DW 和 PW 使用同一条宽输出通道，按已锁存的包类型选右窗口或 PW 点积。
  wire signed [31:0] upper_acc=first_dw_pair ? winacc_hi[32*lane+:32] : dotacc[4+lane];
  wire signed [31:0] twin_acc=upper_acc+bias_q;""")
    body=one(body,' always @(posedge clk) if(resetn && !soft_reset && fast_add)begin',""" always @(posedge clk) if(resetn&&!soft_reset&&state==WIN&&first_dw_pair)begin
   if(scan&&(ra9[0]||ra9>=16900))$fatal(1,"S16 pair read out of range");
   if(sampled&&(col>64||line>=130))$fatal(1,"S16 pair counters");
   if({rq_valid[3],rq_valid[2],rq_valid[1],rq_valid[0]}!==twin_valid || used>63)$fatal(1,"S16 quantizer skew");
 end
 always @(posedge clk) if(resetn && !soft_reset && fast_add)begin""")
    return body


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--out',type=Path,required=True)
    args=p.parse_args()
    if args.out.exists():
        raise FileExistsError('Please use a new snapshot path')
    summary=(SOURCE/'stats.json').read_bytes()
    if sha256(summary).hexdigest()!=PARENT:
        raise ValueError('Unexpected F16 snapshot')
    files={}
    for name,digest in json.loads(summary)['rtl_sha256'].items():
        content=(SOURCE/'rtl'/name).read_bytes()
        if sha256(content).hexdigest()!=digest:
            raise ValueError('Changed source '+name)
        if name=='cnn_axis_wrapper.v':
            content=core(content.decode()).encode()
        elif name=='v20_inputs.v':
            content=inputs(content.decode()).encode()
        elif name=='v18_control.v':
            content=one(content.decode(),"32'h0021_0513","32'h0021_0613").encode()
        files[name]=content
    hashes={name:sha256(data).hexdigest() for name,data in files.items()}
    prior=json.loads(summary)['rtl_sha256']
    if {k for k,v in hashes.items() if v!=prior[k]}!={'v18_control.v','cnn_axis_wrapper.v','v20_inputs.v'}:
        raise ValueError('Unexpected changes')
    meta=dict(tag='s16',parent='f16',id='0x00210613',nominal_mhz=100,source_f16=PARENT,
              banks=16,parallel_add=True,dual_write=True,first_dw_pair=True,rtl_sha256=hashes)
    (args.out/'rtl').mkdir(parents=True)
    for name,content in files.items():
        (args.out/'rtl'/name).write_bytes(content)
    (args.out/'stats.json').write_bytes((json.dumps(meta,indent=2)+'\n').encode())
    print('PASS S16',meta['id'],hashes['cnn_axis_wrapper.v'])


if __name__=='__main__':
    main()
