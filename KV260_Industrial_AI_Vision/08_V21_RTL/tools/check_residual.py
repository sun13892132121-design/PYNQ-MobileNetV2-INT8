"""穷举 A16 合法的等长残差块，验证分区置换不越界且任意并行读都不冲突。
只使用公开索引与 RAM 的几何信息。真实量化系数触发条件另由 RTL 与整帧试验确认。
"""
import argparse
import csv
import json
from pathlib import Path

import numpy as np

ROOT=Path(__file__).resolve().parents[1]/'analysis'


def records(name):
    with (ROOT/name).open(encoding='utf-8-sig',newline='') as f:
        return list(csv.DictReader(f))


def prove():
    ptr=np.arange(16384,dtype=np.int32)
    all_indices=0
    for n in range(8,16385,8):
        a=ptr[:n]
        b=a+n
        mapped=b^4
        # 变换可逆，且 B 仍完全位于自己的区间内，因此既不会覆写 A，也不会与另一个 B 字冲突。
        # bit 2 是 8 分区编号的最高位。只翻转这个位不影响 32 位对的低高次序。
        if int(np.min(mapped))<n or int(np.max(mapped))>=n+n:
            raise ValueError(f'B exceeds region at {n}')
        if not np.array_equal(mapped^4,b) or np.any((mapped&7)==(a&7)):
            raise ValueError(f'Non-bijective mapping or conflicting bank at {n}')
        if np.any(mapped[0::2]&1) or not np.array_equal(mapped[0::2]+1,mapped[1::2]):
            raise ValueError(f'Pair alignment lost at {n}')
        all_indices+=n
    layers={r['node'] for r in records('layers.csv') if r['kind']=='Add'}
    packets=[]
    for row in records('rom_transactions.csv'):
        if row['tag']!='u1344' or row['node'] not in layers:
            continue
        n=int(row['line'])
        if n%8 or n<8 or n>16384 or int(row['lines'])!=2 or int(row['words'])!=n:
            raise ValueError('Unmatched activation layout in '+str(row['number']))
        packets.append(dict(packet=int(row['number']),op=row['node'],words_per_branch=n))
    if len(layers)!=10 or len(packets)!=11 or {r['op'] for r in packets}!=layers:
        raise ValueError('Missing expected residual packets')
    return dict(scope='static address check only, no timing or board claims',
                aligned_lengths=2048,unmodified_unaligned_lengths=14336,
                index_pairs_checked=all_indices,collisions=0,misaligned_pairs=0,
                total_add_output_words=sum(r['words_per_branch'] for r in packets),
                schedule=packets,passed=True)


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--out', type=Path)
    args=parser.parse_args()
    evidence=prove()
    if args.out:
        args.out.parent.mkdir(exist_ok=True,parents=True)
        args.out.write_bytes((json.dumps(evidence,indent=2)+'\n').encode())
    print('PASS A16_LAYOUT', evidence['index_pairs_checked'], 'positions',evidence['total_add_output_words'], 'Add words')
