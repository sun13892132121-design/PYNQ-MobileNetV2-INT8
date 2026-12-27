"""用板端原始时标验证一核 DPU 三种运行方式。重建的是实际区间，不推断 PL 内部时序。"""
import json
import math
import random
import hashlib
from check_frontends import BENCH,REPORT,read,read_rows,sha,reference
import numpy as np

MODES={'serial':'串行','thread':'线程预取','process':'进程预取'}
DATA=[('dpu_pipe_full',1760,2),('dpu_pipe1',64,4)]


def require(ok,message):
    if not ok:
        raise ValueError('流水记录不符，'+message)


def close(actual,expected,what):
    require(math.isfinite(actual) and math.isclose(actual,expected,rel_tol=1e-9,abs_tol=1e-9),what)


def ns(row,key):
    v=float(row[key])
    require(v>=0 and math.isfinite(v),'负数或非有限值 '+key)
    t=round(v*1e6)
    close(v,t/1e6,key)
    return t


def frame(row):
    a=int(row['start_ns'])
    b=a+ns(row,'read_ms')
    c=b+ns(row,'preprocess_ms')
    d=c+ns(row,'queue_ms')
    f=int(row['end_ns'])
    e=f-ns(row,'postprocess_ms')
    require(d<e and f-a==ns(row,'response_ms') and f-b==ns(row,'after_read_ms'),'单帧时标')
    require(ns(row,'copy_in_ms')+ns(row,'copy_out_ms')==ns(row,'copy_ms'),'复制时标')
    require(ns(row,'model_ms')==ns(row,'submit_ms')+ns(row,'wait_ms'),'VART 时标')
    require(e-d>=ns(row,'model_ms')+ns(row,'copy_ms'),'调用区间')
    return a,b,c,d,e,f


def spans(entries,mode):
    require(len(entries)>=2 and mode in MODES,'模式或样本')
    total=overlap=0
    for i,(a,b,c,d,e,f) in enumerate(entries):
        require(a<=b<=c<=d<e<=f,'时间倒退')
        total+=c-a
        if i:
            first,_,sent,prev,done,finish=entries[i-1]
            require(a>=sent and d>=finish,'生产者或消费者并发重入')
            if mode=='serial':
                require(a>=finish,'串行模式交叠')
            if i>=2:
                require(a>=entries[i-2][4],'前端提前覆盖同槽输入')
            overlap+=max(0,min(done,c)-max(prev,a))
    require(total>0 and 0<=overlap<=total,'交叠量')
    return total,overlap


def active_times(marks,wall_ns):
    events=sorted((time,delta) for entry in marks for time,delta in ((entry[0],1),(entry[-1],-1)))
    elapsed=[0,0,0,0]
    prev=events[0][0]
    active=0
    for t,delta in events:
        elapsed[active]+=t-prev
        active+=delta
        require(0<=active<=3,'预取在途数量')
        prev=t
    require(active==0 and sum(elapsed)<=wall_ns,'整轮经过时长')
    elapsed[0]+=wall_ns-sum(elapsed)
    require(sum(n*v for n,v in enumerate(elapsed))==sum(r[-1]-r[0] for r in marks),'在途数量积分')
    return elapsed


def audit_pass(folder,mode,trial,record,truth,refs,expected):
    root=folder/(mode+str(trial))
    rows=read_rows(root/'frames.csv')
    energy=read(root/'energy.json')
    n=len(refs)
    require(len(rows)==n==record['frames']==energy['frames'],'帧数')
    require(record['samples']==energy['samples'],'功耗采样数')
    close(energy['mean_W'],record['mean_W'],'平均功耗')
    close(n/energy['joules'],record['frames_per_joule'],'能耗')
    require(record['mode']==mode and record['trial']==trial,'轮次')
    for i,(r,ref) in enumerate(zip(rows,refs)):
        require(int(r['index'])==i and int(r['trial'])==trial,'帧顺序')
        require(r['path']==ref['path'] and r['label']==ref['label'],'标注或序号')
    scores=np.array([[int(r['score_'+str(k)]) for k in range(19)] for r in rows],dtype=np.int64)
    require(scores.shape==expected.shape and np.array_equal(scores,expected),'原始整数输出变化')
    require(np.array_equal(scores.argmax(axis=1),[int(row['prediction']) for row in rows]),'Top-1 索引')
    correct=int(np.count_nonzero(scores.argmax(axis=1)==truth))
    require(record['exact']==scores.size and correct==record['predictions_correct'],'汇总精度')
    marks=list(map(frame,rows))
    first=marks[0][0]
    span_ns=marks[-1][-1]-first
    total,shared=spans(marks,mode)
    wall_ns=round(record['wall_s']*1e9)
    require(span_ns<=wall_ns and span_ns>0,'整轮计时')
    close(n/record['wall_s'],record['wall_fps'],'整轮吞吐')
    response=np.array([(f-a)/1e6 for a,b,c,d,e,f in marks])
    close(float(response.mean()),record['response_ms']['mean'],'响应均值')
    close(float(np.percentile(response,95)),record['response_ms']['p95'],'响应 P95')
    timeline=[[t-first for t in mark] for mark in marks]
    raw_sha=hashlib.sha256(scores.astype(np.int8).tobytes()).hexdigest()
    info=dict(mode=mode,trial=trial,images=n,correct=correct,scores_verified=int(scores.size),
              source_csv_sha256=sha(root/'frames.csv'),raw_scores_sha256=raw_sha,
              wall_ns=wall_ns,active_frame_ns=active_times(marks,wall_ns),front_ns=total,overlap_ns=shared,
              frame_span_ns=span_ns,setup_ms=record['start_producer_ms'],
              sample_count=energy['samples'],power_W=energy['mean_W'],joules=energy['joules'],
              power_method=energy['method'],energy_sha256=sha(root/'energy.json'))
    return info,timeline,rows


def verify(folder_name,n,trials,reference_set):
    frozen,replay,raw,all_rows=reference_set
    folder=BENCH/folder_name
    summary=read(folder/'summary.json')
    d=summary['device']
    require(d['tag']=='dpu19' and d['sha256']==frozen['model_sha256'],'模型摘要')
    require(d['arch']==frozen['target'] and d['fingerprint']==frozen['fingerprint'] and d['cores']==1,'DPU 目标')
    require(d['input']['fix']==frozen['input_fix'] and d['outputs'][0]['fix']==frozen['output_fix'],'量化参数')
    require(summary['images']==n and summary['seed']==26021 and summary['batch']==1 and summary['warmup']==5,'样本设置')
    require(len(summary['passes'])==trials*len(MODES) and summary['runner_calls']==n*trials*len(MODES)+5,'提交次数')
    indices=list(range(1760)) if n==1760 else random.Random(26021).sample(range(1760),n)
    refs=[all_rows[i] for i in indices]
    truth=np.array([int(r['label']) for r in refs])
    expected=raw[indices]
    target_sha=hashlib.sha256(expected.tobytes()).hexdigest()
    run_order=[(mode,t) for t in range(1,trials+1) for mode in list(MODES)[::1 if t%2 else -1]]
    require([(r['mode'],r['trial']) for r in summary['passes']]==run_order,'未按正反顺序执行')
    archive=dict(source=folder_name,summary_sha256=sha(folder/'summary.json'),images=n,rounds=trials,
                 model_sha256=frozen['model_sha256'],xir_sha256=replay['xir_sha256'],
                 expected_raw_sha256=target_sha,correct_per_pass=int((expected.argmax(axis=1)==truth).sum()),
                 runner_calls=summary['runner_calls'],warmup=summary['warmup'],init_ms=summary['init_ms'],
                 passes=[],pooled={})
    data={}
    for mode in MODES:
        runs=[x for x in summary['passes'] if x['mode']==mode]
        measures=[]
        group=[]
        traces=[]
        for row in runs:
            info,timeline,frames=audit_pass(folder,mode,row['trial'],row,truth,refs,expected)
            require(info['raw_scores_sha256']==target_sha,'原始整型摘要')
            archive['passes'].append(info)
            measures.extend(frames)
            group.append(info)
            traces.append(timeline)
        data[mode]=traces
        pooled=summary['pooled'][mode]
        count=n*trials
        require(pooled['frames']==count and pooled['exact']==19*count,'模式总计')
        wall=sum(r['wall_ns'] for r in group)/1e9
        rate=count/wall
        close(rate,pooled['fps'],'吞吐')
        stages={}
        for key,v in pooled['stages'].items():
            x=np.array([float(r[key]) for r in measures])
            close(float(x.mean()),v['mean'],key+' 均值')
            close(float(np.percentile(x,95)),v['p95'],key+' P95')
            stages[key]=dict(mean=v['mean'],p95=v['p95'])
        next_gap=np.array([(now[3]-prev[5])/1e6 for run in traces for prev,now in zip(run,run[1:])])
        slot_gap=np.array([(now[0]-prev[4])/1e6 for run in traces for prev,now in zip(run,run[2:])])
        wrapper=np.array([(frame[4]-frame[3])/1e6 for run in traces for frame in run])
        next_ms=float(next_gap.mean())
        hw_ms=float(wrapper.mean())
        slot_ms=float(slot_gap.mean()) if mode!='serial' else None
        prep_early=float(sum(c[0]<p[5] for run in traces for p,c in zip(run,run[2:]))/len(slot_gap)) if mode!='serial' else None
        sample_ms=1000*wall/count
        extra_ms=sample_ms-hw_ms-stages['postprocess_ms']['mean']-next_gap.sum()/count
        require(extra_ms>=0,'整轮计时分解失配')
        external_ms=sum((r['wall_ns']-r['frame_span_ns']+(run[0][3]-run[0][0]))/1e6
                        for r,run in zip(group,traces))/count
        close(extra_ms,external_ms,'首尾及循环开销')
        occupancy=[sum(r['active_frame_ns'][k] for r in group)*1e-9/wall for k in range(4)]
        close(sum(i*x for i,x in enumerate(occupancy)),rate*stages['response_ms']['mean']/1000,'平均在途帧数')
        total=sum(r['front_ns'] for r in group)
        shared=sum(r['overlap_ns'] for r in group)
        setup=sum(r['setup_ms'] for r in group)/trials
        joules=sum(r['joules'] for r in group)
        archive['pooled'][mode]=dict(fps=rate,cycle_ms=1000/rate,stages=stages,
            setup_ms=setup,frames=count,checked_scores=count*19,wall_s=wall,
            wrapper_ms=hw_ms,next_before_call_ms=next_ms,bookend_ms=float(extra_ms),
            gap_per_frame_ms=float(next_gap.sum()/count),same_slot_restart_ms=slot_ms,
            same_slot_before_decode_finished=prep_early,
            front_ms=total/1e6/count,overlap_ms=shared/1e6/count,overlap_pct=100*shared/total,
            inflight_fraction=occupancy,inflight_mean=rate*stages['response_ms']['mean']/1000,
            energy_mJ_per_image=1000*joules/count)
    return archive,data


def main():
    ref=reference()
    all_results={}
    for source,n,repeats in DATA:
        results,tracks=verify(source,n,repeats,ref)
        if n==1760:
            write_timeline(results,tracks)
        all_results[source]=results
        print(source,'calls',results['runner_calls'],'matching scores',sum(x['scores_verified'] for x in results['passes']))
        print([(key,round(row['fps'],3),round(row['overlap_pct'],4)) for key,row in results['pooled'].items()])
    (REPORT/'pipeline_audit.json').write_text(json.dumps(all_results,indent=2,allow_nan=False,ensure_ascii=False)+'\n',encoding='utf8')
    write_report(all_results)


def write_report(all_results):
    full=all_results['dpu_pipe_full']
    sample=all_results['dpu_pipe1']
    x=full['pooled']
    a,b,c=(x[k] for k in MODES)
    verified=sum(row['checked_scores'] for row in x.values())
    verified_small=sum(row['checked_scores'] for row in sample['pooled'].values())
    md=['# 两个输入槽怎样让一个 DPU 持续工作','',
        '[查看实测时间轴](pipeline.html) · [核对汇总数字](pipeline_audit.json) · '
        '[板端源程序](../../15_Benchmark/stream_dpu.py) · [独立复核程序](../tools/check_pipeline.py)','',
        f"在同一颗 B4096、batch 1、同一份正式量化模型上，进程预取将整轮吞吐从 {a['fps']:.2f} 提高到 "
        f"{c['fps']:.2f} 帧/秒（+{100*(c['fps']/a['fps']-1):.2f}%），"
        f"而单帧平均响应从 {a['stages']['response_ms']['mean']:.3f} ms 增加到 {c['stages']['response_ms']['mean']:.3f} ms。"
        "连续视频要看每秒完成的帧数。用户偶尔上传单张图时，更应关心收到该张结果的时间。",'',
        '## 一、相同输入、不同提交方式','',
        '每种方式运行两遍全部 1,760 张原图。第一轮按串行、线程、进程执行，第二轮反向。计时段从开始组织请求到本轮全部后处理完成，'
        '包括逐帧读取 ZIP、解码、预处理、排队、VART 调用、复制及分类。初始化、5 张预热和建立生产者的耗时另计。'
        '表内吞吐按两轮总帧数除以两轮总时间计算，P95 对两轮所有样本共同取分位数。','',
        '| 模式 | 吞吐 FPS | 单帧周期 ms | 平均响应 ms | 响应 P95 ms | 平均排队 ms | 平均 VART ms | 每帧能耗 mJ |',
        '| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |']
    for key,name in MODES.items():
        p=x[key]
        s=p['stages']
        md.append(f"| {name} | {p['fps']:.2f} | {p['cycle_ms']:.3f} | {s['response_ms']['mean']:.3f} | "
                  f"{s['response_ms']['p95']:.3f} | {s['queue_ms']['mean']:.3f} | {s['model_ms']['mean']:.3f} | "
                  f"{p['energy_mJ_per_image']:.2f} |")
    md+=['',f"每次均有 {full['correct_per_pass']:,}/1,760 张分类正确。与同一个 [PC 量化图重放基准](final128/holdout_replay.json) "
        f"按样本索引、类别和原始 INT8 数值核对，三种方式共两轮的 {verified:,}/{verified:,} 个分数全部相同。"
        f"另有按种子 26021 抽样的 64 张，三种方式各四轮，{verified_small:,}/{verified_small:,} 个分数相同。"
        f"全量 Runner 调用数 {full['runner_calls']:,} = 5 次预热 + {len(MODES)*full['rounds']*full['images']:,} 次单帧调用。",'',
        '每帧能耗按 INA260 U14 两轮积分的焦耳数相加再除以总帧数，含板上该通道静态负载。该通道不能用来单独量化 PL 功耗或插座总功耗。'
        '串行模式是本组实验内的同期对照。另一次[前处理对照](FRONTEND_PATHS.md)的 147.96 FPS 来自独立计时，使用场景相同，样本轮次不同。','',
        '## 二、吞吐提高的时间从哪里来','',
        '从实际读图到当前帧分类完成的间隔叫响应时间。连续运行每帧均摊的整轮耗时叫每帧周期。'
        '后者按时间先后分成四段，下表所有列为毫秒/帧。','',
        '| 模式 | 硬件调用区间 | 归还槽位和后处理 | 本帧结束到下次调用 | 轮次首尾开销 | 每帧周期 |',
        '| --- | ---: | ---: | ---: | ---: | ---: |']
    for key,name in MODES.items():
        p=x[key]
        md.append(f"| {name} | {p['wrapper_ms']:.4f} | {p['stages']['postprocess_ms']['mean']:.4f} | "
                  f"{p['gap_per_frame_ms']:.4f} | {p['bookend_ms']:.4f} | {p['cycle_ms']:.4f} |")
    md+=['',
        f"串行改为进程预取，前一帧分类结束到下一次硬件调用之间的间隔每帧缩短 "
        f"{a['gap_per_frame_ms']-c['gap_per_frame_ms']:.3f} ms。硬件调用和后处理合计每帧增加 "
        f"{c['wrapper_ms']+c['stages']['postprocess_ms']['mean']-a['wrapper_ms']-a['stages']['postprocess_ms']['mean']:.3f} ms。"
        f"合并首尾开销后每帧净省 {a['cycle_ms']-c['cycle_ms']:.3f} ms。"
        '这次提速主要来自提前准备输入。VART 的计时包含传输和调度，无法从这些数据分离出纯 PL 计算时间。','',
        '看 [Experiment.run](../../15_Benchmark/stream_dpu.py#L112) 的实际时间戳。'
        '以 a、b、c、d、e、f 分别表示开始读图、读完、预处理结束、调用硬件、调用返回和完成分类。'
        '图中各段长度直接由板端保存的纳秒时标和每段毫秒数恢复。离线程序检查时间严格对齐、同一个执行器不重入、槽位不提前覆盖。','',
        '- 本帧响应时间为 fᵢ − aᵢ，排队及调度为 dᵢ − cᵢ。',
        '- 硬件调用区间为 eᵢ − dᵢ，包含 Python 封装、复制和 VART。表中的 VART 是该区间的子集。',
        '- 连续两次调用之间，前一帧后处理为 fᵢ − eᵢ，后续间隔为 dᵢ₊₁ − fᵢ。间隔按总帧数分摊。',
        '- 轮次首尾开销含启动计时到第一帧准备好并提交前的时间，以及最后一个结果到结束计时之间的开销。','',
        '## 三、输入槽只有两个，为什么偶尔能看到三帧','',
        '输入形状为 1 × 256 × 256 × 3，每元素 1 字节。一块输入槽占 192 KiB，两块共 384 KiB。'
        '第 i 帧的硬件调用返回并复制输出后，程序先将槽位归还，再做输出解码。第 i+2 帧可开始复用该槽。'
        '此时第 i+1 帧在另一个槽里准备或排队，第 i 帧只剩结果后处理。三帧均在途，但推理仍由一个执行器逐帧完成。','',
        '| 模式 | 平均在途帧数 | 0 帧时间 | 1 帧时间 | 2 帧时间 | 3 帧时间 |',
        '| --- | ---: | ---: | ---: | ---: | ---: |']
    for key,name in MODES.items():
        p=x[key]
        md.append(f"| {name} | {p['inflight_mean']:.4f} | "+' | '.join(f'{z*100:.3f}%' for z in p['inflight_fraction'])+' |')
    md+=['',
        '将每帧存续时间的起点计 +1、终点计 −1，按时标顺序计算不同在途数量的累计时间。'
        '另按总响应时长除以总计时验证，得到同一结果。'
        f"进程预取平均在途数为 {c['fps']:.3f} 帧/秒 × {c['stages']['response_ms']['mean']*1e-3:.6f} 秒 ≈ {c['inflight_mean']:.4f}。",'',
        f"在进程模式，{100*c['same_slot_before_decode_finished']:.2f}% 的同槽复用在上一张使用该槽的帧解码完成前就开始读取。"
        f"线程模式中该值为 {100*b['same_slot_before_decode_finished']:.2f}%。"
        f"只计算前端与紧邻上一帧硬件调用的重叠，进程模式为 {c['overlap_pct']:.2f}%，线程模式为 {b['overlap_pct']:.2f}%。"
        '进程可以更早开始准备下一次输入，并与其他步骤重叠。因此单看与上一帧硬件调用重叠的比例会低估其整体收益。','',
        '## 四、短任务怎样选择','',
        f"该批记录的模型初始化为 {full['init_ms']:.1f} ms。串行准备平均 {a['setup_ms']:.1f} ms，线程准备 {b['setup_ms']:.1f} ms，"
        f"进程准备 {c['setup_ms']:.1f} ms。这部分成本由整批分摊，不能加到每帧上。常驻服务应复用已初始化的执行器和前端。"
        '单图展示建议保留直写路径，长流可以在控制排队深度的前提下使用进程预取。上述结果来自 ZIP 输入，不含摄像头采集、网络和界面显示时间。','',
        '在 PC 项目的 '+chr(96)+'06_Vitis_AI'+chr(96)+' 目录运行 '+chr(96)+'python -B -X utf8 tools/check_pipeline.py'+chr(96)+
        ' 重新生成本页和离线时间轴。需要正式模型档案、已冻结的 XIR 重放结果及板端原始帧表。','']
    (REPORT/'PIPELINE.md').write_text('\n'.join(md),encoding='utf8')


def write_timeline(results,tracks):
    content=dict(n=results['images'],modes=MODES,metrics=results['pooled'],tracks=tracks)
    template=(REPORT.parent/'src/pipeline_template.html').read_text(encoding='utf8')
    payload=json.dumps(content,separators=(',',':'),ensure_ascii=False,allow_nan=False)
    require(template.count('%%DATA%%')==1 and '<' not in payload,'时间轴占位')
    (REPORT/'pipeline.html').write_text(template.replace('%%DATA%%',payload),encoding='utf8')


if __name__=='__main__':
    main()
