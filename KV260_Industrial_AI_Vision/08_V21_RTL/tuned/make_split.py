"""由 W16 派生 T16。把首层的行填充与残差块的分区置换并行求值。

一致性检查覆盖全部 15 位逻辑地址，包括程序不会选择的行尾位置。
只修改卷积核内部连线、输入存储的地址选择和硬件版本号。
"""
from argparse import ArgumentParser
from hashlib import sha256
from pathlib import Path
import json

RTL = Path(__file__).resolve().parents[1]
PARENT = RTL/'tuned/w16'
PARENT_SHA='18f4918768a1cafdf962c1ac07d1625816fc1577e72aac97be7147133086f80c'


def digest(x):
    return sha256(x).hexdigest()


def require(value,error):
    if not value:
        raise ValueError(error)


def proof():
    # 首层使用旧 257 -> 258 行映射，其他算子保留线性地址。
    def pad(n):
        return (n+n//257) & 0x7fff
    def fast(n):
        high=n>>8
        return (n+high-int((n & 255)<high)) & 0x7fff
    checks=0
    for n in range(32768):
        # stem 要求 opcode=11，置换要求 opcode=2，实际运行时不可能同时为真。
        for stem,swap in ((False,False),(False,True),(True,False)):
            remap=n^(4 if swap else 0)
            for high in (0,1):
                old=pad(remap|high) if stem else remap|high
                new=fast(n|high) if stem else (n|high)^(4 if swap else 0)
                require(old==new,'address mismatch')
                checks+=1
    require(checks==196608,'address coverage')
    return checks


def change(src,old,new):
    require(src.count(old)==1,'source mismatch '+old[:72])
    return src.replace(old,new)


def make():
    raw=(PARENT/'stats.json').read_bytes()
    require(digest(raw)==PARENT_SHA,'unexpected W16 metadata')
    old={p.name:p.read_bytes() for p in (PARENT/'rtl').glob('*.v')}
    require({k:digest(v) for k,v in old.items()}==json.loads(raw)['rtl_sha256'],'W16 source mismatch')
    files=dict(old)
    s=old['cnn_axis_wrapper.v'].decode()
    s=change(s,""" wire [14:0] act_write_index=idx[14:0] ^
      ((swap_bank && idx>=head[13][15:0]) ? 15'd4 : 15'd0);""",
        """ // T16。是否临时翻转分区位单独送入线性通路。首层行填充只从原始索引计算。
 wire swap_write_bit=swap_bank && idx>=head[13][15:0];""")
    s=change(s,'.wa(act_write_index),.din(act_d0)', '.wa(idx[14:0]),.swap_write_bit(swap_write_bit),.din(act_d0)')
    files['cnn_axis_wrapper.v']=s.encode()
    s=old['v20_inputs.v'].decode()
    s=change(s,' input wire stem_layout,resetn,', ' input wire swap_write_bit,\n input wire stem_layout,resetn,')
    s=change(s,""" wire [14:0] plo=stem_layout ? padded(wa) : wa;
 wire [14:0] phi=stem_layout ? padded(wa1) : wa1;""",
        """ // T16。opcode=11 的首层与 opcode=2 的残差在同一个包内互斥。
 // 先并行计算行填充和普通线性地址，在进入 map_stage 之前只选择一次。
 wire [14:0] linear_lo=wa ^ (swap_write_bit ? 15'd4 : 15'd0);
 wire [14:0] linear_hi={linear_lo[14:1],1'b1};
 wire [14:0] plo=stem_layout ? padded(wa) : linear_lo;
 wire [14:0] phi=stem_layout ? padded(wa1) : linear_hi;
 // synthesis translate_off
 always @(posedge clk) if(resetn && !soft_reset && stem_layout && swap_write_bit)
   $fatal(1,"T16 incompatible address modes");
 // synthesis translate_on""")
    files['v20_inputs.v']=s.encode()
    s=change(old['v18_control.v'].decode(),'0021_0713','0021_0913')
    files['v18_control.v']=s.encode()
    changes={name for name in files if files[name]!=old[name]}
    require(changes=={'cnn_axis_wrapper.v','v20_inputs.v','v18_control.v'},'unexpected changes')
    stats=dict(tag='t16',parent='w16',id='0x00210913',nominal_mhz=100,source_w16=PARENT_SHA,banks=16,
               parallel_add=True,dual_write=True,first_dw_pair=True,quad_act=True,split_address=True,
               address_comparisons=proof(),rtl_sha256={k:digest(v) for k,v in files.items()})
    return files,stats


if __name__=='__main__':
    ap=ArgumentParser(description=__doc__)
    group=ap.add_mutually_exclusive_group(required=True)
    group.add_argument('--check',action='store_true')
    group.add_argument('--out',type=Path)
    opt=ap.parse_args()
    files,stats=make()
    if opt.check:
        loc=RTL/'tuned/t16'
        require(stats==json.loads((loc/'stats.json').read_bytes()),'metadata mismatch')
        require(files=={p.name:p.read_bytes() for p in (loc/'rtl').glob('*.v')},'snapshot mismatch')
    else:
        require(not opt.out.exists(),'choose a fresh output path')
        (opt.out/'rtl').mkdir(parents=True)
        for name,value in files.items():
            (opt.out/'rtl'/name).write_bytes(value)
        (opt.out/'stats.json').write_bytes((json.dumps(stats,indent=2)+'\n').encode())
    print('PASS T16',stats['address_comparisons'],'address checks',len(files),'Verilog files')
