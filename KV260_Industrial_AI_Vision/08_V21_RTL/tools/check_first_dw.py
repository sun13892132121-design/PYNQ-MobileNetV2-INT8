"""检查独立 DW 的第二读口、3×3 输入位置、URAM 子命令与整帧字数。无需私有权重。"""
from pathlib import Path
from hashlib import sha256
import json
import argparse

from audit_rom import ROOT, TAG, decode, require, segments
from check_write import check, CAPACITY


def geometry():
    # 先按硬件滑窗规则分两列扫描，再用独立的行列公式逐点复核卷积核读取位置。
    line1=[(-1,-1)]*65
    line2=[(-1,-1)]*65
    found=set()
    reads=0
    for y in range(130):
        history=None
        for x in range(65):
            lo=y*130+2*x
            hi=lo+1
            require(0<=lo<hi<16900 and lo%2==0 and (lo%8)!=(hi%8),'read collision')
            reads+=1
            taps=(line2[x],line1[x],(lo,hi))
            line2[x],line1[x]=line1[x],(lo,hi)
            if history and y>=2:
                for side in (0,1):
                    start=2*(x-1)+side
                    win=tuple((a+b)[side:side+3] for a,b in zip(history,taps))
                    want=tuple(tuple((y-2+r)*130+start+c for c in range(3)) for r in range(3))
                    require(win==want,(x,y,side))
                    found.add((y-2,start))
            history=taps
    require(len(found)==16384 and reads==8450,'incomplete padded DW')
    return dict(groups=8,pair_requests_per_group=reads,windows_per_group=len(found),
                total_tap_indices=len(found)*9*8)


def verify():
    prior=check()['totals']
    for tag in ('f16','s16'):
        base=ROOT/'tuned'/tag
        hashes=json.loads((base/'stats.json').read_bytes())['rtl_sha256']
        for name,digest in hashes.items():
            require(sha256((base/'rtl'/name).read_bytes()).hexdigest()==digest,'changed '+tag+' '+name)
    schedule=ROOT/'tuned/s16/rtl/v18_plan.v'
    require(schedule.read_bytes()==(ROOT/'tuned/d16/rtl/v18_plan.v').read_bytes(),'inconsistent ROM')
    dw=[p for p in decode(schedule) if p['node']=='op001']
    require([p['number'] for p in dw]==list(range(24,32)), 'DW packet index')
    writes=set()
    commands=0
    for p in dw:
        require((p['line'],p['lines'],p['mode'],p['pixels'],p['words'],p['groups'])==
                (16900,1,1,16384,16384,1),'unexpected DW dimensions')
        for role,a,n in segments(p):
            if role!='write':
                continue
            require(TAG<=a<a+n*4<=TAG+CAPACITY and a%8==n%2==0,'invalid pair command')
            commands+=1
            writes.update(range(a,a+4*n,8))
    require(commands==512 and len(writes)==65536,'incomplete DW stores')
    paired=prior['double_beats']+len(writes)
    single=prior['single_words']-2*len(writes)
    require(paired==401152 and single==359700 and paired*2+single==1162004,'total changes')
    return dict(geometry=geometry(),double_commands=prior['double_commands']+commands,
                double_packets=prior['double_packets']+8,double_beats=paired,single_beats=single,
                total_beats=paired+single,total_words=paired*2+single)


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--out',type=Path)
    a=p.parse_args()
    result=verify()
    if a.out:
        a.out.write_bytes((json.dumps(result,indent=2)+'\n').encode())
    print('PASS S16',result)
