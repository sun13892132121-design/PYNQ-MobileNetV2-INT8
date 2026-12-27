"""验证 P16 的双像素 DW 接力窗口。标准库即可重放，带 --v20 时核对冻结头字。

不存储真实图像或权重。给每个图像坐标分配一个不重复的正整数标签，0 代表填充值。
比较逐列滑动与双列移位产生的每一个 3×3 窗口，覆盖当前 P125 模型中全部命中分块。
"""
from collections import Counter
from pathlib import Path
from hashlib import sha256
import argparse
import json
import struct

ROOT=Path(__file__).resolve().parents[1]
PACK='350b3a9394a91904ea1c9d94e3d57d7563148123334bff83c8384bddb8542f65'
# 默认表来自模型头字段。分别是节点、Cin、Cout、分块高度、宽度、标志、输出字和重复次数。
SHAPES=[
    ('op004',16,32,32,128,11,8192,3), ('op004',16,32,31,128,9,7680,9),
    ('op004',16,32,7,128,9,1536,3), ('op011',24,32,64,64,11,8192,4),
    ('op011',24,16,64,64,11,4096,1), ('op022',32,32,32,32,11,2048,6),
    ('op048',96,32,16,16,11,512,18)]


def check(ok,detail):
    if not ok:
        raise ValueError(detail)


def confirm(v20):
    params=(v20/'deployment/p125/parameters.bin').read_bytes()
    check(sha256(params).hexdigest()==PACK,'Unexpected parameter file')
    plan=json.loads((ROOT/'uram/u1344/schedule.json').read_bytes())
    observed=Counter()
    for p in plan['packets']:
        if p['code']==12:
            h=struct.unpack_from('<16I',params,p['const']-plan['parameter_offset'])
            if h[13]&1:
                observed[(p['node'],*h[4:8],h[13],p['words'])]+=1
    check(observed==Counter({s[:-1]:s[-1] for s in SHAPES}),'Unexpected stride 2 workload')


def replay(ih,iw,flags):
    top=(flags>>1)&1
    bottom=(flags>>2)&1
    rows=ih+top+bottom
    check(rows%2==1 and iw%4==0,'Unexpected shape')
    def label(y,x):
        return 1+(y-top)*iw+x if top<=y<top+ih and 0<=x<iw else 0
    # 用非零哨兵初始化缓存。首两行及新行第一列必须自行隔离过期值。
    pair0=[(-1,-1)]*(iw//2)
    pair1=[(-2,-2)]*(iw//2)
    windows=0
    for y in range(rows):
        last=[0,0,0]
        for k in range(iw//2):
            cur=(label(y,2*k),label(y,2*k+1))
            triplet=(pair1[k],pair0[k],cur)
            candidate=tuple(v for i,pair in enumerate(triplet) for v in (last[i],*pair))
            last=[pair[1] for pair in triplet]
            pair1[k],pair0[k]=pair0[k],cur
            if y>=2 and not y%2:
                expected=tuple(label(v,u) for v in (y-2,y-1,y)
                               for u in (2*k-1,2*k,2*k+1))
                check(candidate==expected,(ih,iw,flags,y,k,candidate,expected))
                windows+=1
    return windows


def run():
    count=Counter()
    for node,cin,cout,ih,iw,flags,words,repeat in SHAPES:
        check(iw%4==0 and cout%4==0,node)
        windows=replay(ih,iw,flags)
        check(windows*cout//4==words,node+' output words')
        groups=repeat*cout//4
        area=ih*iw//4
        positions=8 if area%2==0 else 4
        launches=groups*ih*iw//positions
        channel_rows=(cin+15)//16
        count['packet_count']+=repeat
        count['output_words']+=words*repeat
        count['scalar_input_pixels_per_four_channels']+=ih*iw*groups
        count['pw_issue_floor_b16']+=launches*max(positions,channel_rows)
        count['pw_issue_floor_p16']+=launches*max(positions//2,channel_rows)
    # 仅代表 PW 发射节拍下界。与 DW 重叠部分、窗口填充、总线等待均由 RTL 单独测量。
    print('PASS V21_TWIN',dict(count))


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--v20',type=Path)
    args=parser.parse_args()
    if args.v20:
        confirm(args.v20)
    run()
