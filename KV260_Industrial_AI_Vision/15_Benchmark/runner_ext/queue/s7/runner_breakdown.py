"""核对单核 VART 的提交、等待与同步分段。仅使用已归档的板端时标。"""
from decimal import Decimal, InvalidOperation
from pathlib import Path
from collections import defaultdict
import csv
import hashlib
import numpy as np
import study as s

HERE=s.HERE
GOAL=s.EIGHT
PERIOD=1_000_000_000//s.HZ
KEYS=('copy_in','sync_in','submit','wait','sync_out','copy_out')
ALL=KEYS+('other','host_call','response')
LABELS=('复制输入','同步输入','提交','等待','同步输出','复制输出','调用其余','主机调用','完整响应')
check=s.check


def exact(x):
    """CSV 时间以毫秒输出，按原始纳秒整数复原，拒绝多余精度及负值。"""
    try:
        n=Decimal(x)*1_000_000
        check(n.is_finite() and n>=0 and int(n)==n,'无效纳秒字段')
    except InvalidOperation as exc:
        raise ValueError('时间字段须为数字') from exc
    return int(n)


def unpack(r,k):
    call=int(r['call_end_ns'])-int(r['call_start_ns'])
    elapsed=int(r['end_ns'])-int(r['origin_ns'])
    check(int(r['index'])==k,'帧位置')
    check(int(r['origin_ns'])<=int(r['call_start_ns'])<=int(r['call_end_ns'])<=int(r['end_ns']),'主机计时边界')
    check(exact(r['origin_to_callback_ms'])==elapsed and exact(r['host_call_ms'])==call>0,'调用时长不一致')
    data=[exact(r[x+'_ms']) for x in KEYS]
    remain=call-sum(data)
    check(remain>=0,'VART 分段超过总区间')
    return [*data,remain,call,elapsed]


def classify(data):
    call=data[:,-2]
    response=data[:,-1]
    busy=call>PERIOD
    overdue=response>GOAL
    stats=dict(n=len(call),host_gt4=int(busy.sum()),late_gt8=int(overdue.sum()),
               both=int((busy&overdue).sum()),host_only=int((busy&~overdue).sum()),
               response_only=int((~busy&overdue).sum()),neither=int((~busy&~overdue).sum()))
    check(stats['both']+stats['host_only']+stats['response_only']+stats['neither']==len(data),'分组不闭合')
    return stats


def dist(x):
    m,p95,p99=np.percentile(x,[50,95,99])
    return dict(n=len(x),mean_us=float(x.mean()/1.e3),median_us=float(m/1.e3),p95_us=float(p95/1.e3),
                p99_us=float(p99/1.e3),max_us=float(x.max()/1.e3))


def summarize(data):
    fields={k:dist(data[:,j]) for j,k in enumerate(ALL)}
    fields['copies']=dist(data[:,0]+data[:,5])
    fields['sync']=dist(data[:,1]+data[:,4])
    fields['submit_wait']=dist(data[:,2]+data[:,3])
    fields['copy_sync']=dist(data[:,0]+data[:,1]+data[:,4]+data[:,5])
    totals=classify(data)
    elapsed=int(data[:,-2].sum())
    check(int(data[:,:7].sum())==elapsed,'全部时标核对失败')
    shares={k:100*v['mean_us']/fields['host_call']['mean_us'] for k,v in fields.items() if k!='response'}
    return dict(fields=fields,shares=shares,totals=totals)


def sources():
    report=s.read(HERE/'audit/study.json')
    check(report['budget_ns']==GOAL and report['protocol']==s.PROTOCOL,'测量范围')
    leaves=[]
    events=[]
    series=defaultdict(list)
    for item in report['series']:
        for order in item['modes']:
            mode=s.PLANS['AB'.index(order)]
            bundle=item['stats'][mode]
            path=(HERE/bundle['table']).resolve()
            check(path==(s.SOURCES/item['run']/(mode+'_250_'+str(item['trial']))/'frames.csv').resolve(),
                  '记录位置')
            check(hashlib.sha256(path.read_bytes()).hexdigest()==bundle['sha256'],'数据摘要变化')
            with path.open(encoding='utf-8-sig') as f:
                rows=list(csv.DictReader(f))
            data=np.asarray([unpack(r,k) for k,r in enumerate(rows)],dtype=np.int64)
            arrive=data[:,-1]
            check(len(data)==len(rows)==bundle['data']['full']['n']==1760 and
                  int(sum(arrive>GOAL))==bundle['data']['full']['late'],'单轮帧数及超限次数')
            check(abs(float(data[:,-2].mean()/1.e6)-bundle['data']['full']['mean_stages_ms'][4])<1.e-9,
                  '与独立分段不一致')
            series[mode].append(data)
            tag=dict(group=item['group'],trial=item['trial'],mode=mode,order=item['modes'],
                     seed=item['seed'])
            stats=summarize(data)
            k=int(data[:,-2].argmax())
            leaves.append(dict(**tag,**stats['totals'],
                  host_mean_us=stats['fields']['host_call']['mean_us'],host_p99_us=stats['fields']['host_call']['p99_us'],
                  peak_frame=k+1,host_peak_us=float(data[k,-2]/1000),submit_at_peak_us=float(data[k,2]/1000),
                  sum_copy_sync_us=stats['fields']['copy_sync']['mean_us'],
                  source=bundle['table'],sha256=bundle['sha256']))
            for i in np.flatnonzero((data[:,-2]>PERIOD)|(data[:,-1]>GOAL)):
                events.append(dict(**tag,position=int(i)+1,payload_bytes=int(rows[i]['payload_bytes']),
                     **{name+'_us':float(t/1.e3) for name,t in zip(ALL,data[i])},
                     service_gt4=int(data[i,-2]>PERIOD),response_gt8=int(data[i,-1]>GOAL)))
    pooled={}
    for name in s.PLANS:
        table=summarize(np.concatenate(series[name],axis=0))
        totals=table['totals']
        check(totals['late_gt8']==report['summary']['total']['stats'][name]['full']['late'] and
              totals['n']==len(report['series'])*1760,'合计有遗漏')
        check(totals['n']-totals['neither']==sum(1 for event in events if event['mode']==name),'超限明细重数')
        pooled[name]=table
    return dict(groups=report['groups'],trials=len(report['series']),inputs=1760,input_bytes=256*256*3,
          output_bytes=19,hz=s.HZ,custom_callback='record_only',pooled=pooled,series=leaves),events


def article(meta,events):
    pairs=meta['pooled']
    count=meta['trials']*meta['inputs']
    lines=['# S7 每张图送进 DPU 要花多久','',
       '[逐次调用和响应超过示例预算的记录](call_outliers.csv) · [分段 CSV](call_breakdown.csv) · [逐轮 CSV](call_runs.csv) · [核验来源](audit/calls.json) · [回到 S7](README.md)','',
       f"已测 {len(meta['groups'])} 组、{meta['trials']} 轮输入顺序，每种调度 {count:,} 次调用。应用运行在 KV260 的 ARM 上。"
       'A 保留首条带，B 让大图的全部条带动态分配。两者共用同一单核 B4096、300 MHz、VART 3.0.0、batch 1。','',
       '## 从提交到收到分类','',
       '在 [qInfer](../stream_s2.cpp) 第 139 行定义主机调用外层边界。'
       '[kr_run](../../kv_runner.cpp) 第 106 行在内部记录六段。'
       '主机调用结束后，CPU 还要在 19 个整数分数中找最大值、计算置信度，随后回调 Python。'
       '表内每段均按每次调用处理一张图汇总。单位为微秒。','',
       '| 分段 | A 平均 | A P95 | A 最大 | B 平均 | B P95 | B 最大 |',
       '|---|---:|---:|---:|---:|---:|---:|']
    for k,label in zip(ALL,LABELS):
        cells=[pairs[name]['fields'][k][field] for name in s.PLANS for field in ('mean_us','p95_us','max_us')]
        lines.append('| '+label+' | '+' | '.join(f'{v:.3f}' for v in cells)+' |')
    a,b=[pairs[k]['fields'] for k in s.PLANS]
    A,B=[pairs[k]['shares'] for k in s.PLANS]
    lines.extend(['',
       f"两次显式复制和两次同步在 A、B 中分别平均占 {a['copy_sync']['mean_us']:.2f}、{b['copy_sync']['mean_us']:.2f} 微秒，"
       f"占主机调用总时间 {A['copy_sync']:.2f}%、{B['copy_sync']:.2f}%。"
       '“调用其余”从同一张图的外层调用时间扣去六段之和得到。各列分位数和最大值分别计算，不应相加。','',
       f"A 的 execute_async 平均 {a['submit']['mean_us']:.2f} 微秒，wait 平均 {a['wait']['mean_us']:.2f} 微秒。"
       f"B 分别为 {b['submit']['mean_us']:.2f} 和 {b['wait']['mean_us']:.2f} 微秒。"
       '这套驱动的大部分时间落在提交调用内。只计 wait 会严重低估一次推理的耗时。'
       'VART 的两段共同包含设备调度、数据访问与执行等未分离成本，无法从墙钟直接获得纯 PL 计算或单独 DMA 时长。','',
       '## 复制量的边界','',
       '当前输入槽与 RunnerExt 的物理可见缓冲区分开。每帧显式复制 256 × 256 × 3 = 196,608 字节输入，取回 19 字节 INT8 原始输出。'
       '按每秒发出 250 张的计划节拍，逻辑复制量为每秒 49,152,000 字节输入和 4,750 字节输出。'
       '这只计算两处 memcpy 载荷，不含缓存行、读写放大、权重与中间激活，无法代表实际 DDR 总线带宽。','',
       '## 4 ms 调用与 8 ms 响应','',
       '4 ms 是到达间隔。8 ms 是从计划到达至收到该图回调的示例预算。下面按一张图自己的两个计时量分组，严格大于阈值才计入。','',
       '| 调度 | 两者均未超 | 仅调用超过 4 ms | 仅响应超过 8 ms | 两者均超 | 张数 |',
       '|---|---:|---:|---:|---:|---:|'])
    for k,table in pairs.items():
        lines.append(('| '+k+' | {neither:,} | {host_only} | {response_only} | {both} | {n:,} |').format(**table['totals']))
    lines.extend(['','单次主机调用略长于到达间隔时，可能仍有余量按时交付。调用很短的帧也可能先在窗口、条带或顺序交付处等待。'
          '连续超限及各张之间的关系见[等待链](episodes.html)。','',
          '| 组 / 轮 | 路径 | 最高调用位置 | 峰值 μs | 该位置提交 μs | 调用 >4 ms | 响应 >8 ms |',
          '|---|---|---:|---:|---:|---:|---:|'])
    for r in meta['series']:
        lines.append(('| {group} / {trial} | [{mode}]({source}) | [{peak_frame}](paired.html#frame-{group}-{trial}-{peak_frame}) | '
                    '{host_peak_us:.2f} | {submit_at_peak_us:.2f} | {host_gt4} | {late_gt8} |').format(**r))
    ex=[r for r in events if r['group']==1 and r['trial']==1 and r['mode']=='dynamic' and r['position']==779]
    if len(ex)==1:
        p=ex[0]
        lines.extend(['',f"第一组 B 第 1 轮第 779 张，主机调用 {p['host_call_us']/1000:.3f} ms，"
                      f"提交占 {p['submit_us']/1000:.3f} ms，完整响应 {p['response_us']/1000:.3f} ms。"
                      '这定位了调用区间，未追踪设备内部周期及系统抢占。'])
    lines.extend(['','[重算脚本](runner_breakdown.py)需先完成同目录的 [study.py](study.py)。'
       '脚本逐张检查帧表摘要、顺序、外层时标、六段非负与总和上限。测量只包含板上 ZIP 映射、预处理、校验、'
       '推理、分类与回调，未测相机驱动、网络、网页及执行机构。',''])
    return '\n'.join(lines)


def main():
    meta,events=sources()
    table=[]
    for mode,results in meta['pooled'].items():
        for key,row in results['fields'].items():
            table.append(dict(mode=mode,stage=key,**row,share_of_call_pct=results['shares'].get(key)))
    s.put(HERE/'audit/calls.json',s.compact(meta))
    s.flat(HERE/'call_outliers.csv',events)
    s.flat(HERE/'call_runs.csv',meta['series'])
    s.flat(HERE/'call_breakdown.csv',table)
    s.put(HERE/'CALLS.md',article(meta,events))
    print('S7_VART_OK',sum(row['n'] for row in meta['series']),'calls',len(events),'flagged')


if __name__=='__main__':
    main()
