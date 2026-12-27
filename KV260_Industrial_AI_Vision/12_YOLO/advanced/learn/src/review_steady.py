"""独立核验三条 1024 帧文件通路。逐帧重算延迟、区间吞吐、排队和资源记录。"""
import csv,collections,math,statistics
from review_stream import ROOT,REPORT,PRIV,read,digest,ident,original,csv_file,close,p95

SOURCES={'steady_bench.py','window_bench.py','stream_bench.py','cpu_nms.py','cpu_nms.c',
         'candidates.py','candidates.c','sparse_int8.py','postprocess.py','dpu_runtime.py','research_runtime.py'}
JOBS={'v5s':'open_v5f32','v8n':'open_v8f32'}
MODES={'serial_c':0,'direct2_c':2,'direct3_c':3}
LABELS=('entered','picked','loaded','ready','dispatch','returned','handed','decoding','decoded','published')
STAGES=('read_ms','preprocess_ms','model_ms','handoff_ms','postprocess_ms',
        'check_ms','queue_ms','response_ms')


# 〔原第 14 行〕先对照正式 AP 归档、全部程序摘要、DPU 配置及 3224 次硬件调用，避免错用其他模型。
def identity(folder,log,refs):
    if (log['machine'] not in ('aarch64','arm64') or log['batch']!=1 or log['cv_threads']!=1
            or log['input_size']!=320 or log['job']!=JOBS[log['model']]
            or (log['confidence'],log['iou'],log['max_det'])!=(.001,.7,300)):
        raise ValueError('invalid graph or inference settings')
    if (log['frames_per_trial'],log['passes'],log['unique_images'],log['warmup_per_trial'])!=(1024,8,128,8):
        raise ValueError('invalid frame count')
    runtime=log['runtime']
    if (runtime['calls']!=128+3*(1024+8) or not runtime['ready'] or runtime['counts']['dpu']!=1
            or runtime['hardware']['arch']!='DPUCZDX8G_ISA1_B4096'):
        raise ValueError('unexpected hardware or number of calls')
    expected={name:digest(ROOT/'src'/name) for name in SOURCES}
    if expected!=log['source_sha256'] or log['native_build']['source_sha256']!=expected['candidates.c']:
        raise ValueError('different software')
    if not {'-std=c11','-fno-fast-math','-ffp-contract=off'}.issubset(log['native_build']['flags']):
        raise ValueError('unexpected compiler configuration')
    raw=folder/'reference.jsonl.gz'
    if digest(raw)!=log['reference_sha256'] or digest(folder/'frames.csv')!=log['csv_sha256']:
        raise ValueError('transfer checksum')
    frames=original(raw)
    if len(frames)!=128 or ident(frames)!=log['output_sha256'] or len({f['image_id'] for f in frames})!=128:
        raise ValueError('invalid local reference')
    for r in refs:
        if (r['job']!=log['job'] or r['dataset']!='val128' or not r['sparse_int8'] or r['nms']!='C11'
                or r['model_sha256']!=log['model_sha256'] or r['input_manifest_sha256']!=log['data_sha256']
                or (r['confidence'],r['iou'],r['max_det'])!=(.001,.7,300)):continue
        path=PRIV/'board_results'/r['run']/r['model']/'boxes.jsonl.gz'
        if digest(path)!=r['result_sha256'] or original(path)!=frames:
            raise ValueError('archived AP reference mismatch')
        return r,frames
    raise ValueError('missing matching AP reference')


# 〔原第 47 行〕检查一个模式的 1024 行时钟和结果。重复图片允许，相同编号缺失或乱序不允许。
def check_trace(selected,frames,workers):
    trace=[]
    for i,row in enumerate(selected):
        item=frames[i%128]
        if (int(row['seq'])!=i or int(row['pass_no'])!=i//128+1 or int(row['verified'])!=1
                or int(row['image_id'])!=item['image_id'] or int(row['boxes'])!=len(item['boxes'])):
            raise ValueError('incomplete or reordered results')
        stamps=[int(row[key+'_ns']) for key in LABELS]
        if min(stamps)<0 or sorted(stamps)!=stamps:raise ValueError('invalid trace')
        a,b,c,d,e,f,g,h,k,j=stamps
        expected=(c-b,d-c,f-e,g-f,k-h,j-k,(b-a)+(e-d)+(h-g),j-a)
        for key,t in zip(STAGES,expected):close(float(row[key]),t/1e6)
        if i and (a<trace[-1][0] or e<trace[-1][5] or h<trace[-1][-1]):
            raise ValueError('unordered submission, DPU overlap or unordered decoder output')
        if i and not workers and a<trace[-1][-1]:raise ValueError('serial overlap')
        # 〔原第 62 行〕如果输出槽在上一位读者结束之前被下一次写入，当前轮所有记录作废。
        if workers and i>=2 and e<trace[-2][-1]:raise ValueError('output collision')
        if workers and i>=workers and a<trace[i-workers][3]:raise ValueError('prefetch exceeds capacity')
        trace.append(stamps)
    return trace


def aggregate(data):
    return {'mean':statistics.mean(data),'median':statistics.median(data),'max':max(data),'p95':p95(data)}


# 〔原第 72 行〕对排序后的固定样本线性插值得到 P99。实验尾部延迟不代表产线可保证的最坏响应。
def p99(data):
    data=sorted(data)
    s=.99*(len(data)-1)
    i=math.floor(s)
    return data[i]+(s-i)*(data[math.ceil(s)]-data[i])


def probes(state):
    result={}
    for k in ['VmHWM','VmRSS','CmaFree','MemAvailable']:
        if k in state:result[k+'_MiB']=state[k]/1024
    result.update({k:v for k,v in state.items() if k.endswith('_C')})
    return result


# 〔原第 87 行〕实际时间戳、按帧阶段和汇总值独立计算。每秒产量用总帧数除以整轮墙钟时间。
def check_trials(folder,refs):
    log=read(folder/'steady.json')
    ref,frames=identity(folder,log,refs)
    rows=collections.defaultdict(list)
    with (folder/'frames.csv').open(encoding='utf-8',newline='') as stream:
        for r in csv.DictReader(stream):rows[r['mode']].append(r)
    if list(rows)!=list(MODES) or [t['mode'] for t in log['results']]!=list(MODES):
        raise ValueError('missing strategy')
    summaries=[]
    segments=[]
    for rec in log['results']:
        mode=rec['mode']
        selected=rows[mode]
        workers=MODES[mode]
        if (len(selected)!=1024 or rec['frames']!=rec['checked'] or rec['checked']!=1024
                or rec['pre_threads']!=workers or rec['output_slots']!=(2 if workers else 0)
                or len(rec['samples'])!=8 or rec['detections']!=ref['detections']*8):
            raise ValueError('incomplete long run')
        trace=check_trace(selected,frames,workers)
        wall=rec['wall_seconds']
        if trace[-1][-1]>1e9*wall:raise ValueError('invalid wall timing')
        close(rec['wall_fps'],1024/wall)
        close(rec['first_result_ms'],trace[0][-1]/1e6)
        close(rec['cpu_pct_one_core'],100*rec['process_seconds']/wall)
        info=dict(job=ref['job'],model=ref['model'],mode=mode,run=folder.name,
                  reference_run=ref['run'],frames=rec['frames'],passes=rec['passes'],unique_images=128,
                  AP=ref['AP_points'],wall_fps=rec['wall_fps'],wall_seconds=wall,
                  cpu_pct_one_core=rec['cpu_pct_one_core'],first_result_ms=rec['first_result_ms'],
                  max_process_rss_mib=rec['after']['VmHWM']/1024)
        for key in STAGES:
            values=[float(t[key]) for t in selected]
            groups=aggregate(values)
            if key=='response_ms':groups['p99']=p99(values)
            for k,val in groups.items():close(rec['timing_ms'][key][k],val)
            info[key]=groups['mean']
            if key=='response_ms':
                info.update(p95_ms=groups['p95'],p99_ms=groups['p99'],worst_ms=groups['max'])
        # 分段统计只在排队和输出的时间戳上切片。板上的任务从未按段重启。
        start=0
        proc=0
        intervals=[]
        # 〔原第 128 行〕将连续输出按每 128 张一个区间切分，检查 CPU 时间和每次统计的完成帧数是否单调。
        for i,s in enumerate(rec['samples']):
            end=(i+1)*128
            t=s['stamp_ns']
            if end!=s['completed'] or trace[end-1][-1]!=t or t<=start or s['process_ns']<proc:
                raise ValueError('invalid segment boundaries')
            v=[float(q['response_ms']) for q in selected[end-128:end]]
            point=dict(job=ref['job'],model=ref['model'],mode=mode,run=folder.name,pass_no=i+1,
                       wall_fps=128e9/(t-start),response_ms=statistics.mean(v),p95_ms=p95(v),worst_ms=max(v),
                       cpu_pct_one_core=100*(s['process_ns']-proc)/(t-start))
            point.update(probes(s['system']))
            intervals.append(point['wall_fps'])
            segments.append(point)
            start,proc=t,s['process_ns']
        info.update(min_interval_fps=min(intervals),max_interval_fps=max(intervals),
                    first_interval_fps=intervals[0],last_interval_fps=intervals[-1])
        summaries.append(info)
    return summaries,segments


# 〔原第 147 行〕分别导出整轮和每个区间的 CSV，后者用于定位进程内存或吞吐变化。
def main():
    refs=read(REPORT/'arm_dpu_metrics.json')['runs']
    entries=[]
    probes_all=[]
    for f in sorted((PRIV/'board_results').glob('steady_*/steady.json')):
        trials,subsets=check_trials(f.parent,refs)
        entries.extend(trials)
        probes_all.extend(subsets)
    if not entries:raise FileNotFoundError('no completed steady test')
    csv_file(REPORT/'steady_modes.csv',entries)
    keys=list(dict.fromkeys(k for row in probes_all for k in row))
    csv_file(REPORT/'steady_segments.csv',[{k:r.get(k,'') for k in keys} for r in probes_all])
    for r in entries:
        print(r['job'],r['mode'],'FPS %.2f response mean/p95/p99 %.2f/%.2f/%.2f ms CPU %.2f%% RSS %.2f MiB'%tuple(
            r[k] for k in ('wall_fps','response_ms','p95_ms','p99_ms','cpu_pct_one_core','max_process_rss_mib')))


if __name__=='__main__':main()
