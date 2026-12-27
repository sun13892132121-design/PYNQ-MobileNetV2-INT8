"""用归档的 256 拍 XSim 记录生成反压逐拍图。仅依赖 Python 3.9+ 标准库。"""
from argparse import ArgumentParser
from hashlib import sha256
from pathlib import Path
import csv
import json
import re

HERE=Path(__file__).resolve().parents[1]/'results'
ROOT=HERE.parents[1]
FIELDS='cycle packet pw pw_push pw_pop rd9 dw dw_push dw_pop step valid ready'.split()
PROFILES=('p16_125','d16_150','s16_150','w16_150')


def require(ok,msg):
    if not ok:
        raise ValueError(msg)


def series(meta):
    tag=meta['profile']
    family=tag.split('_')[0]
    folder=tag+('_stream' if tag=='p16_125' else '_duplex')
    require(meta['folder']==folder and meta['trace']==folder+'_trace.csv',tag+' path')
    p=HERE/folder
    result=json.loads((p/'result.json').read_bytes())
    require(result['profile']==tag and result['passed'],tag+' incomplete')
    raw=(p/'tb_stream.log').read_bytes()
    test=result['tests']['tb_stream']
    require(sha256(raw).hexdigest()==test['log_sha256'] and test['verdict'].encode() in raw,tag+' log')
    source=ROOT/'08_V21_RTL'/'tuned'/family/'rtl'/'cnn_axis_wrapper.v'
    require(sha256(source.read_bytes()).hexdigest()==result['source_sha256'][source.name],tag+' source')
    lines=source.read_text('utf8').splitlines()
    anchors={}
    for name,pattern in [('dw','wire d_take='),('pw','wire room='),('issue','wire rd9=')]:
        anchors[name]=next(i+1 for i,x in enumerate(lines) if pattern in x)
    require('d_used<36' in lines[anchors['dw']-1] and 'used<28' in lines[anchors['pw']-1],tag+' watermark')
    with (HERE/meta['trace']).open(encoding='utf-8',newline='') as inp:
        records=list(csv.DictReader(inp))
    expected=[dict(re.findall(r'(\w+)=(\d+)',l)) for l in raw.decode('utf8','ignore').splitlines()
              if l.startswith('TRACE ')]
    require(records==expected and len(records)==256,tag+' trace mismatch')
    rows=[{k:int(s[k]) for k in FIELDS} for s in records]
    for i,r in enumerate(rows):
        require(r['packet']==36 and r['cycle']==rows[0]['cycle']+i,tag+' timeline')
        require(all(r[k] in (0,1) for k in FIELDS if k not in ('cycle','packet','pw','dw')),tag+' logic level')
        require(r['dw_pop']==r['valid']*r['ready'] and r['valid']==int(r['dw']>0),tag+' handshake')
        require(r['dw']<36 or not(r['step'] or r['pw_pop']),tag+' DW guard')
        require(r['pw']<28 or not r['rd9'],tag+' PW guard')
        for q in ['pw','dw']:
            n=r[q]+r[q+'_push']-r[q+'_pop']
            require(0<=r[q]<=meta[q+'_peak']<64 and 0<=n<64,tag+' occupancy')
            if i+1<len(rows):
                require(n==rows[i+1][q],tag+' queue identity')
    marks=[0,next(i for i,r in enumerate(rows) if r['pw']>=28 and r['pw_push']),
           next(i for i,r in enumerate(rows) if r['dw_pop']),
           next(i for i,r in enumerate(rows) if r['step']),
           next(i for i,r in enumerate(rows) if r['dw_push'] and r['dw_pop'])]
    require(rows[0]['dw']>=36 and marks==sorted(set(marks)),tag+' expected phases')
    return dict(tag=tag.upper(),folder=folder,trace=meta['trace'],peak=[meta['pw_peak'],meta['dw_peak']],
                src='../../'+source.relative_to(ROOT).as_posix(),lines=anchors,
                marks=marks,start=rows[0]['cycle'],rows=[[r[k] for k in FIELDS[2:]] for r in rows])


def generate():
    runs=json.loads((HERE/'pressure.json').read_bytes())
    selected={s['profile']:s for s in runs['core']+runs['duplex']}
    data=[series(selected[tag]) for tag in PROFILES]
    body=Path(__file__).with_name('protocol.html.in').read_text('utf8')
    require(body.count('@@TRACES@@')==1,'template')
    return body.replace('@@TRACES@@',json.dumps(data,separators=(',',':')).replace('<','\\u003c'))


if __name__=='__main__':
    ap=ArgumentParser(description=__doc__)
    ap.add_argument('--check',action='store_true')
    args=ap.parse_args()
    page=generate().encode('utf8')
    dest=HERE/'PROTOCOL.html'
    if args.check:
        require(dest.read_bytes()==page,'PROTOCOL.html is stale')
    else:
        dest.write_bytes(page)
    print('PASS V21_FIFO_SCOPE',len(PROFILES),'versions × 256 cycles,',len(page),'bytes')
