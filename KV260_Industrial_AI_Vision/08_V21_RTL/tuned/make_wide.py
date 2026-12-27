"""从冻结的 S16 代码独立生成 W16 四字激活快照。"""
import argparse
import json
from pathlib import Path
from hashlib import sha256

ap=argparse.ArgumentParser(description=__doc__)
g=ap.add_mutually_exclusive_group(required=True)
g.add_argument('--check',action='store_true')
g.add_argument('--out',type=Path)
opt=ap.parse_args()
rtl=Path(__file__).resolve().parents[1]
dest=rtl/'tuned/w16' if opt.check else opt.out
sha=lambda b:sha256(b).hexdigest()
src=rtl/'tuned/s16'
if sha((src/'stats.json').read_bytes())!='0050c3a00fbdebed1a8df2d9134bc4bfc9186c42317c1aa986fe793c9d642aac':
    raise ValueError('Unexpected S16 baseline')
base=json.loads((src/'stats.json').read_bytes())['rtl_sha256']
inputs={f.name:f.read_bytes() for f in (src/'rtl').glob('*.v')}
if {n:sha(data) for n,data in inputs.items()}!=base:
    raise ValueError('Unexpected change to S16 source')
target=dict(inputs)
def source(name):
    global s,current
    current=name
    s=inputs[name].decode('utf8').replace('\r\n','\n')
def put():
    target[current]=s.encode('utf8')
def sub(a,b):
    global s
    if s.count(a)!=1:
        raise ValueError('Ambiguous source anchor in '+current+': '+a[:90])
    s=s.replace(a,b,1)
def section(a,b,new):
    global s
    start=s.index(a); end=s.index(b,start+len(a))
    s=s[:start]+new+s[end:]

source('v18_control.v')
sub('0021_0613','0021_0713')
put()

source('v18_scratch.v')
section('// 读口一次','module v18_scratch',"""// W16 只对选定的连续 16 字节对齐激活行启用四字读。其他命令沿用原单/双字接口。
// 单字和双字写端口保留原协议。读写地址、传输长度和统计值仍以 32 位字计。
""")
sub('    input wire r_start,',"""    input wire r_wide, output wire r_four, output wire [63:0] r_upper,
    input wire r_start,""")
sub('AW=$clog2(BITS/64)','AW=$clog2(BITS/128)')
sub('    // 当这一区域进 URAM 时，每次硬复位或故障复位完成后先写 67,600 个零拍。', '''    // 冷清零仍用 67,600 拍。一个 128 位地址对应两次连续清零，覆盖原有的零边框。''')
sub('    wire pair_next=', '''    reg wide_row;
    wire quad_next=wide_row && !ra[1] && !ra[0] && pending>=4;
    wire pair_next=''')
sub("wire [1:0] advance=pair_next ? 2'd2 : 2'd1;","wire [2:0] advance=quad_next ? 3'd4 : (pair_next ? 3'd2 : 3'd1);")
sub("pending=={14'd0,advance}","pending=={13'd0,advance}")
section('    wire [7:0] mask=', '    xpm_memory_sdpram', '''    wire [7:0] half_mask=w_pair ? 8'hff : (wa[0] ? 8'hf0 : 8'h0f);
    wire [15:0] mask=clearing ? 16'hffff : (wa[1] ? {half_mask,8'd0} : {8'd0,half_mask});
    wire [63:0] wr_half={(w_pair ? w_hi : w_data),w_data};
    wire [127:0] q;
    wire [AW-1:0] read_addr=ra[AW+1:2];
    wire [AW-1:0] write_addr=clearing ? clear_addr[AW:1] : wa[AW+1:2];
''')
sub('WRITE_DATA_WIDTH_A(64)','WRITE_DATA_WIDTH_A(128)')
sub('READ_DATA_WIDTH_B(64)','READ_DATA_WIDTH_B(128)')
sub("clearing ? 64'd0 : {(w_pair ? w_hi : w_data),w_data}","clearing ? 128'd0 : {2{wr_half}}")
section('    reg [P-1:0] valid_pipe,','    always @(posedge clk) begin\n        if(!resetn)', '''    reg [P-1:0] valid_pipe, last_pipe, pair_pipe, odd_pipe, half_pipe, quad_pipe;
    wire [63:0] half_data=half_pipe[P-1] ? q[127:64] : q[63:0];
    (* ram_style="distributed" *) reg [130:0] fifo [0:7];
    wire [130:0] front=fifo[retired[2:0]];
    assign r_valid=returned!=retired;
    assign r_four=front[130];
    assign r_upper=front[129:66];
    assign r_pair=front[64];
    assign r_hi=front[63:32];
    assign r_data=front[31:0];
    always @(posedge clk) begin
        if(valid_pipe[P-1])
            fifo[returned[2:0]] <= {quad_pipe[P-1],q[127:64],last_pipe[P-1],pair_pipe[P-1],
                                    half_data[63:32],odd_pipe[P-1] ? half_data[63:32] : half_data[31:0]};
    end
''')
sub('            valid_pipe<=0;', '            half_pipe<=0; quad_pipe<=0; wide_row<=0;\n            valid_pipe<=0;')
sub('            if(r_start) begin', '''            half_pipe<={half_pipe[P-2:0],ra[1]};
            quad_pipe<={quad_pipe[P-2:0],quad_next};
            if(r_start) begin
                // 不支持整行四字时，整条命令保持旧协议，避免单个字跨越命令边界。
                wide_row<=r_wide && r_index[1:0]==0 && r_words[1:0]==0;''')
sub('        if(reserved>8)', '''        if(fetch && wide_row && !quad_next) $fatal(1,"W16 unaligned prefetch");
        if(r_valid && r_four && !r_pair) $fatal(1,"W16 four-lane marker");
        if(reserved>8)''')
put()

source('v18_sequencer.v')
sub('    wire [31:0] ram_data, ram_hi;', '''    wire [31:0] ram_data, ram_hi;
    wire [63:0] ram_upper;
    wire ram_four;
    // 冻结的 387 包计划中，32 号以后 mode=1 的片上输入行只服务于 PW 或 PW→DW。
    // 前面的首层和独立 DW 均按原宽度工作。权重、偏置、配置和残差都不改动。
    reg matrix_packet;
    always @(posedge clk) begin
        if (!resetn || aborting) matrix_packet<=0;
        else if(state==CONFIGURE) matrix_packet<=(packet_count[8:0]>=9'd32 && rom[185:184]==2'd1);
    end''')
sub('    reg slot_valid, slot_last, slot_pair;', '''    reg slot_valid, slot_last, slot_pair, slot_four;
    reg [63:0] slot_upper;
    wire next_four=local_read && ram_four;
    wire [15:0] next_words=next_four ? 16'd4 : (next_pair ? 16'd2 : 16'd1);''')
sub("    wire [15:0] next_words=next_four ? 16'd4 : (next_pair ? 16'd2 : 16'd1);\n",'')
sub('    wire use_pair;', '''    wire [15:0] next_words=next_four ? 16'd4 : (next_pair ? 16'd2 : 16'd1);
    wire use_pair;''')
sub('            slot_valid<=0; slot_pair<=0; slot_last<=0;', '            slot_valid<=0; slot_pair<=0; slot_last<=0; slot_four<=0;')
sub('            slot_valid<=input_valid;', '''            slot_valid<=input_valid;
            slot_four<=input_valid && next_four;
            slot_upper<=ram_upper;''')
sub("remaining==(next_pair?16'd2:16'd1)","remaining==next_words")
sub("remaining-(next_pair?2'd2:2'd1)","remaining-next_words")
sub('        .s_data(slot_data),','        .s_four(slot_four),.s_upper(slot_upper),\n        .s_data(slot_data),')
sub('        .r_index(request[20:2])','        .r_wide(matrix_packet),.r_upper(ram_upper),.r_four(ram_four),\n        .r_index(request[20:2])')
sub('    wire part_done=', '''    // synthesis translate_off
    always @(posedge clk) if(resetn && !aborting && in_stream) begin
        if(input_valid && slot_ready && remaining<next_words) $fatal(1,"W16 command underflow");
        if(slot_valid && s_ready && slot_four && !(slot_pair && use_pair)) $fatal(1,"W16 lost upper half");
    end
    // synthesis translate_on
    wire part_done=''')
put()

source('cnn_axis_wrapper.v')
sub(' input wire[31:0]s_data,s_hi,', ''' input wire s_four, input wire [63:0] s_upper,
 input wire[31:0]s_data,s_hi,''')
sub(' assign take_two=s_pair && (act_pair_ok || wt_pair_ok);', ''' // 对齐的四字标记只由片上适配器产生。take_two 表示无需拆分下半字。
 // 未请求四字的 ACT/矩阵均保留原单字、双字握手。
 assign take_two=s_four || (s_pair && (act_pair_ok || wt_pair_ok));''')
sub(" wire [15:0] input_step=take_two ? 16'd2 : 16'd1;", " wire [15:0] input_step=s_four ? 16'd4 : (take_two ? 16'd2 : 16'd1);")
sub(' // Precompute thresholds once per header. Counters advance by one or two',' // Precompute thresholds once per header. Counters advance by one, two or four')
sub(' reg [15:0] act_end1,act_end2,wt_end1,wt_end2,plane_end1,plane_end2;', ''' reg [15:0] act_end1,act_end2,wt_end1,wt_end2,plane_end1,plane_end2;
 reg [15:0] act_end4,plane_end4;''')
sub("   act_end1<=head[2][15:0]-16'd1;", "   act_end4<=head[2][15:0]-16'd4;plane_end4<=plane_check[17:2]-16'd4;\n   act_end1<=head[2][15:0]-16'd1;")
sub('   tail_one<=take_two ? (idx==act_end3) : (idx==act_end2);', '   tail_one<=!s_four && (take_two ? (idx==act_end3) : (idx==act_end2));')
sub(' wire act_last=take_two ? (idx==act_end2) : (idx==act_end1);',' wire act_last=s_four ? (idx==act_end4) : (take_two ? (idx==act_end2) : (idx==act_end1));')
sub('   if(take_two ? (offset==plane_end2) : (offset==plane_end1))begin', '   if(s_four ? (offset==plane_end4) : (take_two ? (offset==plane_end2) : (offset==plane_end1)))begin')
sub('  reg pixel_we,pixel_pair,filter_we;', '''  reg pixel_we,pixel_pair,pixel_four,filter_we;
  (* DONT_TOUCH="true" *) reg [63:0] act_extra;
  reg high_slot;
  always @(posedge clk) if(rd9) high_slot<=rdpos[1];''')
sub('   pixel_pair<=take_two; upper_data<=s_hi;', '''   pixel_pair<=take_two; upper_data<=s_hi;
   pixel_four<=s_four;act_extra<=s_upper;''')
section('  v6_store #(.AW(10)) pixels0', '  assign pix[32*b+:32]', '''  // 相同的 2048 个 32 位字，改成 4 × 512。ACT 一拍最多收四字，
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
''')
sub('    default:state<=IDLE;\n   endcase\n  end\n end\nendmodule', '''    default:state<=IDLE;
   endcase
   // 宽模式由冻结计划指定。收到与本地解码不符的四字包时显式停机，禁止静默错位。
   if(s_valid && s_ready && s_four &&
      (!wide || state!=ACT || !s_pair || area[1:0]!=0 || idx[1:0]!=0 || act_need[1:0]!=0))begin
      state<=ERROR;error_code<=24;
   end
  end
 end
endmodule''')
put()

stats={'tag':'w16','parent':'s16','id':'0x00210713','nominal_mhz':100,'source_s16':sha((src/'stats.json').read_bytes()),
       'banks':16,'parallel_add':True,'dual_write':True,'first_dw_pair':True,'quad_act':True,
       'rtl_sha256':{n:sha(data) for n,data in target.items()}}

changes={k for k,v in target.items() if v!=inputs[k]}
if changes!={'cnn_axis_wrapper.v','v18_sequencer.v','v18_scratch.v','v18_control.v'}:
    raise ValueError('Changed files '+str(changes))
if opt.check:
    if json.loads((dest/'stats.json').read_bytes())!=stats:
        raise ValueError('W16 metadata mismatch')
    if target!={p.name:p.read_bytes() for p in (dest/'rtl').glob('*.v')}:
        raise ValueError('W16 files do not match generator')
else:
    if dest.exists():
        raise FileExistsError('Select a new directory for the W16 source snapshot')
    (dest/'rtl').mkdir(parents=True)
    for name,content in target.items():
        (dest/'rtl'/name).write_bytes(content)
    (dest/'stats.json').write_bytes((json.dumps(stats,indent=2)+'\n').encode())
print('PASS W16',len(target),'files',len(changes),'changes',stats['id'])
