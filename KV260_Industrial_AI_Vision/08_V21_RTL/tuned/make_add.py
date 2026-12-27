"""A16 在 K16 基础上并行读取两条残差支路，复用双像素重量化器。

只在两路长度均为 8 的倍数时重排第二路的存储分区。对非 Q14 的包保留串行第三次重量化，
物理分区置换不影响逻辑地址和接口顺序。所有替换都核对唯一锚点与 K16 文件摘要。
"""
import argparse
from hashlib import sha256
from pathlib import Path
import json

SOURCE = Path(__file__).resolve().parent/'k16'
PARENT = 'bc14d9d703f2c0a17c93b39c65e1cff5f714e0d6d5604a04d5dcda5cdf7ca7bd'


def one(text, anchor, replacement):
    if text.count(anchor) != 1:
        raise ValueError('Unmatched or repeated anchor '+anchor)
    return text.replace(anchor,replacement)


def add_stage(body):
    body = one(body, 'input wire [14:0] nwords,', '''input wire [14:0] nwords,
 input wire fast_add,swap_bank,input wire [31:0] data_b,
 output wire [14:0] addr_b,output wire [127:0] acc_b,input wire [127:0] result_b,''')
    body = one(body, 'always @(posedge clk)data_q<=data;', '''// A16 同拍读两路，保持 BRAM 后的一级寄存器，两条 DSP 输入路径深度相同。
 (* DONT_TOUCH="true" *) reg [31:0] data_b_q;
 reg [127:0] second;
 always @(posedge clk)begin data_q<=data;data_b_q<=data_b;end''')
    body = one(body, ''' assign rd=take || (enable && requested);
 assign addr=requested?ptr+nwords:ptr;''', ''' // 两路按字寻址。长度 N 是 8 的倍数时，A[i] 的分区为 i%8，
 // B[i] 的分区为 (i%8)^4。异或只动 bit 2，原本连续的低、高两字仍在同一对内。
 // 对已重排但非 Q14 的包，串行读第二路时也必须做完全相同的异或。
 assign addr_b=(ptr+nwords) ^ (swap_bank ? 15'd4 : 15'd0);
 assign rd=take || (enable && requested && !fast_add);
 assign addr=(requested && !fast_add) ? addr_b : ptr;''')
    body = one(body,'(valid[0]||valid[1]||rescale)','(valid[0]||(!fast_add && valid[1])||rescale)')
    body = one(body,'assign coeff=rescale?2:valid[1]?1:0;', 'assign coeff=rescale?2:(!fast_add && valid[1])?1:0;')
    body = one(body,'phase<=(phase==(fixed_q14?1:2))?0:phase+1;', '''// 双支路每次 take 就完成了一个位置的发射，room 拉低时地址保持并向流水线注入气泡。
   // 有效位继续右移，已发往 BRAM 或 DSP 的数据不能因反压丢失。
   phase<=fast_add ? 0 : (phase==(fixed_q14?1:2))?0:phase+1;''')
    body = one(body,'if(requested)ptr<=ptr+1;', 'if(fast_add ? take : requested)ptr<=ptr+1;')
    body = one(body,'  assign acc[32*k+:32]=', '''  // 字中 4 个 INT8 通道各自符号扩展。重量化结果仍为 32 位，ADD 之后才做 Q14 饱和。
  assign acc_b[32*k+:32]={{24{data_b_q[8*k+7]}},data_b_q[8*k+:8]};
  assign acc[32*k+:32]=''')
    body = one(body,'''   if(valid[8])a[32*k+:32]<=result[32*k+:32];
   if(valid[9])sum[32*k+:32]<=a[32*k+:32]+result[32*k+:32];''', '''   // 两路结果同一拍到达，先锁存，下一拍求和。连续输出时非阻塞赋值取的是上一项。
   // 串行支路保留第二个结果晚一拍到达的顺序。两种模式共用原先的 Q14 舍入级。
   if(valid[8])begin a[32*k+:32]<=result[32*k+:32];second[32*k+:32]<=result_b[32*k+:32];end
   if(valid[9])sum[32*k+:32]<=a[32*k+:32]+(fast_add ? second[32*k+:32] : result[32*k+:32]);''')
    return body


def bank_ports(body):
    body = one(body,'input wire re, input wire [14:0] ra, output wire [31:0] dout,', '''input wire re, input wire [14:0] ra, output wire [31:0] dout,
 // A16 使用现有 8 个独立 BRAM 分区。第二个读地址仅在物理分区不同时有效。
 input wire re_b, input wire [14:0] ra_b, output wire [31:0] dout_b,''')
    body = one(body,' assign dout=data[sel];', ''' assign dout=data[sel];
 assign dout_b=data[sel ^ 3'd4];
 // synthesis translate_off
 always @(posedge clk) if (resetn && re_b) begin
   if (!re || request || ra_b[2:0]!=(ra[2:0]^3'd4)) $fatal(1,"A16 bank conflict");
 end
 // synthesis translate_on''')
    body = one(body,'wire fetch=request || (re && ra[2:0]==ID);', '''wire select_b=re_b && ra_b[2:0]==ID;
   wire fetch=request || (re && ra[2:0]==ID) || select_b;''')
    body = one(body,'.ra(request?win_addr:ra[14:3])','.ra(request?win_addr:select_b?ra_b[14:3]:ra[14:3])')
    return body


def wrapper(body):
    body = one(body,' wire vissue,vfinal,vread;wire [14:0] vaddr;', ''' wire vissue,vfinal,vread;wire [14:0] vaddr;
 // A16。加法包先写连续 A，再写等长 B，最后才获得量化参数。
 // 因而分区置换只依赖已知的长度，不能依赖尚未收到的 Q14 标志。
 wire swap_bank=addop && head[13][2:0]==0;
 wire fast_add=vp && swap_bank && add_q14;
 wire [14:0] addr_b;
 wire [31:0] act_read_b;
 wire [127:0] vacc_b,vresult_b;
 reg [14:0] addr_b_q;
 reg re_act_b;
 wire [14:0] act_write_index=idx[14:0] ^
      ((swap_bank && idx>=head[13][15:0]) ? 15'd4 : 15'd0);
 // 并行读使能与 A 的地址寄存器在相同的边沿推进。复位不会使挂起请求跨包。
 always @(posedge clk)begin
   addr_b_q<=addr_b;
   re_act_b<=resetn&&!soft_reset&&vread&&fast_add;
 end''')
    body = one(body,'   .nwords(head[13][14:0]),.rd(vread)', '''   .fast_add(fast_add),.swap_bank(swap_bank),.data_b(act_read_b),
   .addr_b(addr_b),.acc_b(vacc_b),.result_b(vresult_b),
   .nwords(head[13][14:0]),.rd(vread)''')
    body = one(body,'''  requantize u_hi(.clk(clk),.resetn(resetn&&!soft_reset),.in_valid(rq_go&&twin_raster),
   .acc(twin_acc),.multiplier(mult_mem[coeff]),.shift(shift_mem[coeff]),.clip8(1'b1),''', '''   // stride=2 PW 与 Add 分属不同状态。并行残差借用第二重量化器，
   // 支路 B 固定用系数 1，不加偏置、不截成 INT8。也不施加 PW 的激活。
   wire [4:0] upper_coeff=fast_add ? 5'd1 : coeff;
   assign vresult_b[lane*32+:32]=twin_result;
   requantize u_hi(.clk(clk),.resetn(resetn&&!soft_reset),.in_valid(rq_go&&(twin_raster||fast_add)),
    .acc(fast_add ? vacc_b[lane*32+:32] : twin_acc),
    .multiplier(mult_mem[upper_coeff]),.shift(shift_mem[upper_coeff]),.clip8(!fast_add),''')
    body = one(body, ' always @(posedge clk) if(resetn && !soft_reset && stream_dw && twin_raster) begin', ''' always @(posedge clk) if(resetn && !soft_reset && fast_add)begin
   if(used>63 || (twin_valid[0]!==rq_valid[0]))$fatal(1,"A16 output credit or quantizer skew");
   if(vissue && vcoeff!=0)$fatal(1,"A16 coefficient A");
 end
 always @(posedge clk) if(resetn && !soft_reset && stream_dw && twin_raster) begin''')
    body = one(body,'.we(act_wr_q),.wa(idx[14:0]),.din(act_d0),', '''.we(act_wr_q),.wa(act_write_index),.din(act_d0),
   .re_b(re_act_b),.ra_b(addr_b_q),.dout_b(act_read_b),''')
    return body


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--out', type=Path, required=True)
    out=parser.parse_args().out
    if out.exists():
        raise ValueError('Use a new path')
    reference=json.loads((SOURCE/'stats.json').read_bytes())['rtl_sha256']
    if reference['cnn_axis_wrapper.v']!=PARENT:
        raise ValueError('Unexpected K16 parent')
    files={}
    for name, expected in reference.items():
        files[name]=(SOURCE/'rtl'/name).read_bytes()
        if sha256(files[name]).hexdigest()!=expected:
            raise ValueError('Source changed '+name)
    changes={'add_pipeline.v':add_stage,'v20_inputs.v':bank_ports,'cnn_axis_wrapper.v':wrapper,
             'v18_control.v':lambda s:one(s, "32'h0021_0E13", "32'h0021_0F13")}
    for name, edit in changes.items():
        files[name]=edit(files[name].decode()).encode()
    (out/'rtl').mkdir(parents=True)
    for name, data in files.items():
        (out/'rtl'/name).write_bytes(data)
    metadata=dict(tag='a16',parent='k16',nominal_mhz=100,id='0x00210F13',banks=16,two_pixels=True,
                  parallel_add=True,source_k16=PARENT,rtl_sha256={k:sha256(v).hexdigest() for k,v in files.items()})
    (out/'stats.json').write_bytes((json.dumps(metadata,indent=2)+'\n').encode())
    print('PASS created a16',metadata['id'],metadata['rtl_sha256']['cnn_axis_wrapper.v'])


if __name__=='__main__':
    main()
