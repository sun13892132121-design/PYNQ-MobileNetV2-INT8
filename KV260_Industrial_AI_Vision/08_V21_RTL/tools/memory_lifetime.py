"""用三个版本的调度 ROM、内存区间与整帧 XSim 记录，重建中间特征图的真实读写。"""
from argparse import ArgumentParser
from collections import Counter, defaultdict
from hashlib import sha256
from pathlib import Path
import csv
import json

from audit_rom import TAG, decode, segments, require, ROOT, SIM

OUT=ROOT/'docs'/'V21_缓存复用.html'
TEMPLATE=Path(__file__).with_name('memory_lifetime.html.in')
PROFILES={'h100':128,'u768':768,'u1344':1344}


def load_json(path):
    return json.loads(path.read_bytes())


def read_csv(path):
    with path.open(encoding='utf-8-sig') as source:
        return list(csv.DictReader(source))


def digest(path):
    return sha256(path.read_bytes()).hexdigest()


def layout(tag):
    # H100 沿用原始地址。U768/U1344 的 schedule.json 同时记录原始与新地址。
    first=tag=='h100'
    plan=ROOT if first else ROOT/'uram'/tag
    rom=plan/'rtl'/'v18_plan.v'
    sched=load_json(ROOT/'uram'/('u1344' if first else tag)/'schedule.json')
    run=SIM/(tag+'_system')
    result=load_json(run/'result.json')
    frame=result['tests']['frame']
    require(result['passed'] and frame['node_count']==48,tag+' simulation')
    require(digest(rom)==result['source_sha256']['v18_plan.v'],tag+' simulation ROM')
    require(digest(run/'frame.log')==frame['log_sha256'],tag+' frame log')
    require(digest(run/'node_deltas.csv')==frame['node_deltas_sha256'],tag+' node deltas')
    sim=read_csv(run/'node_deltas.csv')
    capacity=PROFILES[tag]*1024
    buffers=[]
    key='addr' if first else 'new_addr'
    packets=defaultdict(list)
    for p in decode(rom):
        packets[p['node']].append(p)
    names=list(packets)
    require(names==[b['node'] for b in sched['buffers']] and len(names)==len(sim)==48,tag+' physical outputs')
    layers=defaultdict(list)
    for l in read_csv(ROOT/'analysis'/'layers.csv'):
        layers[l['materialized_by']].append(l)
    for j,b in enumerate(sched['buffers']):
        name=names[j]
        a=b[key]
        local=a>=TAG
        limit=capacity if local else (8<<20)
        base=a&(TAG-1)
        require(base%64==0 and b['size']>0 and base+b['size']<=limit,name+' address range')
        # first/last 沿用编译器的 0..48 时间编号。首层零边框跨帧保留。
        # 图中滑块则只遍历产生实际输出的 48 个物化节点。
        seq=layers[name]
        require(seq[-1]['node']==name,'output layer '+name)
        q=dict(node=name,first=b['first'],last=b['last'],guard=b['end_including_guard'],
               local=local,offset=base,size=b['size'],layers=[x['node'] for x in seq],
               op=' → '.join(x['kind'] for x in seq),shape=seq[-1]['output'],reads=[],reuse=[])
        for old in buffers:
            if local!=old['local']:
                continue
            overlap=min(old['offset']+old['size'],base+b['size'])-max(base,old['offset'])
            if overlap>0:
                require(old['guard']<b['first'],tag+' live alias '+name+' '+old['node'])
                q['reuse'].append([old['node'],overlap])
        buffers.append(q)
    for j,q in enumerate(buffers):
        name=q['node']
        records=packets[name]
        traffic=Counter()
        from_buffers=Counter()
        owned=bytearray(q['size'])
        for p in records:
            for kind,raw,words in segments(p):
                local=raw>=TAG
                offset=raw&(TAG-1)
                count=4*words
                traffic['local' if local else 'external']+=count
                if kind=='write':
                    traffic['store']+=count
                    i=offset-q['offset']
                    require(local==q['local'] and 0<=i<i+count<=q['size'],tag+' scatter '+name)
                    require(1 not in owned[i:i+count],tag+' double write '+name)
                    owned[i:i+count]=bytes([1])*count
                elif kind=='input':
                    traffic['fetch']+=count
                    if name=='op000':
                        require(not local and offset+count<=0x41000,tag+' input range')
                        from_buffers['image']+=count
                    else:
                        source=[b for b in buffers[:j] if b['local']==local and b['last']>=q['first'] and
                                b['offset']<=offset and offset+count<=b['offset']+b['size']]
                        require(len(source)==1,(tag,name,'owner',offset,count))
                        from_buffers[source[0]['node']]+=count
                        if name not in source[0]['reads']:
                            source[0]['reads'].append(name)
                else:
                    require(not local,tag+' header address')
                    traffic['params']+=count
        if name=='op000':
            row=bytes(4)+bytes([1])*512+bytes(4)
            require(owned==(bytes(520)+128*row+bytes(520))*8,tag+' preserved border')
        else:
            require(0 not in owned,tag+' incomplete write '+name)
        delta={k:int(v) for k,v in sim[j].items()}
        require(delta['index']==j and delta['packets']==len(records),tag+' packet count '+name)
        require(delta['tx']*4==traffic['fetch']+traffic['params'] and delta['rx']*4==traffic['store'],
                tag+' internal data '+name)
        require((delta['read_words']+delta['write_words'])*4==traffic['external'],tag+' DDR '+name)
        require(4*delta['write_words']==(0 if q['local'] else traffic['store']),tag+' DDR write '+name)
        q.update(begin=records[0]['number'],end=records[-1]['number'],packets=len(records),
                 read=delta['read_words']*4,write=delta['write_words']*4,
                 transfer=traffic['store'],setup=traffic['params'],sources=from_buffers,
                 localBytes=traffic['local'],cycles=delta['cycles'])
    totals=frame['counters']
    read=sum(b['read'] for b in buffers)
    write=sum(b['write'] for b in buffers)
    inside=sum(b['localBytes'] for b in buffers)
    require((read,write)==(totals['read_words']*4,totals['write_words']*4),tag+' frame DDR')
    require(read+write+inside==12492220,tag+' data conservation')
    for b in buffers:
        b['active']=[j for j,item in enumerate(buffers) if item['first']<=b['first']<=item['guard']]
        b['live']=sum(buffers[j]['size'] for j in b['active'] if buffers[j]['local'])
        if b['node']!='op064':
            require(b['reads'] and buffers[names.index(b['reads'][-1])]['first']==b['last'],tag+' last reader '+b['node'])
    high=max(b['size']+b['offset'] for b in buffers if b['local'])
    require(high==max(b['live'] for b in buffers),tag+' high water')
    return dict(tag=tag,buffers=buffers,capacity=capacity,high=high,read=read,write=write,
                inside=inside,cycles=totals['cycles'],source=digest(rom),
                plan='../'+rom.relative_to(ROOT).as_posix())


def data():
    profiles=[layout(tag) for tag in PROFILES]
    for j in range(48):
        rows=[p['buffers'][j] for p in profiles]
        for key in ('node','size','layers','shape','begin','end','transfer','setup','sources','reads'):
            require(all(r[key]==rows[0][key] for r in rows),'different graph '+key)
    return profiles


def main():
    parser=ArgumentParser(description=__doc__)
    parser.add_argument('--check',action='store_true')
    opt=parser.parse_args()
    profiles=data()
    raw=json.dumps(profiles,ensure_ascii=False,separators=(',',':')).replace('<',r'\u003c')
    template=TEMPLATE.read_text('utf-8')
    require(template.count('@@MEMORY@@')==1,'missing data slot')
    html=template.replace('@@MEMORY@@',raw).encode('utf-8')
    if opt.check:
        require(OUT.read_bytes()==html,'stale memory timeline')
    else:
        OUT.write_bytes(html)
    print('PASS V21_MEMORY_LIFETIME',len(profiles),'layouts, 3 × 387 packets, 3 × 48 nodes,',len(html),'bytes')


if __name__=='__main__':
    main()
