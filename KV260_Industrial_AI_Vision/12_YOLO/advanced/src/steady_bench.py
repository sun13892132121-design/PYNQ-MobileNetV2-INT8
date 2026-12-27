"""串行、双预读、三预读三种持续文件输入测试。仅运行 open_v8f32 和 open_v5f32。

每种模式连续处理同样的 128 张 COCO 图片八遍。只有 128 张独立样本。
不预读压缩字节、不缓存推理结果、不跳帧。每次从文件读取并核对 SHA-256。
每帧返回完整 Python 检测框，和串行参考逐值比较后释放，本进程只保留每张图片一个参考结果。
"""
import argparse,csv,gzip,json,os,platform,sys,time,uuid
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

if __name__=='__main__':
    os.umask(0o077)
    os.environ.update(OMP_NUM_THREADS='1',OPENBLAS_NUM_THREADS='1',MKL_NUM_THREADS='1',
                      KVI_C_NMS='1',KVI_SPARSE='1')

import numpy as np
import cv2
import stream_bench as stream
import window_bench as window
import candidates
from stream_bench import (CLOCK,CONF,IOU,HERE,ResearchDetector,sha256,system_state,
                          to_records,sample,statistics,digest)

JOBS={'v5s':'open_v5f32','v8n':'open_v8f32'}
MODES={'serial_c':0,'direct2_c':2,'direct3_c':3}
TRACE=('entered','picked','loaded','ready','dispatch','returned','handed','decoding','decoded','published')
STAGES=('read_ms','preprocess_ms','model_ms','handoff_ms','postprocess_ms',
        'check_ms','queue_ms','response_ms')


def resources():
    # 不修改时钟、风扇或驱动。Linux 未提供某路温度时省略该路，绝不填 0。
    state=system_state()
    if sys.platform=='linux':
        for line in Path('/proc/meminfo').read_text(encoding='ascii').splitlines():
            words=line.split()
            if words and words[0] in ('CmaFree:','MemAvailable:') and words[-1]=='kB':
                state[words[0][:-1]]=int(words[1])
    return state


def output_bank(runner):
    # 保持已验证的输出头映射和旋转顺序，仅在构造两个独立解码器时使用 C11 版本。
    factory=window.SparseDecoder
    try:
        window.SparseDecoder=candidates.CandidateDecoder
        return window.Slots(runner,2,True)
    finally:
        window.SparseDecoder=factory


def trial(detector,images,src,reference,mode,passes):
    workers=MODES[mode]
    width=len(images)
    total=passes*width
    runner=detector.runner
    slots=output_bank(runner) if workers else None
    direct=None if workers else candidates.CandidateDecoder(runner.meta,runner.heads)
    ready=deque()
    pending=deque()
    log=[]
    samples=[]

    def prepare(seq,entered):
        item=images[seq%width]
        picked=CLOCK()
        blob=sample(item,src)
        loaded=CLOCK()
        rgb,inv=detector.preprocess(blob,runner.size)
        if (inv[-2],inv[-1])!=(item['width'],item['height']):
            raise ValueError('unexpected input shape')
        x=runner.prepare(rgb)
        return seq,x,inv,(entered,picked,loaded,CLOCK())

    def finish(seq,inv,stamp,decode):
        decoding=CLOCK()
        boxes=to_records(decode.decode(inv,CONF,IOU,300),runner.meta)
        idx=seq%width
        frame=images[idx]
        out=dict(image_id=frame['id'],sha256=frame['sha256'],boxes=boxes)
        decoded=CLOCK()
        # 比较所有类别、坐标、置信度、框数和排列顺序。检测结果在比较结束后即交还调用者。
        if out!=reference[idx] or seq!=len(log):raise RuntimeError('frame mismatch '+str(seq))
        released=CLOCK()
        log.append(stamp+(decoding,decoded,released))
        if (seq+1)%width==0:
            # 每 128 帧只读采集一次资源。采集耗时仍包含在整轮墙钟，不阻塞调频或调用管理工具。
            samples.append(dict(completed=seq+1,stamp_ns=released-start,
                                process_ns=time.process_time_ns()-cpu,system=resources()))

    def feed(seq):
        ready.append(pre.submit(prepare,seq,CLOCK()))

    pre=ThreadPoolExecutor(max_workers=workers) if workers else None
    post=ThreadPoolExecutor(max_workers=1) if workers else None
    try:
        for group in (pre,post):
            if group:group.submit(int,0).result()
        before=resources()
        cpu=time.process_time_ns()
        start=CLOCK()
        for i in range(min(workers,total)):feed(i)
        for i in range(total):
            if workers:
                # 最多两个写后待读的输出。等槽 i%2 的上一位读者退出后，才能再次提交同一槽。
                if len(pending)>=2:pending.popleft().result()
                seq,x,inv,stamp=ready.popleft().result()
                if i+workers<total:feed(i+workers)
                if seq!=i:raise RuntimeError('unexpected input order')
                decoder,extra=slots.invoke(x,i%2)
                pending.append(post.submit(finish,i,inv,stamp+extra,decoder))
            else:
                seq,x,inv,stamp=prepare(i,CLOCK())
                a=CLOCK()
                runner.forward(x,dequantize=False)
                b=CLOCK()
                finish(seq,inv,stamp+(a,b,b),direct)
        while pending:pending.popleft().result()
        end=CLOCK()
        process=time.process_time_ns()-cpu
        after=resources()
    finally:
        if pre:pre.shutdown(wait=True,cancel_futures=True)
        if post:post.shutdown(wait=True,cancel_futures=True)
    if ready or pending or len(log)!=total or len(samples)!=passes:
        raise RuntimeError('incomplete continuous trial')
    rows=[]
    for i,t in enumerate(log):
        if tuple(sorted(t))!=t or (i and t[-1]<log[i-1][-1]):raise RuntimeError('out-of-order sample')
        a,b,c,d,e,f,g,h,k,j=t
        delta=(c-b,d-c,f-e,g-f,k-h,j-k,(b-a)+(e-d)+(h-g),j-a)
        info=dict(mode=mode,seq=i,pass_no=i//width+1,image_id=images[i%width]['id'],
                  boxes=len(reference[i%width]['boxes']),verified=1)
        info.update({s:'%.6f'%(duration/1e6) for s,duration in zip(STAGES,delta)})
        info.update({s+'_ns':ns-start for s,ns in zip(TRACE,t)})
        rows.append(info)
    wall=(end-start)*1e-9
    cost={field:statistics([float(row[field]) for row in rows]) for field in STAGES}
    cost['response_ms']['p99']=float(np.percentile([float(row['response_ms']) for row in rows],99))
    rec=dict(mode=mode,frames=total,passes=passes,pre_threads=workers,output_slots=2 if slots else 0,
             first_result_ms=rows[0]['published_ns']/1e6,wall_seconds=wall,wall_fps=total/wall,
             cpu_pct_one_core=100*process*1e-9/wall,process_seconds=process*1e-9,
             before=before,after=after,samples=samples,timing_ms=cost,
             checked=total,detections=sum(row['boxes'] for row in rows))
    return rec,rows

def benchmark(obj,images,src,folder,passes=8):
    # 每个独立样本先用冻结 NumPy 路径解码，仍使用相同 C11 NMS。
    # 这 128 次前向与各策略 8 次预热均另计，正式连续区间内不重建模型、不清设备。
    _,_,reference=stream.run_trial(obj,images,src,'serial')
    target=folder/'reference.jsonl.gz'
    with gzip.open(target,'wt',encoding='utf-8',newline='\n') as f:
        for row in reference:f.write(json.dumps(row,allow_nan=False,separators=(',',':'))+'\n')
    stats=[]
    path=folder/'frames.csv'
    with path.open('w',encoding='utf-8',newline='') as f:
        writer=None
        for mode in MODES:
            trial(obj,images[:8],src,reference[:8],mode,1)
            item,rows=trial(obj,images,src,reference,mode,passes)
            if writer is None:
                writer=csv.DictWriter(f,fieldnames=list(rows[0]))
                writer.writeheader()
            writer.writerows(rows)
            f.flush()
            stats.append(item)
            print('STEADY',mode,'checked',item['checked'],'fps',round(item['wall_fps'],3),
                  'response mean/p95/p99',*[round(item['timing_ms']['response_ms'][k],3)
                  for k in ('mean','p95','p99')],flush=True)
            del rows
    return dict(frames_per_trial=len(images)*passes,unique_images=len(images),passes=passes,
                warmup_per_trial=8,output_sha256=digest(reference),reference_sha256=sha256(target),
                csv_sha256=sha256(path),results=stats)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--model',choices=['v8n','v5s'],required=True)
    args=parser.parse_args()
    if sys.platform!='linux' or platform.machine() not in ('aarch64','arm64'):
        raise RuntimeError('KV260 ARM Linux required')
    if HERE.name!=JOBS[args.model]+'_dpu':
        raise ValueError('only the two audited 32-image adaptation bundles are allowed')
    from cpu_nms import load
    load()
    candidates.load()
    src=HERE/'val128'
    manifest=src/'manifest.json'
    asset=json.loads((HERE/'assets.json').read_text(encoding='utf-8'))
    file_hash=sha256(manifest)
    if file_hash!=asset['datasets']['val128']['sha256']:raise ValueError('wrong validation manifest')
    images=json.loads(manifest.read_text(encoding='utf-8'))['images']
    if len(images)!=128 or len({p['id'] for p in images})!=128:raise ValueError('unexpected input count')
    folder=HERE/'results'/('steady_'+args.model+'_'+uuid.uuid4().hex[:12])
    folder.mkdir(parents=True,exist_ok=False)
    print('STEADY_DIR',folder,flush=True)
    start=CLOCK()
    obj=ResearchDetector(args.model,'dpu',threads=1)
    try:
        startup_ms=(CLOCK()-start)/1e6
        runner=obj.runner
        if obj.sparse is None or len(runner.ops)!=1 or runner.ops[0][0]!='dpu':
            raise RuntimeError('one and only one DPU is required')
        data=benchmark(obj,images,src,folder)
        data.update(model=args.model,job=JOBS[args.model],model_sha256=runner.cfg['sha256'],
                    runtime=runner.info,backend=runner.backend,startup_ms=startup_ms)
    finally:
        obj.close()
    sources=('steady_bench.py','window_bench.py','stream_bench.py','cpu_nms.py','cpu_nms.c',
             'candidates.py','candidates.c','sparse_int8.py','postprocess.py','dpu_runtime.py','research_runtime.py')
    data.update(machine=platform.machine(),python=platform.python_version(),numpy=np.__version__,
                opencv=cv2.__version__,cv_threads=cv2.getNumThreads(),data_sha256=file_hash,
                source_sha256={name:sha256(HERE/name) for name in sources},
                native_build=json.loads((candidates.FOLDER/'build.json').read_text(encoding='utf-8')),
                input_size=320,batch=1,confidence=CONF,iou=IOU,max_det=300,
                clock='monotonic perf_counter_ns',process_clock='process_time_ns',
                elapsed_definition='admission of first JPEG to final in-memory detections, read+SHA+compare+probes',
                response_definition='admission to complete boxes, including queues and numerical comparison',
                excluded='model loading, reference run, warmup, display, network, writing results to disk')
    (folder/'steady.json').write_text(json.dumps(data,allow_nan=False,indent=1),encoding='utf-8')
    print('STEADY_OK',data['output_sha256'],flush=True)


if __name__=='__main__':main()
