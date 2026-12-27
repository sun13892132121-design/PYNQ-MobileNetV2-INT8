"""S5 大图 45 张 × 两轮，按原图和试验轮严格配对，量化有序回调、滤波与合并成本。"""
from pathlib import Path
import math
import json
from collections import Counter
import audit_s5 as a

HERE=Path(__file__).resolve().parent
MODES=('triple','fused','tiles','share','packed')
PAIRS=(('triple','fused'),('fused','tiles'),('tiles','share'),('share','packed'),('triple','packed'))
BUDGET=8_000_000


def partition(frames,slot,previous):
    now=frames[slot]
    read=int(now['start_ns'])
    pre=int(now['prepared_ns'])
    callback=int(now['end_ns'])
    arrive=int(now['origin_ns'])
    dpu=int(now['call_start_ns'])
    strip=int(now['kernel_end_ns'])
    crc=int(now['crc_ns'])
    verify=int(now['verified_ns'])
    merge=int(now['merge_start_ns'])
    posted=int(now['offer_ns'])
    serial=crc-read
    follow=callback-dpu
    ideal_start=max(pre,previous)
    a.require(dpu>=ideal_start and pre>=read>=arrive and callback>=dpu,'跨帧时序')
    e=dict(before=read-arrive,serial=serial,run=strip-crc,finish=pre-strip,ordered=max(0,previous-pre),
           dispatch=dpu-ideal_start,service=follow)
    a.require(max(e.values())>=min(e.values())>=0 and sum(e.values())==callback-arrive,'时延加法守恒')
    total=callback-arrive
    prev_floor=max(0,previous-arrive)+follow
    own_floor=pre-read+follow
    at_pre=pre-arrive+follow
    first_floor=max(own_floor,prev_floor)
    a.require(first_floor<=total,'时间下界')
    if total<=BUDGET:category='ok'
    elif prev_floor>BUDGET and own_floor>BUDGET:category='both'
    elif prev_floor>BUDGET:category='previous'
    elif own_floor>BUDGET:category='self'
    elif at_pre>BUDGET:category='before'
    else:category='dispatch'
    rec=dict(**e,late=category,merge=verify-merge if merge else 0,total=total,front=pre-read)
    jobs=[]
    for j in range(int(now['parts'])):
        who,claim,lo,hi=(int(now[f'part{j}_{s}']) for s in ('worker','claim_ns','start_ns','end_ns'))
        jobs.append((who,claim,lo,hi))
    dur=[hi-lo for _,_,lo,hi in jobs]
    a.require(all(x>0 for x in dur) and max(x[3] for x in jobs)==strip,'条带终点')
    work=sum(dur)
    active=0
    union=0
    last=crc
    hist=Counter()
    for when,inc in sorted([(j[2],1) for j in jobs]+[(j[3],-1) for j in jobs]):
        a.require(when>=last and active>=0,'重合区间')
        hist[active]+=when-last
        if active:
            union+=when-last
        active+=inc
        last=when
    a.require(active==0 and sum(hist.values())==strip-crc and
              sum(count*ns for count,ns in hist.items())==work,'工时与并发度守恒')
    rec.update(work=work,slowest=max(dur),all_idle=hist[0],one=hist[1],multi=union-hist[1],
               after_offer=max(j[2]-posted for j in jobs),parallel_peak=int(now['parallel_peak']),
               saturation=work/rec['run'],consumer_works=any(j[0]==3 for j in jobs))
    return rec


def stat(seq):
    x=a.np.asarray(seq,dtype=a.np.float64)
    return dict(mean=float(x.mean()),median=float(a.np.median(x)),p95=float(a.np.percentile(x,95)),
                max=float(x.max()),min=float(x.min()))


def joined(doc):
    fixed=a.direct_reference()
    geom=a.sizes(fixed[1],fixed[2])
    bypath={row['path']:i for i,row in enumerate(fixed[2])}
    per_mode={}
    events=[]
    for p in doc['passes']:
        code=p['mode']
        plan=code.rsplit('_',1)[0]
        if plan not in MODES:
            raise ValueError('模式')
        k=p['trial']
        src=a.BENCH/doc['run']/(code+'_'+str(k))/'frames.csv'
        a.require(a.sha(src)==p['csv_sha256'],'原始测量内容')
        frames=a.read_rows(src)
        tmp=per_mode.setdefault(plan,{})
        late=Counter()
        prior=0
        for ix,row in enumerate(frames):
            i=bypath[row['path']]
            width,height,n=geom[i]
            j=(k,ix,i)
            rec=partition(frames,ix,prior)
            prior=int(row['released_ns'])
            a.require(j not in tmp,'序号重复')
            tmp[j]=dict(**rec,bytes=n,width=width,height=height)
            late[rec['late']]+=1
        events.append({'plan':plan,'trial':k,'categories':dict(sorted(late.items()))})
    keys=list(sorted(per_mode[MODES[0]]))
    a.require(len(keys)==3520 and all(sorted(per_mode[key])==keys for key in MODES),'逐帧匹配')
    return keys,per_mode,events


def analyze():
    doc=a.read(HERE/'audit/s5_full1.json')
    keys,per_mode,events=joined(doc)
    exemplar=per_mode['triple']
    coarse={}
    for name,condition in [('all',lambda x:True),('large',lambda x:x['bytes']>220000),
             ('wide',lambda x:x['bytes']>220000 and x['width']>384),
             ('small',lambda x:x['bytes']<=220000),('heavy',lambda x:x['bytes']>500000)]:
        subset=[key for key in keys if condition(exemplar[key])]
        if not subset:
            continue
        rows={}
        fields='before serial run finish ordered dispatch service merge total front work slowest all_idle one multi after_offer'.split()
        for mode in MODES:
            target=[per_mode[mode][key] for key in subset]
            data={key:stat([r[key]/1e6 for r in target]) for key in fields}
            categories=Counter(r['late'] for r in target)
            if name=='all':
                a.require(len(target)-categories['ok']==doc['pooled'][mode+'_250']['over_ms']['8'],'逾时分解')
            rows[mode]=dict(rows=len(target),metrics_ms=data,late=dict(sorted(categories.items())),
                kernel_parallelism=sum(r['work'] for r in target)/sum(r['run'] for r in target),
                worked_by_consumer=sum(int(r['consumer_works']) for r in target),
                peaks=dict(sorted(Counter(r['parallel_peak'] for r in target).items())))
        contrasts={}
        for u,v in PAIRS:
            before=per_mode[u];after=per_mode[v]
            shift={}
            for key in fields:
                xs=[(after[j][key]-before[j][key])/1e6 for j in subset]
                shift[key]=dict(**stat(xs),faster=sum(x<0 for x in xs),slower=sum(x>0 for x in xs))
            residual=sum(shift[k]['mean'] for k in ('before','serial','run','finish','ordered','dispatch','service'))
            a.require(math.isclose(residual,shift['total']['mean'],abs_tol=1e-10),'净变化守恒')
            paired={}
            for key in ('front','total'):
                per_image={}
                for j in subset:
                    per_image.setdefault(j[2],[]).append(after[j][key]-before[j][key])
                a.require(all(len(z)==2 for z in per_image.values()),'两轮次')
                better=sum(max(z)<0 for z in per_image.values())
                worse=sum(min(z)>0 for z in per_image.values())
                paired[key]={'both_less':better,'both_greater':worse,'mixed_or_tied':len(per_image)-better-worse}
            contrasts[u+'_to_'+v]=dict(after_minus_before_ms=shift,paired_per_image=paired)
        coarse[name]=dict(count=len(subset),unique=len(subset)//2,profiles=rows,paired=contrasts)
    out=dict(source=a.sha(HERE/'audit/s5_full1.json'),budget_ms=8,unit='per-frame elapsed ms',
             roles='previous, self and both use local bounds holding adjacent releases and service fixed. '
                   'before adds admission. dispatch includes all waits from max(previous release, prepared) to call. '
                   'work sums simultaneous intervals. kernel_parallelism is sum(work)/sum(run).',
             checks='Paired by planned ordinal, image and trial. Delivery decomposition checked to 1 ns. '
                    'Fully repeated sample, not independent additional images or causal identification.',
             modes=MODES,categories_by_trial=events,details=coarse)
    path=HERE/'audit/tail.json'
    path.write_bytes((json.dumps(out,ensure_ascii=False,indent=2,allow_nan=False)+'\n').encode())
    for name in ['large','wide','heavy']:
        if name not in coarse:
            continue
        p=coarse[name]
        print(name,'x',p['count'])
        for mode,values in p['profiles'].items():
            m=values['metrics_ms']
            print(mode,'front %.4f merge %.4f parallel %.3f'%(m['front']['mean'],m['merge']['mean'],
                  values['kernel_parallelism']),values['late'])


if __name__=='__main__':
    analyze()
