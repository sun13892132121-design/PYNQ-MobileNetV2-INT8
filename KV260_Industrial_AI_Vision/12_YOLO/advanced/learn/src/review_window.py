"""按时间戳和逐图归档独立核验 VART 输出轮换。只用标准库，离线执行。"""
from pathlib import Path
import csv,statistics,collections,sys,re
from review_stream import ROOT,REPORT,PRIV,read,close,ident,p95,original
from aggregate_board import digest,csv_file

MODES={'copy2':(2,1,2,False),'direct2':(2,1,2,True),'direct1':(1,1,2,True),
       'direct3':(3,1,2,True),'order3':(3,2,3,True)}
STAMPS=('entered','picked','loaded','ready','dispatch','returned','handed','decoding','decoded','published')
SEGMENTS=('read_ms','preprocess_ms','model_ms','snapshot_ms','postprocess_ms',
          'response_ms','queue_ms','release_ms')


# 〔原第 14 行〕C11 方案先核对编译器参数、256 条候选摘要和预检计时，再进入整帧比较。
def native_check(base,log,frames,reference):
    """独立核对 C11 编译、两阈值的 NMS 前候选及归档身份。"""
    build=log['native_build']
    if (build['source_sha256']!=log['candidate_source_sha256'] or build['machine']!=log['machine']
            or not {'-std=c11','-fno-fast-math','-ffp-contract=off'}.issubset(build['flags'])):
        raise ValueError('unsupported floating point build')
    source=base/'proposals.csv'
    if digest(source)!=log['proposals_sha256'] or log['audit_frames']!=128:
        raise ValueError('missing native audit')
    with source.open(encoding='utf-8-sig',newline='') as fp:rows=list(csv.DictReader(fp))
    if len(rows)!=256 or [t['confidence'] for t in log['raw_results']]!=[.001,.25]:
        raise ValueError('incomplete proposal trace')
    checked=[]
    for j,raw in enumerate(log['raw_results']):
        half=rows[j::2]
        conf=raw['confidence']
        # 〔原第 30 行〕同一张图两个阈值各一行。检查图像顺序、点位总数和两路候选字节摘要。
        for i,(row,frame) in enumerate(zip(half,frames)):
            if not (int(row['seq'])==i and int(row['image_id'])==frame['image_id']
                    and float(row['confidence'])==conf and row['first']==['np','c'][i%2]
                    and row['numpy_sha']==row['native_sha'] and re.fullmatch('[0-9a-f]{64}',row['native_sha'])):
                raise ValueError('raw proposals not identical')
            n=int(row['count'])
            if n<0 or n>({'v5s':6300,'v8n':2100}[log['model']]):raise ValueError('invalid box total')
        if raw['images']!=128 or raw['count']!=sum(int(r['count']) for r in half):
            raise ValueError('candidate count mismatch')
        for key,tag in [('np_ms','numpy_ms'),('c_ms','native_ms')]:
            values=[float(row[key]) for row in half]
            if min(values)<0:raise ValueError('negative time')
            for agg,calc in [('mean',statistics.mean),('median',statistics.median),('p95',p95),('max',max)]:
                close(calc(values),raw[tag][agg])
        checked.append(dict(job=reference['job'],run=base.name,model=log['model'],confidence=conf,
                            images=raw['images'],matching_proposals=raw['count'],
                            python_ms=raw['numpy_ms']['mean'],c_ms=raw['native_ms']['mean'],
                            ratio=raw['numpy_ms']['mean']/raw['native_ms']['mean']))
    return checked


# 〔原第 51 行〕仅用标准库核验板端记录，分别处理原始输出轮换试验与 C11 加速对照。
def verify(base,refs,*,native=False,proposals=None):
    log=read(base/('native.json' if native else 'window.json'))
    root=ROOT/'src'
    sources=[('stream_bench.py','stream_source_sha256'),('cpu_nms.c','nms_source_sha256')]
    if native:
        sources.extend([('window_bench.py','window_source_sha256'),('candidate_bench.py','source_sha256'),
                        ('candidates.c','candidate_source_sha256'),('candidates.py','candidate_python_sha256')])
        options={'serial':(0,0,0,False),**MODES}
        modes={key+'_'+tag:options[key] for key in ('serial','copy2','direct2','direct3') for tag in ('np','c')}
    else:
        sources.append(('window_bench.py','source_sha256'))
        modes=MODES
    # 〔原第 63 行〕核验本地源码和板端日志摘要。只接受真实 B4096 的单 DPU 图。
    for name,key in sources:
        if digest(root/name)!=log[key]:raise ValueError('unexpected source '+name)
    orders=[[m for m in modes][::1 if i%2==0 else -1] for i in range(log['repeats'])]
    if [(r['round'],r['mode']) for r in log['results']]!=[(i+1,m) for i,t in enumerate(orders) for m in t]:
        raise ValueError('unexpected benchmark order')
    outputs=log['runtime']['heads']
    nheads={'v5s':3,'v8n':6}[log['model']]
    if len(outputs)!=nheads:raise ValueError('invalid detection heads')
    nbytes={'v5s':535500,'v8n':302400}[log['model']]
    if (log['machine'] not in ('aarch64','arm64') or log['batch']!=1 or log['cv_threads']!=1 or
            log['input_size']!=320 or log['frames']!=128 or log['runtime']['counts']['dpu']!=1):
        raise ValueError('unexpected board/threads/graph')
    if not (log['runtime']['ready'] and log['runtime']['hardware']['arch']=='DPUCZDX8G_ISA1_B4096'):
        raise ValueError('hardware mismatch')
    audit=base/'frames.csv'
    target=base/'packets.jsonl.gz'
    if digest(audit)!=log['csv_sha256'] or digest(target)!=log['packets_sha256']:
        raise ValueError('transferred bytes differ')
    frames=original(target)
    if len(frames)!=128 or ident(frames)!=log['output_sha256']:
        raise ValueError('prediction digest or sample count differs')
    found=[]
    for v in refs:
        if not (v['model_sha256']==log['model_sha256'] and v['input_manifest_sha256']==log['data_sha256']
                and v['model']==log['model'] and v['dataset']=='val128' and v['nms']=='C11' and v['sparse_int8']
                and (v['confidence'],v['iou'],v['max_det'])==(log['confidence'],log['iou'],log['max_det'])):continue
        folder=PRIV/'board_results'/v['run']/v['model']
        pairs=folder/'boxes.jsonl.gz'
        if v['result_sha256']!=digest(pairs) or frames!=original(pairs):
            raise ValueError('stream outputs differ from accepted AP run '+v['run'])
        found.append(v)
    # 〔原第 94 行〕缺少相同模型和相同阈值的 128 图逐帧验收记录，无法确认流水输出，直接拒绝。
    if not found:raise RuntimeError('review the matching 128-frame sparse run before this stream '+base.name)
    reference=found[-1]
    if native:proposals.extend(native_check(base,log,frames,reference))
    vart_order=None
    groups=collections.defaultdict(list)
    with audit.open(encoding='utf-8-sig',newline='') as f:
        for row in csv.DictReader(f):groups[int(row['round']),row['mode']].append(row)
    if len(groups)!=len(log['results']) or len(groups)!=len(modes)*log['repeats']:raise ValueError('incomplete stream')
    if log['runtime']['calls']!=(128 if native else 0)+len(groups)*(len(frames)+log['warmup_images_per_trial']):
        raise ValueError('unaccounted hardware calls')
    results=[]
    for r in log['results']:
        label=r['mode']
        rows=groups.pop((r['round'],label))
        if len(rows)!=128 or r['frames']!=128 or r['output_sha256']!=log['output_sha256']:
            raise ValueError('missing trial result')
        pre,post,count,direct=modes[label]
        if native and label!=r['strategy']+'_'+r['decoder']:raise ValueError('decoder identity')
        if (r['pre_threads'],r['post_threads'],r['output_slots'],r['direct'])!=(pre,post,count,direct):
            raise ValueError('wrong scheduling description')
        if r['input_queue']!=pre or r['user_slot_bytes']!=nbytes*count:
            raise ValueError('invalid queue depth or output allocation')
        if count:
            # 〔原第 117 行〕检测头映射必须是无重复的完整排列，且每轮一致。
            if sorted(r['vart_order'])!=list(range(nheads)):raise ValueError('invalid VART order')
            if vart_order is None:vart_order=r['vart_order']
            if r['vart_order']!=vart_order:raise ValueError('output order changed')
        elif r['vart_order']:raise ValueError('unexpected serial slot')
        out_of_order=0
        pub=[]
        stamps=[]
        for i,(row,frame) in enumerate(zip(rows,frames)):
            if not (int(row['seq'])==i and int(row['image_id'])==frame['image_id'] and
                    int(row['boxes'])==len(frame['boxes']) and row['output_sha256']==ident(frame)):
                raise ValueError('dropped, repeated or mismatched record')
            s=[int(row[k+'_ns']) for k in STAMPS]
            stamps.append(s)
            if min(s)<0 or sorted(s)!=s:raise ValueError('nonmonotonic frame clock')
            a,b,c,d,e,f,g,h,k,j=s
            spans=(c-b,d-c,f-e,g-f,k-h,j-a,(b-a)+(e-d)+(h-g),j-k)
            if int(row['slot'])!=i%max(1,count):raise ValueError('slot is out of rotation')
            for key,duration in zip(SEGMENTS,spans):close(float(row[key]),duration/1e6)
            if i:
                if min(a-stamps[i-1][0],e-stamps[i-1][5])<0:
                    raise ValueError('concurrent DPU transactions or reordered submissions')
                # 〔原第 138 行〕如果某槽下一次运行早于上次解码完成，存在数据竞争，整组记录作废。
                if count and i>=count and e<stamps[i-count][-2]:raise ValueError('slot overwritten before use')
                if not pre and a<stamps[i-1][-1]:raise ValueError('serial frames overlap')
                if post==1 and h<stamps[i-1][-1]:raise ValueError('unexpected decode overlap')
                if k<stamps[i-1][-2]:out_of_order+=1
            pub.append(j)
        if sorted(pub)!=pub or pub[-1]>1e9*r['wall_seconds']:raise ValueError('release order')
        if r['detections']!=reference['detections']:raise ValueError('detection total')
        close(r['first_result_ms'],pub[0]/1e6)
        close(r['wall_fps'],128/r['wall_seconds'])
        close(r['cpu_pct_one_core'],100*r['process_seconds']/r['wall_seconds'])
        intervals=[(y-x)/1e6 for x,y in zip(pub,pub[1:])]
        close(r['interval_ms']['p95'],p95(intervals))
        for key in SEGMENTS:
            t=[float(v[key]) for v in rows]
            for stat,val in [('mean',statistics.mean(t)),('median',statistics.median(t)),('p95',p95(t)),('max',max(t))]:
                close(val,r['timing_ms'][key][stat])
        # 独立计算最大发生的预处理并行数与后处理并行数。起止同一时刻按先结束再进入处理。
        # 〔原第 155 行〕从每帧真实时间戳重建同时运行的工作数，确认未超过设置。处理同一时刻时先减后加。
        def peak(i,j):
            updates=sorted([(s[i],1) for s in stamps]+[(s[j],-1) for s in stamps])
            current=largest=0
            for _,diff in updates:
                current+=diff
                largest=max(largest,current)
            return largest
        pre_peak,post_peak=peak(1,3),peak(7,8)
        if pre_peak>max(1,pre) or post_peak>max(1,post):raise ValueError('worker limits violated')
        pre_hits=post_hits=0
        for i,s in enumerate(stamps[:-1]):
            pre_hits+=int(any(max(t[1],s[4])<min(t[3],s[-1]) for t in stamps[i+1:i+pre+1]))
            t=stamps[i+1]
            post_hits+=int(max(s[7],t[4])<min(s[8],t[5]))
        detail=dict(run=base.name,model=log['model'],job=reference['job'],mode=label,round=r['round'],
                    reference_run=reference['run'],exact_images=128,boxes=reference['detections'],AP=reference['AP_points'],
                    wall_fps=r['wall_fps'],cpu_pct_one_core=r['cpu_pct_one_core'],seconds=r['wall_seconds'],
                    cpu_seconds=r['process_seconds'],first_ms=pub[0]/1e6,interval_ms=statistics.mean(intervals),
                    interval_p95_ms=p95(intervals),response_p95_ms=r['timing_ms']['response_ms']['p95'],
                    peak_rss_mib=r['after']['VmHWM']/1024,overlaps_input_vs_compute=pre_hits,
                    overlaps_post_vs_next_model=post_hits,out_of_order=out_of_order,
                    peak_pre=pre_peak,peak_post=post_peak,user_bytes=r['user_slot_bytes'])
        detail.update({key:r['timing_ms'][key]['mean'] for key in SEGMENTS})
        results.append(detail)
    if groups:raise ValueError('unexpected extra trials')
    return results


# 〔原第 183 行〕用所有轮次总帧数除以总墙钟时间。响应时间逐帧统计，与发布间隔分别保留。
def main():
    refs=read(REPORT/'arm_dpu_metrics.json')['runs']
    trials=[]
    native=sys.argv[1:]==['--native']
    if not native and sys.argv[1:]:raise ValueError('unknown argument')
    prefix='native' if native else 'window'
    proposals=[]
    for f in sorted((PRIV/'board_results').glob(prefix+'_*/'+prefix+'.json')):
        trials.extend(verify(f.parent,refs,native=native,proposals=proposals))
    if not trials:raise FileNotFoundError('no completed physical stream trials')
    csv_file(REPORT/(prefix+'_trials.csv'),trials)
    if proposals:csv_file(REPORT/'native_proposals.csv',proposals)
    groups=collections.defaultdict(list)
    for trial in trials:groups[trial['run'],trial['mode']].append(trial)
    pooled=[]
    for (run,mode),data in groups.items():
        t=data[0]
        result={k:t[k] for k in ('job','model','mode','run','reference_run','AP')}
        wall=sum(r['seconds'] for r in data)
        result.update(frames=128*len(data),repeated=len(data),same_128_each_time=True,
                     throughput_fps=128*len(data)/wall,
                     process_one_core_pct=100*sum(r['cpu_seconds'] for r in data)/wall,
                     peak_rss_mib=max(r['peak_rss_mib'] for r in data),
                     response_ms=statistics.mean(r['response_ms'] for r in data),
                     largest_round_p95_ms=max(r['response_p95_ms'] for r in data),
                     queue_ms=statistics.mean(r['queue_ms'] for r in data),
                     model_ms=statistics.mean(r['model_ms'] for r in data),
                     min_trial_fps=min(r['wall_fps'] for r in data),
                     max_trial_fps=max(r['wall_fps'] for r in data),
                     postprocess_ms=statistics.mean(r['postprocess_ms'] for r in data),
                     snapshot_ms=statistics.mean(r['snapshot_ms'] for r in data),
                     release_ms=statistics.mean(r['release_ms'] for r in data),
                     out_of_order=sum(r['out_of_order'] for r in data),
                     peak_pre=max(r['peak_pre'] for r in data),peak_post=max(r['peak_post'] for r in data),
                     slot_bytes=data[0]['user_bytes'],
                     overlap_inputs=sum(r['overlaps_input_vs_compute'] for r in data),
                     overlap_post=sum(r['overlaps_post_vs_next_model'] for r in data))
        pooled.append(result)
    csv_file(REPORT/(prefix+'_modes.csv'),pooled)
    for x in pooled:print(x['job'],x['mode'],'FPS %.2f resp %.2f P95max %.2f CPU %.1f%% RSS %.1f MiB'%tuple(
        x[k] for k in ('throughput_fps','response_ms','largest_round_p95_ms','process_one_core_pct','peak_rss_mib')))


if __name__=='__main__':main()
