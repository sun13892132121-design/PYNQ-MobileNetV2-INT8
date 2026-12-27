"""从 A16 冻结快照生成独立 D16。只改 PL 内部流宽和片上存储写入，保留原调度 ROM。"""
import argparse
from hashlib import sha256
from pathlib import Path
import json

SOURCE = Path(__file__).resolve().parent/'a16'
PARENT = 'bd61ad1fef52c3e8e56e65c7152032d9f93a8e818e8d8894e2c5cab6117b01ef'
RIGHT = r''' // D16 步长 1 的右列窗口与左列共用卷积核、偏置和量化参数。两列采用独立激活，
 // 不能套用首层同像素、不同卷积核的打包方式。保留两拍乘法和五拍归约，匹配 stv[6]。
 wire [127:0] winacc_hi;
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
            if(active9 && paired_dw)product<=x*w;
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

'''

def one(text, anchor, replacement):
    if text.count(anchor) != 1:
        raise ValueError('Unmatched or repeated anchor '+anchor)
    return text.replace(anchor,replacement)


def scratch(body):
    body=one(body,'// 写口一次收 32 位，通过 4 个字节使能更新选中半字。写读共享上升沿，无异步 CDC。','''// D16 写口可收 32 位或对齐的 64 位。单字用 4 个字节使能更新选中半字，双字使能全开。
 // 读写使用同一时钟。外部命令长度、地址索引和剩余量始终按 32 位字计数。''')
    body=one(body,'    input wire [31:0] w_data,','    input wire w_pair, input wire [31:0] w_hi, w_data,')
    body=one(body,"wire [7:0] mask=clearing ?","wire [1:0] w_step=w_pair ? 2'd2 : 2'd1;\n    wire [7:0] mask=(clearing || w_pair) ?")
    body=one(body,"64'd0 : {w_data,w_data}","64'd0 : {(w_pair ? w_hi : w_data),w_data}")
    for source,target in [("wa<=wa+1'b1;","wa<=wa+w_step;"),("remain<=remain-1'b1;","remain<=remain-w_step;"),("w_done<=remain==1;","w_done<=remain==w_step;")]:
        body=one(body,source,target)
    return one(body,'if(fetch && put && read_addr==write_addr)','''if(put && w_pair && (wa[0] || remain[0])) $fatal(1,"D16 URAM write pair");
        if(fetch && put && read_addr==write_addr)''')


def sequencer(body):
    body=one(body,'    wire [31:0] m_data;','''    wire [31:0] m_data,m_hi,sc_hi;
    wire m_pair,sc_pair;''')
    body=one(body,'.m_data(m_data),','.m_hi(m_hi),.m_pair(m_pair),.m_data(m_data),')
    body=one(body,'    reg [36:0] oq0,oq1;', '''    // D16 共两个弹性槽，背压保持完整 70 位。低 37 位沿用旧布局，
    // [68:37] 为相邻的高 32 位字，bit69 指示高字是否有效。
    reg [69:0] oq0,oq1;''')
    body=one(body,'wire [36:0] front=', 'wire [69:0] front=')
    for queue in ('oq0','oq1'):
        body=one(body,queue+'<={m_last,m_keep,m_data}',queue+'<={m_pair,m_hi,m_last,m_keep,m_data}')
    body=one(body,'.s_data(front[31:0]),','.s_pair(front[69]),.s_hi(front[68:37]),.s_data(front[31:0]),')
    body=one(body,'.data(sc_data),','.data_hi(sc_hi),.data_pair(sc_pair),.data(sc_data),')
    body=one(body,'.w_data(sc_data),','.w_hi(sc_hi),.w_pair(sc_pair),.w_data(sc_data),')
    return one(body,'    assign wr_data=aborting', '''    // 成对写只在 CHW 到 URAM 路径生效。对外 HP0 仍使用原 32 位写接口。
    // synthesis translate_off
    always @(posedge clk)if(resetn && !aborting && sc_valid && sc_pair && !local_write)
        $fatal(1,"D16 high word forwarded to external writer");
    // synthesis translate_on
    assign wr_data=aborting''')


def scatter(body):
    body=one(body,'    input  wire [31:0] s_data,','''    input  wire [31:0] s_data,
    // D16 成对输入的两项是连续两个 HWC4 像素。输出为同一通道的两个连续 CHW 字。
    input  wire [31:0] s_hi, input wire s_pair,
    output reg [31:0] data_hi, output wire data_pair,''')
    first=body.index('    wire final_word')
    last=body.index('    // Synchronous RAM read',first)
    body=body[:first]+'''    // words、offset、pixel_left 均以原 32 位字计数。pair 只改变每次握手的步长。
    // s_pair 由首个有效拍锁存。即使输入最后一项早于页内转置结束，输出宽度也不改变。
    reg pair_mode,have_mode,pair_allowed;
    wire [1:0] take_words=s_pair ? 2'd2 : 2'd1;
    wire [1:0] issue_words=pair_mode ? 2'd2 : 2'd1;
    assign data_pair=pair_mode;
    wire final_word = left == take_words;
    wire end_plane = pixel_left == take_words;
    wire end_page = (s_pair ? offset==10'd1022 : (&offset)) || end_plane || final_word;
    wire wrong_step = (have_mode && s_pair!=pair_mode) || (s_pair && !pair_allowed);
    wire bad_beat = take && ((s_keep != 4'hf) || wrong_step || (s_last != final_word) ||
                    (!raw_mode && !row_mode && end_plane &&
                     ((group_left == 16'd1) != final_word)) ||
                    (!raw_mode && final_word && !end_plane));

    // 每 4 个空间位置形成 128 位块。低通道占 [31:0]，最左侧的像素位于 LSB。
    // 上一对的两个字保留在 first_three[95:32]，当前对的顺序为 s_hi、s_data。
    wire [127:0] quartet=s_pair ? {s_hi,s_data,first_three[95:32]} : {s_data,first_three};
    wire [127:0] transposed;
    genvar k;
    generate for (k=0; k<4; k=k+1) begin : g_pack
        assign transposed[32*k+:32]={quartet[96+8*k+:8],quartet[64+8*k+:8],
                                     quartet[32+8*k+:8],quartet[8*k+:8]};
    end endgenerate
    // 原来两页各 256×128 位。按块地址的奇偶拆成两组，容量不变。
    // 成对读从偶数块开始。旧标量及 ROW 模式仍能选奇数块，不假定它们成对输出。
    (* ram_style="block" *) reg [127:0] pages0 [0:255],pages1 [0:255];
    reg [127:0] even_q,odd_q;
    reg odd_read;
    wire [127:0] rd_q=odd_read ? odd_q : even_q;
    wire [7:0] write_index = {producer,offset[9:3]};
    wire [8:0] read_index = {consumer,row_mode ? {2'b0,rd_index[7:2]} : rd_index};
    wire out_move = !out_valid || ready;
    wire rd_move = !rd_valid || out_move;
    wire issue = (state == SEND) && !raw_mode && rd_move;
    always @(posedge clk) begin
        if (take && !raw_mode) begin
            first_three <= quartet[127:32];
            if (s_pair ? offset[1] : (&offset[1:0])) begin
                if (offset[2]) pages1[write_index] <= row_mode ? quartet : transposed;
                else           pages0[write_index] <= row_mode ? quartet : transposed;
            end
        end
        if (issue) begin
            even_q<=pages0[read_index[8:1]];
            odd_q<=pages1[read_index[8:1]];
            odd_read<=read_index[0];
        end
    end

''' + body[last:]
    body=one(body,'                case (rd_lane)','''                // 与原 data 共享 out_move，ready=0 时上下半字必须同时保持。
                data_hi <= odd_q[rd_lane*32+:32];
                case (rd_lane)''')
    body=one(body,'\n            producer <= 0;','''
            producer <= 0;
            pair_mode<=0;have_mode<=0;pair_allowed<=0;''')
    body=one(body,'                    consumer <= 0;','''                    consumer <= 0;
                    pair_mode<=0; have_mode<=0;
                    pair_allowed<=mode==CHW && dst[31] && dst[2:0]==0 &&
                                  pitch[2:0]==0 && pixels[2:0]==0 && words[2:0]==0;''')
    body=one(body,"left <= left - 1'b1;",'''if (!have_mode) begin have_mode<=1; pair_mode<=s_pair; end
                left <= left - take_words;''')
    for source,target in [
      ("offset + 1'b1","offset + take_words"),("pixel_left - 1'b1","pixel_left - take_words"),
      ("{1'b0,offset} + 1'b1","{1'b0,offset} + take_words"),
      ("rd_index + 1'b1","rd_index + issue_words"),("issue_left - 1'b1","issue_left - issue_words"),
      ("issue_left == 1","issue_left == issue_words")]:
        body=one(body,source,target)
    body=one(body,'endmodule','''    // synthesis translate_off
    always @(posedge clk) if(resetn && live)begin
        if(take && wrong_step) $fatal(1,"D16 illegal CHW pair");
        if(issue && pair_mode && (read_index[0] || issue_left[0]))$fatal(1,"D16 split CHW read");
        if(pair_mode && cmd_valid && (cmd_addr[2:0]!=0 || cmd_words[0]))$fatal(1,"D16 unaligned write");
        if(take && !raw_mode && issue && producer==consumer)$fatal(1,"D16 page ownership");
    end
    // synthesis translate_on
endmodule''')
    return body


def wrapper(body):
    body=one(body,'output wire[31:0]m_data,','output wire[31:0]m_data,m_hi,output wire m_pair,')
    start=body.index(' // P16。只对 opcode=12')
    end=body.index(' wire [31:0] twin_packed;',start)
    body=body[:start]+''' // D16 对所有 PW 和融合块同拍量化两个像素。步长 2 的 DW 每两列仍只产生一个位置，
 // 步长 1 的 DW 同时生成左右两个位置。空间输入宽度由包头校验为 4 的倍数。
 wire twin_raster=wide;
 wire paired_dw=fused && !head[13][0];
 assign m_pair=(opcode==10 || paired_dw) && state==DOT;
 wire [1:0] out_step=m_pair ? 2'd2 : 2'd1;
''' + body[end:]
    body=one(body,' wire [31:0] d_packed;', ''' wire [31:0] d_packed,d_packed_hi;
 wire [3:0] high_valid;
 (* ram_style="distributed" *) reg [31:0] d_high[0:63];''')
    start=body.index('   // 双像素模式下 dx')
    end=body.index('   d_expected<=',start)
    body=body[:start]+'''   // 步长 1 时在每行末尾注入一个零对，给最靠右的窗口补零，不从 FIFO 消耗真实位置。
   // 步长 2 时最左列由 tap9 显式置零，沿用 P16 的列数和垂直取样。
   d_width<=(iw>>1)+(head[13][0] ? 9'd0 : 9'd1);d_height<=padded_h[8:0];
''' + body[end:]
    body=one(body,'if(d_push)begin d_fifo[d_qp]<=d_packed;', 'if(d_push)begin d_high[d_qp]<=d_packed_hi;d_fifo[d_qp]<=d_packed;')
    body=one(body,'d_sent<=d_sent+1;', 'd_sent<=d_sent+out_step;')
    body=one(body,'sent<=sent+1;', 'sent<=sent+out_step;')
    body=one(body,'tx_words<=tx_words+1;', 'tx_words<=tx_words+out_step;')
    body=one(body,'''    d_window<=twin_raster?(dy>=2&&!dy[0]):
              (dx>=2&&dy>=2&&(!head[13][0]||(!dx[0]&&!dy[0])));''',
             '''    d_window<=dy>=2 && (head[13][0] ? !dy[0] : dx!=0);''')
    body=one(body,' wire [63:0] pair_top=pair1[win_col[7:0]];', ''' wire [63:0] pair_top=pair1[win_col[7:0]];
 // 上一对的两个位置，再附加它左侧一列，供下一次窗口发射。
 reg [95:0] prev_top,prev_mid,prev_bot;
 reg [31:0] tap_hi[0:8];''')
    start=body.index('   tap9[0]<=(win_col==0)')
    end=body.index('  end else if(sampled||d_sample)',start)
    body=body[:start]+'''   if(paired_dw)begin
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
''' + body[end:]
    body=one(body,' genvar di;',RIGHT+' genvar di;')
    body=one(body,'  reg signed [31:0] acc_q;', '  reg signed [31:0] acc_q,acc_q_hi;')
    body=one(body,'   acc_q<=winacc[32*di+:32]+d_bias[di];', '''   acc_q<=winacc[32*di+:32]+d_bias[di];
   acc_q_hi<=winacc_hi[32*di+:32]+d_bias[di];''')
    body=one(body,'  assign d_packed[8*di+:8]=','''  // 两路使用相同的输出通道参数，各自执行原来的 INT32 乘法、舍入及限幅。
  wire signed [31:0] result_hi;
  requantize u_q_right(.clk(clk),.resetn(resetn&&!soft_reset),.in_valid(take_q&&paired_dw),
   .acc(acc_q_hi),.multiplier(coeff_q),.shift(shift_q),.clip8(1'b1),
   .out_valid(high_valid[di]),.result(result_hi));
  assign d_packed_hi[8*di+:8]=(head[13][3]&&result_hi[31])?8'b0:result_hi[7:0];
  assign d_packed[8*di+:8]=''')
    body=one(body,'  if(d_step && dx>=d_width)', '''  if(paired_dw && (d_valid!==high_valid))$fatal(1,"D16 DW quantizer skew");
  if(d_step && dx>=d_width)''')
    body=one(body,' assign m_data=stream_dw', ''' // 对外汇报的 core_tx 和输出长度按 32 位字计。未配对时 m_hi 固定为零。
 assign m_hi=m_pair ? (stream_dw ? d_high[d_qr] : twin_fifo[qr]) : 32'd0;
 assign m_data=stream_dw''')
    body=one(body,'d_sent==d_expected-1','d_sent==d_expected-out_step')
    if body.count('sent==expected-1')!=2:
        raise ValueError('Unexpected end predicates')
    body=body.replace('sent==expected-1','sent==expected-out_step')
    return body


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--out', type=Path, required=True)
    out=parser.parse_args().out
    if out.exists():
        raise ValueError('Use a new path')
    reference=json.loads((SOURCE/'stats.json').read_bytes())['rtl_sha256']
    if reference['cnn_axis_wrapper.v']!=PARENT:
        raise ValueError('Unexpected A16 parent')
    files={}
    for name, expected in reference.items():
        files[name]=(SOURCE/'rtl'/name).read_bytes()
        if sha256(files[name]).hexdigest()!=expected:
            raise ValueError('Source changed '+name)
    changes={'v18_scratch.v':scratch,'v18_scatter.v':scatter,'v18_sequencer.v':sequencer,
             'cnn_axis_wrapper.v':wrapper,
             'v18_control.v':lambda s:one(s, "32'h0021_0F13", "32'h0021_0413")}
    for name, edit in changes.items():
        files[name]=edit(files[name].decode()).encode()
    (out/'rtl').mkdir(parents=True)
    for name, data in files.items():
        (out/'rtl'/name).write_bytes(data)
    metadata=dict(tag='d16',parent='a16',nominal_mhz=100,id='0x00210413',banks=16,two_pixels=True,
                  parallel_add=True,dual_write=True,source_a16=PARENT,rtl_sha256={k:sha256(v).hexdigest() for k,v in files.items()})
    (out/'stats.json').write_bytes((json.dumps(metadata,indent=2)+'\n').encode())
    print('PASS created d16',metadata['id'],metadata['rtl_sha256']['cnn_axis_wrapper.v'])


if __name__=='__main__':
    main()
