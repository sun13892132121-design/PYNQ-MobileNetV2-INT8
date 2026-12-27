"""逐纳秒核对 S7 的顺序等待和连续超限，合并时不拼接不同轮次或模式。"""
from dataclasses import dataclass
from collections import Counter
from pathlib import Path
from itertools import groupby
import csv
import hashlib
import study as s

HERE=s.HERE
BUDGET=s.EIGHT
PERIOD=1_000_000_000 // s.HZ
P=s.PLANS
STAGES=['gate','wake_to_offer','compute_span','publish','held','dispatch','call','post']
NAMES=['窗口等待','允许至开放','条带跨度','结束至就绪','顺序等待','调用准备','主机调用','后处理至回调']
check=s.check


@dataclass(frozen=True)
class Frame:
    pos:int
    index:int
    size:int
    span:tuple
    origin:int
    received:int
    released:int
    gate_parent:int
    parent:int
    anchor:int
    depth:int

    @property
    def latency(self):
        return self.received-self.origin

    @property
    def late(self):
        return self.latency>BUDGET

    @property
    def large(self):
        return self.size>220000

    @property
    def blocked(self):
        return self.span[0]+self.span[4]

    @property
    def inheritance(self):
        return 'ordered' if self.span[4] else 'window' if self.span[0] else 'none'


def spans(flags):
    """将严格超限的位置并成半开区间，保留首尾。"""
    return [(a[0],a[-1]+1) for late,g in groupby(range(len(flags)),flags.__getitem__)
            if late for a in (list(g),)]


def frame(r,points,detail,plan):
    i=len(points)
    position=i+1
    stamps=('origin','window','permit','offer','kernel_end','ready','call_start',
            'call_end','end','released')
    origin,window,permit,offer,done,ready,call,end,receive,release=(
        int(r[k+'_ns']) for k in stamps)
    epoch=int(r['epoch_ns'])
    lead=int(r['max_lead'])
    max_ahead=min(11,(int(r['payload_bytes'])+219999)//220000)
    gate_index=i-1-lead
    back=points[-1].released if i else epoch
    check(lead==max_ahead and int(r['index'])==i,'窗口或位置')
    check(origin==epoch+PERIOD*i and (not i or origin-points[-1].origin==PERIOD),'节拍')
    check(window==(points[gate_index].released if gate_index>=0 else epoch)
         and permit==max(origin,window),'提前量失配')
    held=max(0,back-ready)
    span=(permit-origin,offer-permit,done-offer,ready-done,
          held,call-max(ready,back),end-call,receive-end)
    check(min(span)>=0 and release>=receive and sum(span)==receive-origin,'响应分解失配')
    check(detail[2]==position and detail[6]==int(r['payload_bytes']),'帧位置或尺寸')
    ref=detail[7+P.index(plan)][:6]
    check([span[0]+span[1],span[2],span[3],span[4]+span[5],span[6],span[7]]==ref,
          '原六段不一致')
    for k,exact in [('source_backlog',span[0]),('ordered_hold',held),('dispatch',span[5]),
                    ('downstream',release-receive),('origin_to_callback',receive-origin)]:
        check(round(float(r[k+'_ms'])*1.e6)==exact,'已记录字段不一致 '+k)
    # 回调依赖输入就绪和上一张归还中较晚者。相等时记作已就绪，不额外计等待。
    gate_parent=gate_index+1 if permit>origin else 0
    parent=i if held else gate_parent
    anchor=points[parent-1].anchor if parent else position
    depth=points[parent-1].depth+1 if parent else 0
    check(0<=parent<position and 1<=anchor<=position,'非因果依赖')
    check((origin+span[0]+sum(span[1:4])==ready and
           max(back,ready)+sum(span[5:])==receive),'回调重放失配')
    if parent:
        increment=sum(span[5:]) if held else sum(span[1:])
        ancestor=points[parent-1]
        check(receive==ancestor.released+increment,'归还至回调不闭合')
        check(receive-origin==ancestor.latency+ancestor.released-ancestor.received+
              increment-PERIOD*(position-parent),'时限余量不闭合')
    return Frame(position,detail[3],detail[6],span,origin,receive,release,
                 gate_parent,parent,anchor,depth)


def run(info,values,plan):
    stamp=info['stats'][plan]
    path=(HERE/stamp['table']).resolve()
    check(path==(s.SOURCES/info['run']/(plan+'_250_'+str(info['trial']))/'frames.csv').resolve(),
          '来源路径')
    check(hashlib.sha256(path.read_bytes()).hexdigest()==stamp['sha256'],'原始文件摘要')
    points=[]
    with path.open(encoding='utf-8-sig') as f:
        for i,r in enumerate(csv.DictReader(f)):
            points.append(frame(r,points,values[i],plan))
    check(len(points)==len(values)==1760,'总帧数')
    check([x.pos for x in points if x.late]==stamp['data']['full']['late_index'],'超限位置')
    return points


def walk(q,index):
    route=[]
    while True:
        f=q[index]
        route.append(f.pos)
        if not f.parent:break
        check(0<f.parent<=index,'回溯环')
        index=f.parent-1
    check(route[-1]==q[route[0]-1].anchor and len(route)==q[route[0]-1].depth+1,'依赖沿链核对')
    return route[::-1]


def serialize(r,peer,tag,seq):
    check((r.pos,r.size,r.index)==(peer.pos,peer.size,peer.index),'对照顺序')
    ended_wait=r.latency-r.blocked
    values=dict(**tag,position=r.pos,image_id=r.index,bytes=r.size,
                response_us=r.latency/1000,peer_us=peer.latency/1000,late=int(r.late),
                excess_us=max(0,r.latency-BUDGET)/1000,
                **{k+'_us':v/1000 for k,v in zip(STAGES,r.span)},
                blocked_us=r.blocked/1000,remaining_us=ended_wait/1000,
                gate_parent=r.gate_parent,parent_type=r.inheritance,parent=r.parent,
                anchor=r.anchor,links=r.depth,path=' > '.join(map(str,seq)))
    return values


def split(points,peer,info,plan):
    groups=[]
    detail=[]
    y=spans([p.late for p in points])
    for number,(i,j) in enumerate(y,1):
        region=points[i:j]
        top=max(region,key=lambda x:x.latency)
        first=points[i]
        partner=peer[i:j]
        inputs=[p.large for p in region]
        sums=[p.latency-BUDGET for p in region]
        tag=dict(group=info['group'],trial=info['trial'],order=info['modes'],seed=info['seed'],
                 mode=plan,episode=number)
        hold=sum(p.latency-p.span[4]<=BUDGET for p in region)
        gate=sum(p.latency-p.blocked<=BUDGET for p in region)
        check(0<=hold<=gate<=j-i,'等待与超限量')
        groups.append(dict(**tag,first=first.pos,last=points[j-1].pos,n=j-i,
                 starts_large=int(first.large),large=sum(inputs),
                 peer_late=sum(p.late for p in partner),
                 first_us=first.latency/1000,peak_us=top.latency/1000,
                 peer_peak_us=max(p.latency for p in partner)/1000,
                 peak_frame=top.pos,peak_id=top.index,peak_bytes=top.size,peak_anchor=top.anchor,
                 held_covers=hold,both_waits_cover=gate,
                 ordered=sum(bool(p.span[4]) for p in region),
                 source_gate=sum(bool(p.span[0]) for p in region),
                 anchors=len({p.anchor for p in region}),sum_excess_us=sum(sums)/1000,
                 prior_us=points[i-1].latency/1000 if i else None,
                 next_us=points[j].latency/1000 if j<len(points) else None,
                 next_position=j+1 if j<len(points) else None,
                 span_us=(points[j-1].received-first.received)/1000,
                 elapsed_to_next_us=(points[j].received-first.received)/1000 if j<len(points) else None,
                 raw=info['stats'][plan]['table']))
        # 同轮前后各保留两个相邻位置，必要时向前延至等待链首。不同区间的邻域可能相交。
        lo=max(0,min(i-2,min(p.anchor-1 for p in region)))
        hi=min(len(points),j+2)
        for k in range(lo,hi):
            line=serialize(points[k],peer[k],tag,walk(points,k))
            line['context']='before' if k<i else 'after' if k>=j else 'within'
            detail.append(line)
    check(sum(r['n'] for r in groups)==sum(x.late for x in points),'区间漏计')
    return groups,detail


def collect():
    names=['s7_full'+str(i) for i in range(1,4) if (HERE/'audit'/('s7_full'+str(i)+'.json')).is_file()]
    check(names==['s7_full'+str(i+1) for i in range(len(names))] and names,'非连续组号')
    state,values=s.summarize(names,*s.reference())
    audited=s.read(HERE/'audit/study.json')
    check(state=={k:v for k,v in audited.items() if k!='title'},'先运行同目录 study.py 更新逐轮统计')
    summary=[]
    around=[]
    hashes={}
    for k,c in enumerate(state['series']):
        part=values[k*1760:(k+1)*1760]
        check(len(part)==1760 and all(x[:2]==[c['group'],c['trial']] for x in part),'组轮不符')
        tables={p:run(c,part,p) for p in P}
        for mode in P:
            a,b=split(tables[mode],tables[P[1-P.index(mode)]],c,mode)
            summary.extend(a)
            around.extend(b)
            hashes[c['stats'][mode]['table']]=c['stats'][mode]['sha256']
    totals={}
    for mode in P:
        groups=[u for u in summary if u['mode']==mode]
        detail=[u for u in around if u['mode']==mode and u['context']=='within']
        n=state['summary']['total']['stats'][mode]['full']['late']
        check(len(detail)==sum(u['n'] for u in groups)==n,'区间内外分离')
        check(len({(u['group'],u['trial'],u['position']) for u in detail})==n,'区间交叉')
        check(sum(u['peer_late'] for u in groups)==state['summary']['total']['paired']['full']['counts']['both_late'],'配对超限')
        rows=Counter(u['image_id'] for u in detail)
        totals[mode]=dict(n=n,episodes=len(groups),single=sum(u['n']==1 for u in groups),
             max_len=max((u['n'] for u in groups),default=0),
             starts_large=sum(u['starts_large'] for u in groups),
             has_large=sum(u['large']>0 for u in groups),unique_images=len(rows),late_large=sum(u['large'] for u in groups),
             held_covers=sum(u['held_covers'] for u in groups),
             both_waits_cover=sum(u['both_waits_cover'] for u in groups),
             value_excess_us=sum(round(u['excess_us']*1000) for u in detail)/1000,
             repeat_images={str(i):count for i,count in sorted(rows.items()) if count>1})
    meta=dict(groups=state['groups'],runs=len(state['series']),measurements=len(values)*2,
              threshold_ns=BUDGET,period_ns=PERIOD,totals=totals,frames_sha256=hashes)
    return meta,summary,around


def link(group,trial,pos):
    return f'paired.html#frame-{group}-{trial}-{pos}'


def title(meta):
    t=meta['totals']
    return '，'.join(
        f"{name} 的 {t[k]['n']} 帧超限分布在 {t[k]['episodes']} 个连续区间"
        for name,k in zip(('A','B'),P))+'。'


def article(meta,items,around):
    q=meta['totals']
    evaluations=meta['measurements']
    parts=[
        '# S7 的超限是否连在一起','',
        '[按时标回放](episodes.html) · [区间汇总](episodes.csv) · [逐帧及前后对照](late_trace.csv) · [全量结果](README.md)','',
        f"250 Hz 提供数据，每 4 ms 计划到达一张。从计划到达时刻起算，超过 8 ms 才收到回调的帧纳入观察。"
        f"同一组、同一轮、同一模式内的相邻超限位置合为一个区间。短测、不同轮次和两个模式之间不合并。"
        f"目前完成 {len(meta['groups'])} 组共 {meta['runs']} 轮，每种模式 {evaluations//2:,} 次交付。**{title(meta)}**",'',
        '| 模式 | 超限帧 | 涉及不同原图 | 其中大图帧 | 连续区间 | 单帧区间 | 含大图区间 | 最长连续帧 | 等待覆盖超限量 |',
        '|---|---:|---:|---:|---:|---:|---:|---:|---:|']
    for mode in P:
        parts.append(('| '+mode+' | {n} | {unique_images} | {late_large} | {episodes} | {single} | '
                     '{has_large} | {max_len} | {held_covers} |').format(**q[mode]))
    parts.extend(['','“等待覆盖超限量”统计该帧输入就绪后，等待上一张归还的时间大于等于该帧超出 8 ms 的差额。'
                       '一个区间可能包含多个独立慢阶段。交付顺序、输入窗口和共享线程也会让先前的延迟延续到后面若干帧。'
                       '当前只测了单核 DPU，不能把等待时间直接折算为可消除的时延。','',
                  '## 各区间','',
                  '| 组 / 轮 | 模式 | 超限位置 | 涉及大图 | 最大响应 ms | 峰值位置 | 对照组同区间最大 ms | 之后首帧 ms |',
                  '|---|---|---:|---:|---:|---:|---:|---:|'])
    for r in items:
        first,last=r['first'],r['last']
        period=str(first) if first==last else f'{first}–{last}'
        nxt='—' if r['next_us'] is None else f"{r['next_us']/1000:.3f}"
        parts.append((f"| {r['group']} / {r['trial']} | [{r['mode']}]({r['raw']}) | {period} | "
                     f"{r['large']} | {r['peak_us']/1000:.3f} | "
                     f"[{r['peak_frame']}]({link(r['group'],r['trial'],r['peak_frame'])}) | "
                     f"{r['peer_peak_us']/1000:.3f} | {nxt} |"))
    parts.extend(['','位置从 1 起算，点击峰值位置查看这一张在相同输入顺序下的两组数字。最大响应分别在同一段位置内求最大，'
               '两个候选的峰值可能落在不同位置。每轮有 1,760 张完整记录，保持按序回调。超预算的图依然给出了分类，'
               '没有漏帧或缺分数。','',
               '## 怎样追踪等待','',
               '1. 输入计划到达、滑动窗口开放均满足才可处理。窗口时间取该位置减去允许提前量再减一位置的归还时刻，'
               '若那个位置早于开始则取本轮起点。窗口较迟才记录窗口等待。',
               '2. 输入就绪、上一张归还两个条件同时满足后才能提交。上一张更迟才记录顺序等待。'
               '之后另计调用准备、主机调用和回调前的后处理。',
               '3. 对每个位置都按纳秒复算八段之和，核对实际收到时间及原六段口径。'
               '若有顺序等待，沿上一张的归还时标回溯。否则当有窗口等待时，沿对应窗口的归还时标回溯。'
               '都未发生便到达此路径的起点。跨帧计算保留收到到归还这小段时间。',
               '4. 位置链仅表示已记录的等待依赖。线程工作、内存访问和设备忙闲可能另有重叠。'
               '只有这些字段无法证明某一帧被系统抢占、发生缺页或设备中断。','',
               '### 第一组的两个例子',''])
    examples={(u['mode'],u['position']):u for u in around if u['group']==1 and u['trial']==1 and u['context']=='within'}
    # 固定解释最早的板测现象，无论随后两组结果如何都保留。
    if all(('dynamic',idx) in examples for idx in (779,780,1093,1094,1095,1096,1097)):
        a,b,c,d=(examples[('dynamic',i)] for i in (779,780,1093,1097))
        parts.extend([
            f"- B 第 1 轮第 [779]({link(1,1,779)}) 张为普通图，主机调用 {a['call_us']/1000:.3f} ms。"
            f"第 780 张为大图，条带跨度 {b['compute_span_us']/1000:.3f} ms。"
            '这两张都超过预算，且前一张均在本张就绪前归还，单凭相邻不能解释成同一次阻塞。',
            f"- 同轮第 [1093]({link(1,1,1093)}) 张大图耗时 {c['response_us']/1000:.3f} ms，"
            f"其中条带跨度 {c['compute_span_us']/1000:.3f} ms。"
            f"随后四张都是普通图，第 1097 张等待上一张归还 {d['held_us']/1000:.3f} ms，"
            f"响应 {d['response_us']/1000:.3f} ms。沿归还时标回溯到第 1093 张。"])
    else:
        parts.append('第一组位置变化时按上方汇总和逐帧原始记录查阅。')
    parts.extend(['','## 复核','',
        '工程根目录依次运行同一路径的 [study.py](study.py) 和 [episodes.py](episodes.py)。'
        '后者再次读取已验收的全量帧表与冻结参考，核对档案摘要、逐对分数、计划时间、等待与分段、配对数量及连续区间。'
        '详见 [统计与摘要](audit/episodes.json)。','',
        '区间表与逐帧表的时间以微秒记录。逐帧表含每个区间前后两张及必要的回溯位置，邻域可能重叠。'
        '只统计 context 为 within 的行。path 按由早到晚列出等待链上的位置，0 代表没有更早的等待依赖。'
        '报告的 8 ms 只用于这个离线文件到达实验。',''])
    return '\n'.join(parts)


def main():
    meta,items,around=collect()
    check(items and around,'已有首组超限未找到')
    t=(HERE/'episode_template.html').read_text(encoding='utf-8')
    check(t.count('@@ROWS@@')==1,'模板数据')
    payload=dict(header=title(meta),names=NAMES,fields=[k+'_us' for k in STAGES],items=items,
                 around=around,**meta)
    doc=t.replace('@@ROWS@@',s.compact(payload).replace('<',r'\u003c'))
    s.flat(HERE/'episodes.csv',items)
    s.flat(HERE/'late_trace.csv',around)
    s.put(HERE/'late_episodes.md',article(meta,items,around))
    s.put(HERE/'audit/episodes.json',s.compact(meta))
    s.put(HERE/'episodes.html',doc)
    print('S7_EPISODES_OK',meta['measurements'],'frames',len(items),'clusters',
          sum(v['n'] for v in meta['totals'].values()),'over budget')


if __name__=='__main__':
    main()
