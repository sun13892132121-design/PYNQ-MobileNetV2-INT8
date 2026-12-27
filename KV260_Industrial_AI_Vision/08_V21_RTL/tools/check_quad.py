"""Trace every W16 ACT word from ROM rows through URAM to the pointwise input Banks.

No coefficients, images or simulation tools are needed. Use --check for read-only verification.
"""
import argparse
import csv
import hashlib
import json
from pathlib import Path

from audit_rom import FIELDS, TAG, decode, require, segments

ROOT = Path(__file__).resolve().parents[1]
FAMILY = ROOT/'tuned'/'w16'
STATS = ROOT/'analysis'/'quad_act.json'


def projection(p):
    """All source and target memory lines are 16 bytes. Validate both ends."""
    read = set()
    written = set()
    for kind, addr, words in segments(p):
        if not (addr&TAG):
            continue
        a = addr & ~TAG
        require(a%4==0 and 0<=a and a+4*words<=1344*1024,'address aperture')
        require(kind in ('input','write'),'local region')
        chosen = read if kind=='input' else written
        chosen.update(range(a//16, (a+4*words+15)//16))
    require(not (read & written), 'source and destination share 128-bit line '+str(p['number']))


def mapping(p, task):
    ci, pixels = task['cin'], task['pixels']
    area, used = divmod(pixels,4)
    require(not used and area%4==0, 'row ends before fourth lane')
    require(ci*area==p['line']*p['lines'], 'activation length')
    require(((ci+15)//16)*area<=2048,'per-bank capacity')
    data, seen, idx = [], {}, 0
    bank = base = offset = 0
    for kind, addr, n in segments(p):
        if kind!='input':
            continue
        require((addr&TAG) and (addr&15)==0 and n%4==0, 'misaligned W16 local command')
        a = (addr&~TAG)//4
        for delta in range(0,n,4):
            line = (a+delta)//4
            require(offset+4<=area and (base+offset)%4==0, 'crosses Bank or quadrant')
            for lane in range(4):
                virtual_word = a+delta+lane
                require(virtual_word==4*line+lane, 'URAM lane order')
                pointer = (bank, (base+offset)//4, lane)
                require(pointer not in seen, 'same BRAM slot written twice')
                seen[pointer] = virtual_word
                data.append(virtual_word)
            idx += 4
            offset += 4
            if offset==area:
                offset=0
                if bank==15:
                    base += area
                bank = (bank+1)%16
    require(idx==ci*area and not offset,'short transfer or tail')
    # Recreate the read-side addressing independently of the ACT write counters.
    for c in range(ci):
        b = c%16
        for pos in range(0,area,2):
            address = (c//16)*area + pos
            for j in (0,1):
                slot = (b, address//4, (address&2)+j)
                require(seen[slot]==data[c*area+pos+j],'dot Bank lane order')
    return dict(packet=p['number'], node=p['node'], commands=p['lines'], words=idx,
                channels=ci, words_per_plane=area, max_bank_depth=((ci+15)//16)*area,
                quad_beats=idx//4, old_pair_beats=idx//2)


def audit():
    src = FAMILY / 'rtl'
    rom = src / 'v18_plan.v'
    meta = json.loads((FAMILY/'stats.json').read_bytes())
    require(meta['rtl_sha256']=={p.name:hashlib.sha256(p.read_bytes()).hexdigest() for p in src.glob('*.v')},
            'source snapshot mismatch')
    baseline = json.loads((ROOT/'uram'/'u1344'/'schedule.json').read_bytes())['packets']
    rows = list(decode(rom))
    with (ROOT/'analysis'/'dot_shapes.csv').open(encoding='utf-8-sig') as file:
        shapes = {int(t['packet']):{k:int(v) for k,v in t.items()} for t in csv.DictReader(file)}
    require(len(shapes)==342 and len(rows)==len(baseline)==387, 'packet count')
    active = []
    for p in rows:
        i = p['number']
        q = baseline[i]
        require(all(p[k]==q[k] for k,_ in FIELDS) and p['node']==q['node'],'unexpected ROM packet')
        projection(p)
        # Same eligibility condition as the sequencer for commands to local memory.
        enabled = bool(i>=32 and p['mode']==1 and p['lines'] and (p['src'] & TAG))
        require(enabled==(q['code'] in (10,12) and p['lines']>0),'non-PW match')
        require((i in shapes)==(q['code'] in (10,12)),'unavailable pointwise shape')
        if enabled:
            active.append(mapping(p,shapes[i]))
    require(len(active)==53 and sum(x['words'] for x in active)==940544, 'ACT total')
    totals = {k:sum(x[k] for x in active) for k in ('commands','words','quad_beats','old_pair_beats')}
    return dict(rom_sha256=meta['rtl_sha256']['v18_plan.v'], schedule_packets=387, local_line_overlap_packets=0,
                active_packets=len(active), resident_packets=len(shapes)-len(active),
                max_bank_depth=max(r['max_bank_depth'] for r in active), totals=totals, jobs=active)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--check',action='store_true')
    opt = p.parse_args()
    data = audit()
    if opt.check:
        require(data==json.loads(STATS.read_bytes()), 'stale '+str(STATS))
    else:
        STATS.write_bytes((json.dumps(data,indent=2)+'\n').encode())
    print('PASS W16_QUAD', data['active_packets'],data['totals'],'max_bank_depth',data['max_bank_depth'])


if __name__=='__main__':
    main()
