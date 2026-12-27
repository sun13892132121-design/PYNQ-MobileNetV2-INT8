"""从实际 ROM 和层尺寸复核 D16 的双字传输协议，不需要模型权重或 Vivado。

逐页枚举 64 位写命令，比较旧版逐个 32 位字的地址和顺序，并确认不同通道面
不会在同一包里重叠。配合 tb_scatter、tb_system 检验实际数据和握手。
"""
from collections import Counter
from pathlib import Path
from hashlib import sha256
import argparse
import csv
import json

from audit_rom import ROOT, TAG, decode, require, segments

CAPACITY = 1344*1024
DIR = ROOT/'tuned'/'d16'/'rtl'
ROM = DIR/'v18_plan.v'


def double_mode(pkt, op):
    if op['kind']=='PW':
        return 'PW'
    if op['kind']=='DW' and op['node']!='op001':
        h,w=map(int,op['input'].split('x')[1:])
        n,m=map(int,op['output'].split('x')[1:])
        require((h,w) in ((n,m),(2*n,2*m)), 'unknown depthwise stride')
        if (h,w)==(n,m):
            return 'PW_DW_s1'
        return 'PW_DW_s2_single'
    return 'other_single'


def check():
    result={}
    stats=json.loads((DIR.parent/'stats.json').read_text(encoding='utf-8'))
    for name, expect in stats['rtl_sha256'].items():
        require(sha256((DIR/name).read_bytes()).hexdigest()==expect,'changed RTL '+name)
    require(ROM.read_bytes()==(ROOT/'tuned'/'a16'/'rtl'/ROM.name).read_bytes(),'changed schedule')
    with (ROOT/'analysis'/'layers.csv').open('r',encoding='utf-8-sig') as file:
        layers={r['node']:r for r in csv.DictReader(file)}
    rows=[]
    totals=Counter()
    modes={}
    for p in decode(ROM):
        i=p['number']
        kind=double_mode(p,layers[p['node']])
        twin=kind in ('PW','PW_DW_s1')
        rec=Counter(packets=1,words=p['words'])
        if twin:
            require(p['mode']==1 and p['dst'] & TAG, f'double destination {i}')
            require(all(p[k]%8==0 for k in ('dst','pixels','pitch')),f'bad width alignment {i}')
            require(p['pitch']>=p['pixels'],f'channel overlap {i}')
            require(p['words']==p['groups']*p['pixels'],f'input/output mismatch {i}')
            seen=set()
            commands=[(a-TAG,n) for role,a,n in segments(p) if role=='write']
            for a,n in commands:
                require(a%8==0 and n%2==0 and 0<=a<a+4*n<=CAPACITY,f'bad write {i}')
                for pos in range(0,n,2):
                    # 两个半字必须落在同一个 URAM 地址且顺序保持。
                    low=a+4*pos
                    slot=low>>3
                    require(slot not in seen and low==slot*8 and a+4*(pos+1)==slot*8+4,
                            f'alias or missing half {i}')
                    seen.add(slot)
            require(2*len(seen)==p['words'],f'missing write {i}')
            rec.update(double_packets=1,double_beats=len(seen),double_commands=len(commands))
            rows.append(dict(index=i,node=p['node'],kind=kind,groups=p['groups'],pixels=p['pixels'],
                             pitch=p['pitch'],local_offset=p['dst']-TAG,**rec))
        else:
            rec.update(single_words=p['words'])
        modes.setdefault(kind,Counter()).update(rec)
        totals.update(rec)
    require(totals==Counter(packets=387,words=1162004,double_packets=298,double_beats=335616,
                            double_commands=10080,single_words=490772),'unexpected workload')
    result.update(rom_sha256=stats['rtl_sha256'][ROM.name],totals=totals,groups=modes,packets=rows)
    return result


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--out',type=Path,help='输出所有 298 个双字包的描述和计数')
    args=parser.parse_args()
    result=check()
    if args.out:
        args.out.write_bytes((json.dumps(result,indent=2)+'\n').encode())
    print('PASS D16 writes',dict(result['totals']))
    for name,stats in result['groups'].items():
        print(name,dict(stats))


if __name__=='__main__':
    main()
