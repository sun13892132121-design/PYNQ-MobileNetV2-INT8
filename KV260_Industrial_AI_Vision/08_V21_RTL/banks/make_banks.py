"""以 U1344 已验证的存储布局为前提，单独研究 PW 并行度。

脚本保持输入与参数的字节顺序不变。所有权重值只读，生成文件只包含层尺寸统计和 RTL。
只接受 P125 固定模型，不能直接把其他形状的网络交给此计算器。
"""
from pathlib import Path
from collections import Counter
import hashlib
import struct
import json
import shutil
import argparse

HERE=Path(__file__).resolve().parent
U=HERE.parent/'uram/u1344'
PACK_SHA='350b3a9394a91904ea1c9d94e3d57d7563148123334bff83c8384bddb8542f65'
CORE_SHA='f66a2f8730d9790cd4b52f0dc7592a041772ef664d85e0bc757ba6d4fbf6b0ca'
CODES={8:'0813',16:'0A13'}


def require(ok,why):
    if not ok: raise ValueError(why)


def sha(f):
    return hashlib.sha256(f.read_bytes()).hexdigest()


def check_model(v20,banks):
    """静态证明每个包能装入较浅的输入和权重分区，统计理论发射节拍下界。"""
    parameters=v20/'deployment/p125/parameters.bin'
    require(sha(parameters)==PACK_SHA,'Unverified model parameters')
    data=parameters.read_bytes()
    schedule=json.loads((U/'schedule.json').read_bytes())
    statistics=Counter()
    shapes=Counter()
    for p in schedule['packets']:
        if p['code'] not in (10,12): continue
        h=struct.unpack_from('<16I',data,p['const']-schedule['parameter_offset'])
        _,kind,act,weights,cin,cout,ih,iw=h[:8]
        require(kind==p['code'] and cin%8==0 and cout%4==0,'wrong PW grouping')
        require(ih*iw%4==0 and act==cin*ih*iw//4,'wrong feature length')
        require(weights==cin*cout//4 and weights<=8192,'wrong coefficient length')
        rows=(cin+banks-1)//banks
        area=ih*iw//4
        act_depth=rows*area
        wt_depth=rows*(cout//4)
        require(act_depth<=32768//banks and wt_depth<=8192//banks,'bank capacity exceeded')
        shapes[(cin,cout,ih,iw,kind)]+=1
        statistics['packets']+=1
        statistics['padded_packets']+=int(bool(cin%banks))
        statistics['max_bank_input_words']=max(statistics['max_bank_input_words'],act_depth)
        statistics['max_bank_filter_words']=max(statistics['max_bank_filter_words'],wt_depth)
        limit=4 if area%2 else 8
        slots=area if area%2 else area//2
        statistics['issue_floor_cycles']+=max(rows,limit)*slots*(cout//4)
        statistics['pw_macs']+=ih*iw*cin*cout
    require(statistics['packets']==342,'unexpected number of PW packets')
    return dict(statistics=statistics,shapes=[dict(cin=c,cout=o,ih=h,iw=w,op=op,count=n)
                         for (c,o,h,w,op),n in sorted(shapes.items())])


def core(source,n):
    """由 4 Bank 固定快照导出 8/16 Bank 计算核，保留所有其余状态和时间关系。"""
    require(sha(source)==CORE_SHA,'Unexpected PW source')
    src=source.read_text(encoding='utf-8-sig')
    log=n.bit_length()-1
    pixel_aw=14-log  # 两片奇偶像素 BRAM，容量 32768 / (2*N) 个 32 位字
    weight_aw=13-log
    last=4+log       # 乘积校正后的第 5 拍进入归约树，log2(N) 级后输出
    def sub(a,b,count=1):
        nonlocal src
        require(src.count(a)==count,'unexpected source: '+a)
        src=src.replace(a,b)
    upper=16*n
    sub('reg [31:0] dotacc[0:31],pp[0:63];','reg [31:0] dotacc[0:31];\n'+
        ''.join(' reg [31:0] psum%d[0:%d];\n'%(i,(upper>>i)-1) for i in range(log-1)))
    sub('wire [127:0] pix,wts,pix_upper;',f'wire [{32*n-1}:0] pix,wts,pix_upper;')
    sub('reg v5,v6;', 'reg '+','.join('v%d'%i for i in range(5,last+1))+';')
    sub('reg [2:0] g5,g6;', 'reg [2:0] '+','.join('g%d'%i for i in range(5,last+1))+';')
    sub('wire [10:0] nw=cin>>2;',f'''// V21 B{n}。卷积矩阵按输入通道分散存入 {n} 个分区。每拍取 {n} 个输入通道，
 // 每分区的 16 个 mac2 同时处理两组各 4 像素，输出 4 个通道，极限 {32*n} 次乘加/拍。
 // 有效通道不满一组时向上取整。每一输出组的末行单独对齐，DDR 参数无需补齐。
 wire [10:0] nw=(cin+16'd{n-1})>>{log};
 reg [10:0] load_filter_base;
 always @(posedge clk) begin
   if(!resetn || soft_reset || state!=DOT) load_filter_base<=0;
   else if(load_fire && group_last) load_filter_base<=load_filter_base+nw;
 end''')
    sub('reg [1:0] bank;',f'reg [{log-1}:0] bank;')
    sub('wire [31:0] part9[0:127];',f'wire [31:0] part9[0:{upper*2-1}];')
    sub('for(b=0;b<4;b=b+1)begin:bank4',f'for(b=0;b<{n};b=b+1)begin:bank{n}')
    sub('reg [12:0] pixel_addr;',f'reg [{pixel_aw}:0] pixel_addr;')
    sub('reg [10:0] filter_addr;',f'reg [{weight_aw-1}:0] filter_addr;')
    sub("filter_we<=load_fire&&(load_idx[1:0]==b || (take_two && (load_idx[1:0]+2'd1)==b));",
        f"filter_we<=load_fire&&(group_word[{log-1}:0]==b || (take_two && (group_word[{log-1}:0]+{log}'d1)==b));")
    sub("filter_addr<=load_idx[12:2];",f"filter_addr<=load_filter_base+(group_word>>{log});")
    sub('wire [31:0] even_word,odd_word;',f'''// 由 ci9 和 cin 求当前分区是否有真实数据。掩码与 BRAM 输出一起延迟一拍。
  // 例如 cin=24 且 N=16 时，最后一组的分区 8..15 均送零，防止旧激活污染新的点积。
  // 乘数与被乘数同时清零，仿真中未初始化的存储内容也不参与算术。
  wire [31:0] even_word,odd_word,filter_out;
  reg lane_ok;
  always @(posedge clk) if(rd9)
    lane_ok<=(ci9!=nw-1 || cin[{log-1}:0]==0 || b<cin[{log-1}:0]);''')
    sub('v6_store #(.AW(12)) pixels',f'v6_store #(.AW({pixel_aw})) pixels',2)
    sub('pixel_addr[12:1]',f'pixel_addr[{pixel_aw}:1]',2)
    sub('rd9,rdpos[12:1]',f'rd9,rdpos[{pixel_aw}:1]',2)
    sub('assign pix[32*b+:32]=odd_read ? odd_word : even_word;',
        "assign pix[32*b+:32]=lane_ok ? (odd_read ? odd_word : even_word) : 32'd0;")
    sub('assign pix_upper[32*b+:32]=odd_word;',
        "assign pix_upper[32*b+:32]=lane_ok ? odd_word : 32'd0;\n  assign wts[32*b+:32]=lane_ok ? filter_out : 32'd0;")
    sub('v6_store #(.AW(11)) filters',f'v6_store #(.AW({weight_aw})) filters')
    sub('rd9,wtpos,wts[32*b+:32]',f'rd9,wtpos[{weight_aw-1}:0],filter_out')
    sub('sum1(part9[64+16*b+t])',f'sum1(part9[{upper}+16*b+t])')
    sub('if(bank==3)bankbase<=bankbase+area;',f'if(bank=={n-1})bankbase<=bankbase+area;')
    sub('v5<=0;v6<=0;',''.join('v%d<=0;'%i for i in range(5,last+1)))
    # 每级寄存器只做一次两个分区的加法，截断仍与 32 位原树一致。
    # 两个空间位置组保留各自的 16 路结果，在最后一级合成 32 字移位输出。
    begin=src.index('   // RAM N, operand latch')
    end=src.index('   end else begin\n    emit9<=emit9>>1;',begin)
    tree='''   // n 发地址，n+1 锁存有符号操作数，n+2 拼接，n+3 乘法，n+4 借位校正，
   // n+5 完成各通道局部累加；随后每拍将分区数减半。valid 与组号必须等长延迟。
   end9<=rd9&&ci9==nw-1;g0<=grp;
   v1<=end9;g1<=g0;v2<=v1;g2<=g1;
   v3<=v2;g3<=g2;v4<=v3;g4<=g3;
'''
    for i in range(5,last+1):
        tree+=f'   v{i}<=v{i-1};g{i}<=g{i-1};\n'
    for j in range(log):
        count=upper>>(j+1)
        old='part9' if j==0 else 'psum%d'%(j-1)
        new='dotacc' if j+1==log else 'psum%d'%j
        tree+=f'''   if(v{5+j})begin
    for(z9=0;z9<{count};z9=z9+1)begin
     {new}[z9]<={old}[z9]+{old}[z9+{count}];
     {new}[z9+{count}]<={old}[z9+{2*count}]+{old}[z9+{3*count}];
    end
'''
        if j+1<log: tree+='   end\n'
    tree+=f"    emit9<=paired?8'hff:8'h0f;go9<=g{last};\n"
    src=src[:begin]+tree+src[end:]
    sub('g6 becomes go9',f'g{last} becomes go9')
    sub("bias_next=(state==DOT)?{g6,2'b00}",f"bias_next=(state==DOT)?{{g{last},2'b00}}")
    sub('if(state!=DOT || v6)','if(state!=DOT || v%d)'%last)
    return src.encode('utf-8')


def generate(v20,banks,out):
    require(not out.exists(),'use a new directory')
    report=check_model(v20,banks)
    src=U/'rtl'
    core_data=core(src/'cnn_axis_wrapper.v',banks)
    control=(src/'v18_control.v').read_text(encoding='utf-8')
    require(control.count("32'h0021_7113")==1,'unexpected base ID')
    code=CODES[banks]
    control=control.replace("32'h0021_7113","32'h0021_"+code)
    dest=out/'rtl'
    dest.mkdir(parents=True)
    for f in sorted(src.glob('*.v')):
        if f.name=='cnn_axis_wrapper.v':
            (dest/f.name).write_bytes(core_data)
        elif f.name=='v18_control.v':
            (dest/f.name).write_bytes(control.encode())
        else:
            shutil.copyfile(f,dest/f.name)
    report.update(parent='u1344',register_id='0x0021'+code,banks=banks,
                  dual_mac_count=banks*16,pw_peak_mac_per_cycle=banks*32,
                  rtl_sha256={f.name:sha(f) for f in sorted(dest.glob('*.v'))})
    (out/'stats.json').write_bytes((json.dumps(report,indent=2)+'\n').encode())
    print('B%d'%banks,report['statistics'])


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--v20',type=Path,required=True)
    p.add_argument('--banks',type=int,choices=tuple(CODES),required=True)
    p.add_argument('--out',type=Path,required=True)
    a=p.parse_args()
    generate(a.v20,a.banks,a.out)
