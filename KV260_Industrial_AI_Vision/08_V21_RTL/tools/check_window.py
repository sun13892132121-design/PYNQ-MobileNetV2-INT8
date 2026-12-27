"""验证 D16 两个 3×3 窗口在边界、跨行和反压后的空间地址。

模型使用虚拟的独一无二编号表示每个像素位置，以 0 表示填充值。
此测试只验证位置关系。数值、符号、权重、量化与 FIFO 仍由 XSim 验证。
"""
from collections import Counter
from math import isqrt
from random import Random
import argparse
import json

from check_write import check, require


def one(size, rng, totals):
    def value(y,x):
        if 0<=x<size and 0<=y<size:
            return 1+x+size*y
        return 0

    def expected(y,x):
        return tuple(tuple(value(y+j,x+i) for i in (-1,0,1)) for j in (-1,0,1))

    span=size//2+1
    line1=[(-1,-1)]*span
    line2=[(-1,-1)]*span
    previous=[(-1,-1,-1)]*3
    centers=set()
    for dy in range(size+2):
        for dx in range(span):
            # 暂停模拟未推进的时钟。在无握手时窗口和行缓冲保持原状态。
            stall = (dy==1 and dx==0) or (dy==size+1 and dx==span-1) or rng.randrange(6)==0
            while stall:
                totals['held_ticks']+=1
                stall=rng.randrange(3)==0
            pair=(value(dy-1,dx*2),value(dy-1,dx*2+1))
            bundle=(line2[dx],line1[dx],pair)
            if dy>=2 and dx!=0:
                y=dy-2
                x=(dx-1)*2
                left=tuple(previous)
                right=tuple((p[1],p[2],now[0]) for p,now in zip(previous,bundle))
                require(left==expected(y,x) and right==expected(y,x+1),f'wrong tap {size} {y} {x}')
                centers.update(((y,x),(y,x+1)))
                totals['output_positions']+=2
                totals['tap_indices']+=18
            # 仿照行缓存，先取之前的列，右侧窗口额外使用当前低半对。
            previous=[(0 if dx==0 else p[2],*now) for p,now in zip(previous,bundle)]
            line2[dx],line1[dx]=line1[dx],pair
            totals['advances']+=1
    require(len(centers)==size*size,'center coverage')
    totals['groups']+=1


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--out',type=str)
    args=p.parse_args()
    workloads=Counter()
    for entry in check()['packets']:
        if entry['kind']!='PW_DW_s1':
            continue
        size=isqrt(entry['pixels'])
        require(size*size==entry['pixels'] and size%2==0,'unexpected stride-1 packet')
        workloads[size]+=entry['groups']
    require(set(workloads)=={8,16,32,64},'unexpected image sizes')
    totals=Counter()
    rng=Random(0x00212413)
    for size,count in sorted(workloads.items()):
        for _ in range(count):
            one(size,rng,totals)
    require(totals['output_positions']==463872 and totals['tap_indices']==4174848,'incomplete window coverage')
    summary=dict(groups_by_edge=dict(sorted(workloads.items())),**totals)
    if args.out:
        with open(args.out,'wb') as f:
            f.write((json.dumps(summary,indent=2)+'\n').encode())
    print('PASS D16 window positions',summary)


if __name__=='__main__':
    main()
