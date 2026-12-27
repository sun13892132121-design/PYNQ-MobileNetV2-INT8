"""S7 描述性复核。整轮保留配对，另查大图前后的响应，禁止跨轮取邻居。"""
from pathlib import Path
import numpy as np
import study as s
HERE=s.HERE
N=1760
A,B=s.PLANS
THRESHOLD=220_000
CAP=s.EIGHT
RADII=(1,2,4,8,16)
RADIUS=8
FAR=100_000
check=s.check


def timing(x):
    n=x.size
    ms=x.astype(np.float64)/1.e6
    mid,p95,p99=np.percentile(ms,[50,95,99])
    return dict(n=int(n),mean=float(np.mean(ms)),median=float(mid),p95=float(p95),p99=float(p99),
                maximum=float(np.max(ms)),late=int(np.sum(x>CAP)))


def compare(x,tag,selected):
    check(x.ndim==3 and x.shape[2]==2 and sorted(set(selected))==selected and selected,
          '配对数量与组号')
    check(all(0<=k<len(x) for k in selected),'组号越界')
    v=x[selected].reshape(-1,2)
    a,b=[timing(y) for y in v.T]
    flags=s.buckets(v[:,0],v[:,1])
    delta={k:b[k]-a[k] for k in a if k!='n'}
    check(delta['late']==flags['new_late']-flags['recovered'],'两种统计未闭合')
    return dict(block=tag,selected=' '.join(str(k+1) for k in selected),**flags,
                **{f'{label}_{k}':q for label,o in [('a',a),('b',b),('delta',delta)] for k,q in o.items()})


def stability(times,meta):
    ids=list(range(len(times)))
    blocks=meta['series']
    check(len(blocks)==len(ids) and len(ids)%2==0,'缺失轮次')
    records=[compare(times,'all',ids)]
    for order in ('AB','BA'):
        keep=[i for i,q in enumerate(blocks) if q['modes']==order]
        check(2*len(keep)==len(ids),'交叉组不均衡')
        records.append(compare(times,order,keep))
    for i in ids:
        q=blocks[i]
        key=f"{q['group']}.{q['trial']}"
        records.append(compare(times,'skip_'+key,[j for j in ids if j!=i]))
    if len(meta['groups'])>1:
        for g in meta['groups']:
            records.append(compare(times,'drop_group_'+str(g),[j for j in ids if blocks[j]['group']!=g]))
    total=meta['summary']['total']['stats']
    for mode,k in [(A,'a'),(B,'b')]:
        ref=total[mode]['full']
        for m in ('mean','p95','p99','maximum'):
            check(abs(ref['response'][m]-records[0][k+'_'+m])<1.e-8,'总体时标')
        check(ref['late']==records[0][k+'_late'],'总体超限')
    return records


def signed_separation(large):
    """距最近大图多少个交付位置。仅考虑同一行，等距归入前一张大图。"""
    check(large.ndim==2 and large.dtype==np.bool_ and 0<large.shape[1]<FAR//4,'尺寸')
    j=np.arange(large.shape[1],dtype=np.int64)[None,:]
    prev=np.maximum.accumulate(np.where(large,j,-FAR),axis=1)
    following=np.minimum.accumulate(np.where(large,j,FAR)[:,::-1],axis=1)[:,::-1]
    d=np.where(j-prev<=following-j,j-prev,j-following)
    no_data=(prev<0)&(following>=FAR)
    d[no_data]=FAR
    check(np.array_equal(d==0,large),'大图识别')
    return d


def matched_baseline(times,by_id,d,radius):
    """只从其他轮次中给相同图像取参照。目标是附近位置，远处图像不和自身配对。"""
    check(1<=radius<=32 and by_id.shape==d.shape==times.shape[:2] and times.shape[2]==2,'半径与形状')
    total=d.shape[1]
    oa=np.argsort(by_id,axis=1)
    check((np.take_along_axis(by_id,oa,axis=1)==np.arange(total)[None,:]).all(),'重复或缺少原图')
    gaps=np.take_along_axis(d,oa,axis=1)
    val=np.take_along_axis(times,oa[:,:,None],axis=1)
    check(((gaps==0)==(gaps[:1]==0)).all(),'不同顺序内的原图分组变化')
    reference=np.abs(gaps)>radius
    medians=np.full((total,2),np.nan)
    for uid in range(total):
        if reference[:,uid].any():
            medians[uid]=np.median(val[reference[:,uid],uid],axis=0)
    check(not np.isfinite(medians[gaps[0]==0]).any(),'大图不应有普通图基线')
    return medians


def neighbourhood(times,by_id,d,radius):
    ref=matched_baseline(times,by_id,d,radius)
    rows=[]
    coverage=np.zeros_like(d,dtype=np.uint8)
    for gap in [*range(-radius,radius+1),None]:
        mask=np.abs(d)>radius if gap is None else d==gap
        coverage+=mask
        n=int(mask.sum())
        if not n:continue
        sample=times[mask]
        ids=by_id[mask]
        sign='far' if gap is None else 'self' if gap==0 else f'{gap:+d}'
        stats=dict(radius=radius,lag=sign,n=n,unique=int(np.unique(ids).size))
        for j,k in enumerate(('a','b')):
            x=timing(sample[:,j])
            stats.update({k+'_'+key:v for key,v in x.items() if key!='n'})
        q=np.full_like(sample,np.nan,dtype=np.float64) if gap in (None,0) else ref[ids]
        available=np.isfinite(q).all(axis=1)
        stats['matched']=int(available.sum())
        stats['matched_unique']=int(np.unique(ids[available]).size)
        if available.any():
            diff=(sample[available]-q[available])/1000.
            for j,k in enumerate(('a','b')):
                stats[k+'_diff_med_us']=float(np.median(diff[:,j]))
                stats[k+'_diff_avg_us']=float(np.mean(diff[:,j]))
        else:
            for j,k in enumerate(('a','b')):
                stats[k+'_diff_med_us']=stats[k+'_diff_avg_us']=None
        rows.append(stats)
    check((coverage==1).all(),'位置重数或遗漏')
    check(sum(r['n'] for r in rows)==times.shape[0]*times.shape[1],'位置合计')
    for j,k in enumerate(('a','b')):
        check(sum(r[k+'_late'] for r in rows)==int(np.sum(times[:,:,j]>CAP)),'超限合计')
    return rows


def compute(meta,vals):
    calls=len(meta['series'])
    check(len(vals)==calls*N and calls in (2,4,6),'S7 组数')
    ids=np.asarray([row[3] for row in vals],dtype=np.int64).reshape(calls,N)
    large=np.asarray([row[6]>THRESHOLD for row in vals],dtype=bool).reshape(calls,N)
    times=np.asarray([[sum(q[:6]) for q in row[7:9]] for row in vals],dtype=np.int64).reshape(calls,N,2)
    check((np.sum(large,axis=1)==45).all(),'大图计数')
    for k,part in enumerate(meta['series']):
        check(all(q[0]==part['group'] and q[1]==part['trial'] and q[2]==j+1
                  for j,q in enumerate(vals[k*N:(k+1)*N])),'输入顺序错误')
    order=stability(times,meta)
    gap=signed_separation(large)
    positions=[]
    for radius in RADII:
        positions.extend(neighbourhood(times,ids,gap,radius))
    return dict(groups=meta['groups'],trials=calls,seed=[v['seed'] for v in meta['series']],
                primary_ns=CAP,window=RADIUS,ordering=order,positions=positions,break_s=meta['break_s'])


def fmt(x,dec=3):
    return '—' if x is None else f'{x:.{dec}f}'


def span(z):
    return f'{min(z):+.3f} 至 {max(z):+.3f}'


def lookup(report,lag,radius=RADIUS):
    return next(r for r in report['positions'] if r['lag']==lag and r['radius']==radius)


def directions(blocks):
    signs=[z['delta_late'] for z in blocks]
    return dict(smaller=sum(v<0 for v in signs),unchanged=sum(v==0 for v in signs),greater=sum(v>0 for v in signs))


def svg(meta):
    rows=[r for r in meta['positions'] if r['radius']==RADIUS and r['lag']!='far']
    far=lookup(meta,'far')
    check(len(rows)==17 and rows[8]['lag']=='self','位置分布不全')
    sv=['<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1020 641" width="1020" height="641" role="img" aria-labelledby="t d">',
        '<title id="t">大图附近的平均响应与配对图像差值</title>',
        '<desc id="d">横轴为相对于最近大图的位置。上图以毫秒表示每个位置平均响应，下图为同一张普通图在附近和较远时的响应差值中位数。上图纵轴未从零起算。</desc>',
        '<rect width="1020" height="641" rx="8" fill="#ffffff"/>',
        '<g font-family="Segoe UI, Microsoft YaHei, sans-serif" fill="#19333c">']
    green,blue,muted,line='#057866','#405fa7','#4e6975','#dce6e8'
    def text(x,y,label,size=14,fill=muted,where='start',weight=400):
        sv.append(f'<text x="{x:.2f}" y="{y:.2f}" font-size="{size}" fill="{fill}" font-weight="{weight}" text-anchor="{where}">{label}</text>')
    def draw(x1,y1,x2,y2,paint=line,stroke=1,style=''):
        sv.append(f'<line x1="{x1:.2f}" y1="{y1:.2f}" x2="{x2:.2f}" y2="{y2:.2f}" stroke="{paint}" stroke-width="{stroke}" {style}/>')
    X=lambda i:106+i*53
    def mark(i,d,value):
        if not i:
            sv.append(f'<circle cx="{X(d)}" cy="{value:.2f}" r="4.7" fill="white" stroke="{blue}" stroke-width="2.5"/>')
        else:
            sv.append(f'<rect x="{X(d)-3.5}" y="{value-3.5:.2f}" width="7" height="7" fill="{green}"/>')
    text(38,41,'大图前后的连续响应',24,'#12303c',weight=660)
    text(38,67,f"KV260 · 250 Hz · 每种调度 {meta['trials']*1760:,} 次交付 · 负数在大图之前，正数在大图之后")
    draw(731,36,760,36,blue,3)
    draw(847,36,876,36,green,3,'stroke-dasharray="5 3"')
    text(768,42,'A 保留',15,blue,weight=600)
    text(885,42,'B 动态',15,green,weight=600)
    text(38,105,'整帧平均响应，毫秒',16,'#173843',weight=650)
    text(967,105,f"距大图大于 8 帧时，A {far['a_mean']:.3f} ms，B {far['b_mean']:.3f} ms",14,muted,'end')
    lo=3.8
    hi=np.ceil(max(max(v['a_mean'],v['b_mean']) for v in rows)*2)/2+.1
    Y=lambda v:276-(v-lo)*146/(hi-lo)
    def shade(y,h):
        sv.append(f'<rect x="{X(8)-23}" y="{y}" width="46" height="{h}" rx="4" fill="#fcf0d8"/>')
    shade(123,158)
    for val in np.arange(4,hi,.5):
        draw(82,Y(val),978,Y(val))
        text(68,Y(val)+5,f'{val:.1f}',where='end')
    for i,r in enumerate(rows):
        text(X(i),304,'大图' if i==8 else r['lag'],14,'#8e5114' if i==8 else muted,'middle',650 if i==8 else 400)
        text(X(i),329,str(r['n']),13,muted,'middle')
    text(68,329,'张数',13,muted,'end')
    for j,(field,color,pattern) in enumerate([('a_mean',blue,''),('b_mean',green,'stroke-dasharray="6 4"')]):
        for i in range(1,len(rows)):
            draw(X(i-1),Y(rows[i-1][field]),X(i),Y(rows[i][field]),color,2.5,pattern)
        for i,r in enumerate(rows):mark(j,i,Y(r[field]))
    draw(38,350,982,350)
    text(38,381,'同图配对的响应差值中位数，微秒',16,'#173843',weight=650)
    text(967,381,'正数表示在大图附近时更慢',14,muted,'end')
    vals=[r[k] for r in rows for k in ('a_diff_med_us','b_diff_med_us') if r[k] is not None]
    low=min(-100,int(np.floor(min(vals)/100))*100)
    high=max(600,int(np.ceil(max(vals)/100))*100)
    T=lambda v:545-(v-low)*132/(high-low)
    shade(401,150)
    for v in range(0,high+1,200):
        draw(82,T(v),978,T(v),line if v else '#9fb3bb',1.5 if not v else 1)
        text(68,T(v)+5,str(v),where='end')
    for i,r in enumerate(rows):
        if i==8:
            text(X(i),470,'—',16,muted,'middle')
        else:
            for j,(field,paint) in enumerate([('a_diff_med_us',blue),('b_diff_med_us',green)]):
                d=r[field]
                if d is None:continue
                x=X(i)+(-8 if j==0 else 8)
                y=T(d)
                draw(x,T(0),x,y,paint,7)
                if abs(d)>150:
                    text(x+(-1 if j==0 else 1),y-7,f'{d:.0f}',13,paint,'end' if j==0 else 'start',650)
                else:draw(x-3,y,x+3,y,paint,1.8)
        text(X(i),569,'大图' if i==8 else r['lag'],14,'#8e5114' if i==8 else muted,'middle')
        text(X(i),592,'—' if i==8 else str(r['matched']),13,muted,'middle')
    text(68,592,'配对数',13,muted,'end')
    text(38,624,'下图参照其他轮次中同图远离大图时的中位数。没有参照的普通图与大图本身不计入。观测到的相关性不能证明因果。',14)
    return '\n'.join(sv+['</g></svg>',''])


def article(meta):
    orders=meta['ordering']
    total=orders[0]
    omitted=[r for r in orders if r['block'].startswith('skip_')]
    counts=directions(omitted)
    gaps='、'.join(f"{x/60.:.2f}" for x in meta['break_s'])
    text=['# S7 的结论对先后顺序有多敏感','',
      '[全量配对](paired.html) · [预先确定的方案](DESIGN.md) · [分轮与删去一轮的对照](order_checks.csv) · [附近位置统计](nearby.csv) · [计算代码](order_study.py)','',
      f"本次已有 {len(meta['groups'])} 组、{meta['trials']} 轮交叉测量，A 为保留首条带，B 为大图全部条带动态分配。"
      f"主要指标仍是 250 Hz 输入下严格超过 8 ms 的位置数，A 为 {total['a_late']}，B 为 {total['b_late']}。"
      '下面是后续描述性检查，不更改预先登记的终点和原始全量结果。','',
      '## 同一轮的两趟必须同时保留','',
      '每轮先将 1,760 张原图打乱，同一轮的 A 和 B 共用这次排列。AB 代表先执行 A，BA 代表先执行 B。'
      '不同轮使用不同的随机排列，时段也可能影响板上负载。这里只核对先后顺序是否伴随方向变化。'
      '每组内两轮正反交叉。'+('按板上单调时钟计算，组间相隔 '+gaps+' 分钟。' if gaps else ''),'',
      '| 汇总范围 | 每种交付次数 | A 超限 | B 超限 | B−A 超限 | P95 差 ms | P99 差 ms | 最大差 ms |',
      '|---|---:|---:|---:|---:|---:|---:|---:|']
    for r in orders:
        tag=r['block']
        if tag.startswith('skip_'):
            g,order=tag[5:].split('.')
            label=f'略去第 {g} 组第 {order} 轮'
        elif tag.startswith('drop_group_'):
            label='略去第 '+tag.split('_')[-1]+' 组'
        else:
            label={'all':'全部','AB':'只看 AB','BA':'只看 BA'}[tag]
        text.append('| {label} | {a_n:,} | {a_late} | {b_late} | {delta_late:+d} | {delta_p95:+.3f} | {delta_p99:+.3f} | {delta_maximum:+.3f} |'.format(label=label,**r))
    text.extend(['','时间差为 B 的统计量减去 A 的统计量，正数表示 B 较慢。每次只临时去掉完整的一个输入排列或一整组，再用留下的所有位置重新计算分位数。'
        '最大差表示两次最大值之差，最大值可能来自不同图片。','',
        f"逐轮去除得到 {len(omitted)} 份重算。B 超限数更少 {counts['smaller']} 份，持平 {counts['unchanged']} 份，更多 {counts['greater']} 份。"
        f"相应 P99 差值为 {span([r['delta_p99'] for r in omitted])} ms。"
        '这些重算大量共享同一批记录，不能当作新的独立板测或置信区间。','',
        '## 一张大图之后，哪几张普通图更容易变慢','',
        '把超过 220,000 字节的 BMP 记为大图。按同一轮当前位置与最近大图的相对位置分组。'
        '负数在大图之前，0 为大图本身，正数在其之后。等距时取前一张大图。跨轮首尾不相连，'
        '相邻出现多张大图时每个位置也只计一次。下图展示前后各 8 个位置，距离更远的合并为“远处”。','',
        '![大图附近的位置与响应](nearby.svg)','',
        '| 位置 | 次数 | A 平均 ms | B 平均 ms | A 超限 | B 超限 | 同图可配对数 | A 响应差中位 μs | B 响应差中位 μs |',
        '|---:|---:|---:|---:|---:|---:|---:|---:|---:|'])
    for r in meta['positions']:
        if r['radius']!=RADIUS:continue
        label={'far':'远处','self':'大图'}.get(r['lag'],r['lag'])
        text.append('| {label} | {n:,} | {a_mean:.3f} | {b_mean:.3f} | {a_late} | {b_late} | {count} | {x} | {y} |'.format(
             label=label,count=r['matched'] or '—',x=fmt(r['a_diff_med_us'],1),y=fmt(r['b_diff_med_us'],1),**r))
    first=lookup(meta,'+1')
    text.extend(['',
      '普通图本身也有不同尺寸。对出现在大图附近的某张普通图，仅从其他轮次中取同一幅图、同一模式、'
      '前后 8 个位置内均没有大图的响应中位数。再从当前响应减去这个参考，最后取全部可配对差值的中位数。'
      '缺少同图参照时保留它的原始时间，但不计算配对差值。位置数可重复包含相同图像。','',
      f"大图后第一张普通图有 {first['n']} 次，其中 {first['matched']} 次可配对，"
      f"A 和 B 的中位差分别为 {fmt(first['a_diff_med_us'],1)}、{fmt(first['b_diff_med_us'],1)} 微秒。"
      '同图配对能减少图片本身差异的影响，不能消除时段、设备状态或附近其余图片等差异。'
      '固定这些顺序观察到的关联无法直接预测其他相机输入。','',
      '## 改变“远处”的定义','',
      '查看距最近大图正好 +1 的普通图。将作为参照的普通图定义为前后 R 个位置内均没有大图。'
      'R 越大，可用参照越少。下表的配对次数和响应差都会随 R 变化。','',
      '| R | 可配对次数 | 不同原图 | A 响应差中位 μs | B 响应差中位 μs |',
      '|---:|---:|---:|---:|---:|'])
    for radius in RADII:
        r=lookup(meta,'+1',radius)
        text.append(f"| {radius} | {r['matched']} | {r['matched_unique']} | {fmt(r['a_diff_med_us'],1)} | {fmt(r['b_diff_med_us'],1)} |")
    text.extend(['','[时序页](episodes.html)可查看具体帧的窗口和顺序等待。'
       '实测中回调程序只记录数据，未接相机或 PLC。这里既未用标签改变执行顺序，也未修改板卡调度。'
       '运行同目录的 `order_study.py` 可从已验收各组重算本页。',''])
    return '\n'.join(text)


def main():
    names=['s7_full'+str(i) for i in s.read(HERE/'audit/study.json')['groups']]
    report=compute(*s.summarize(names,*s.reference()))
    s.put(HERE/'ORDER.md',article(report))
    s.put(HERE/'nearby.svg',svg(report))
    s.put(HERE/'audit/stability.json',s.compact(report))
    s.flat(HERE/'order_checks.csv',report['ordering'])
    s.flat(HERE/'nearby.csv',report['positions'])
    print('S7_ORDER_OK',report['trials'],'trials',len(report['positions']),'neighbourhood summaries')


if __name__=='__main__':
    main()
