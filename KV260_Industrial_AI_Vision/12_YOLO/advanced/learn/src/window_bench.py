"""独立复核。对比双槽快照和 VART 输出缓冲轮换，测试低延迟及多工作线程配置。

仅在单 DPU、全部输出为末端有符号 INT8 的 v5s/v8n 研究包内运行。
使用普通用户已有的应用与 C11 NMS。不得和其它硬件任务共享同一张板。
"""
import argparse,csv,gzip,json,os,platform,sys,time,uuid
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from threading import Lock
from pathlib import Path

if __name__=='__main__':
    os.umask(0o077)
    os.environ.update(OMP_NUM_THREADS='1',OPENBLAS_NUM_THREADS='1',MKL_NUM_THREADS='1',
                      KVI_C_NMS='1',KVI_SPARSE='1')

import numpy as np
import cv2
from stream_bench import (CLOCK,CONF,IOU,HERE,ResearchDetector,sha256,system_state,
                          SparseDecoder,to_records,sample,statistics,digest)

# 依次是预处理线程、后处理线程、输出槽数、是否直接交给 VART 填槽。
# copy2 与 direct2 使用相同线程和队列容量，只改变输出写入目标。
# 〔原第 24 行〕两个主对照只改变输出的存放方式。其余三组改变线程数，分别观察吞吐和响应时间。
MODES={'copy2':(2,1,2,False),'direct2':(2,1,2,True),'direct1':(1,1,2,True),
       'direct3':(3,1,2,True),'order3':(3,2,3,True)}
TRACE=('entered','picked','loaded','ready','dispatch','returned','handed','decoding','decoded','published')
SEGMENTS=('read_ms','preprocess_ms','model_ms','snapshot_ms','postprocess_ms',
          'response_ms','queue_ms','release_ms')


class Slots:
    """保持相同的 Runner 和输入，只切换其用户态输出。禁用形状猜测和跨子图写入。"""
    # 〔原第 33 行〕必须同时满足一个 DPU 子图和全部输出末端有符号 INT8。
    # 中间还要喂下游子图的输出不能轮换。
    def __init__(self,runner,count,direct):
        if len(runner.ops)!=1 or runner.ops[0][0]!='dpu':
            raise ValueError('exactly one DPU required')
        op=runner.ops[0]
        self.runner=runner
        # 〔原第 38 行〕缓存原始操作元组。任何硬件异常都会在 finally 中先恢复对象绑定再向外抛出。
        self.original=op
        self.direct=direct
        # VART 绑定顺序由编译图决定，解码头顺序可能与此不同。必须是原缓冲一一对应。
        lookup={id(a):i for i,(a,_) in enumerate(runner.heads)}
        order=[lookup.get(id(src)) for src in op[3]]
        if (len(lookup)!=len(runner.heads) or len(lookup) not in (3,6) or None in order or
                sorted(order)!=list(range(len(lookup)))):
            raise ValueError('VART output tensors must map bijectively onto the decoder heads')
        # 〔原第 46 行〕输入头和检测头可能由不同模块排序。只有数组对象逐一对应、内存不重叠时，
        # 才允许重排。
        for i,(a,_) in enumerate(runner.heads):
            if (a.dtype!=np.int8 or a.ndim!=4 or a.shape[0]!=1 or
                    not a.flags.c_contiguous or not a.flags.writeable):
                raise ValueError('expected writable contiguous batch-one NHWC INT8 output')
            if any(np.shares_memory(a,b) for b,_ in runner.heads[:i]):
                raise ValueError('overlapping output storage')
        self.entries=[]
        self.nbytes=0
        # 〔原第 54 行〕这里保存的是 VART 输出序号到检测头序号的映射。量化小数位随检测头绑定。
        self.vart_order=order
        for _ in range(count):
            heads=[(np.empty_like(a,order='C'),fix) for a,fix in runner.heads]
            self.nbytes+=sum(a.nbytes for a,_ in heads)
            arrange=op[:3]+([heads[i][0] for i in order],)
            self.entries.append((arrange,heads,SparseDecoder(runner.meta,heads)))

    # 〔原第 61 行〕单一线程独占 Runner。提交第 i 张之前，必须等上一位使用同槽的解码者读完。
    def invoke(self,tensor,slot):
        arrange,heads,decoder=self.entries[slot]
        runner=self.runner
        # 单一提交线程。仍由原 forward 负责输入复制、VART 任务提交、等待及错误处理。
        # 不依赖物理地址，不能据此声明绕过驱动内部拷贝、DMA 或 Cache 维护。
        start=CLOCK()
        try:
            if self.direct:runner.ops[0]=arrange
            runner.forward(tensor,dequantize=False)
        finally:
            runner.ops[0]=self.original
        done=CLOCK()
        if not self.direct:
            for (a,_),(b,_) in zip(heads,runner.heads):np.copyto(a,b,casting='no')
        return decoder,(start,done,CLOCK())

# 〔原第 77 行〕每段时间用同一个单调时钟。在线程间传递照片编号和时间戳，不依赖日期和时区。
def run_trial(detector,images,src,mode):
    """在固定 128 张顺序上碰撞两种输出交接策略与有界并发。"""
    pre,post,count,direct=MODES[mode]
    runner=detector.runner
    bank=Slots(runner,count,direct)
    inputs=deque()
    pending=deque()
    locked=Lock()
    held={}
    packets=[]
    timeline=[]

    # 〔原第 89 行〕只读一张公开 JPEG，解码缩放后查表得到批量为 1 的 NHWC 有符号 INT8。
    def prepare(i,entered):
        picked=CLOCK()
        raw=sample(images[i],src)
        loaded=CLOCK()
        rgb,inv=detector.preprocess(raw,runner.size)
        if (inv[-2],inv[-1])!=(images[i]['width'],images[i]['height']):
            raise ValueError('source dimensions differ')
        tensor=runner.prepare(rgb)
        return i,tensor,inv,(entered,picked,loaded,CLOCK())

    # 〔原第 99 行〕这里做的是 ARM 稀疏解码和 NMS。输出转为独立 Python 数值，发布后可回收原槽。
    def publish(i,inv,stamp,decoder):
        decoding=CLOCK()
        boxes=to_records(decoder.decode(inv,CONF,IOU,300),runner.meta)
        item={'image_id':images[i]['id'],'sha256':images[i]['sha256'],'boxes':boxes}
        mark=stamp+(decoding,CLOCK())
        # 两个后处理线程可乱序完成。只有先前图都已齐备，才向应用发布本帧。
        # held 只保留已转换为 Python 数值的框和时间戳，不再引用 INT8 张量。
        with locked:
            if i in held or i<len(packets):raise RuntimeError('duplicate frame')
            held[i]=(item,mark)
            # 〔原第 109 行〕即便两个解码任务乱序结束，只有连续的前缀会对应用可见。
            # 响应时间包含等前帧的耗时。
            while len(packets) in held:
                packet,t=held.pop(len(packets))
                packets.append(packet)
                timeline.append(t+(CLOCK(),))

    def feed(index):
        inputs.append(pool_a.submit(prepare,index,CLOCK()))

    before=system_state()
    with ThreadPoolExecutor(max_workers=pre) as pool_a,ThreadPoolExecutor(max_workers=post) as pool_b:
        pool_a.submit(int,0).result()
        pool_b.submit(int,0).result()
        proc=time.process_time_ns()
        start=CLOCK()
        for i in range(min(pre,len(images))):feed(i)
        # 〔原第 124 行〕保持有限个未完成任务。当下游忙时，主线程等待最早任务，禁止未读完就覆盖旧内容。
        for i in range(len(images)):
            # 提交线程顺序复用 i % count。即使后处理乱序，只要对应旧任务未终止就绝不覆盖。
            if len(pending)>=count:pending.popleft().result()
            seq,tensor,inv,stamp=inputs.popleft().result()
            if seq!=i:raise RuntimeError('input order changed')
            if i+pre<len(images):feed(i+pre)
            decoder,t=bank.invoke(tensor,i%count)
            pending.append(pool_b.submit(publish,i,inv,stamp+t,decoder))
        while pending:pending.popleft().result()
        end=CLOCK()
        cpu=time.process_time_ns()-proc
    after=system_state()
    if (len(packets)!=len(images) or held or inputs or runner.ops[0] is not bank.original):
        raise RuntimeError('wrong output count or stale binding')
    rows=[]
    # 〔原第 139 行〕计时结束后才汇总各段和计算图片摘要，保证逐框复核不计进吞吐。
    for i,t in enumerate(timeline):
        if tuple(sorted(t))!=t or (i and t[-1]<timeline[i-1][-1]):
            raise RuntimeError('wrong clock order')
        a,b,c,d,e,f,g,h,k,j=t
        times=(c-b,d-c,f-e,g-f,k-h,j-a,(b-a)+(e-d)+(h-g),j-k)
        row=dict(seq=i,image_id=images[i]['id'],boxes=len(packets[i]['boxes']),slot=i%count)
        row.update({s:ns/1e6 for s,ns in zip(SEGMENTS,times)})
        row.update({s+'_ns':v-start for s,v in zip(TRACE,t)})
        row['output_sha256']=digest(packets[i])
        rows.append(row)
    intervals=[(b[-1]-a[-1])/1e6 for a,b in zip(timeline,timeline[1:])]
    wall=(end-start)*1e-9
    summary=dict(mode=mode,pre_threads=pre,post_threads=post,direct=direct,input_queue=pre,
                 output_slots=count,user_slot_bytes=bank.nbytes,vart_order=bank.vart_order,
                 frames=len(images),detections=sum(r['boxes'] for r in rows),
                 output_sha256=digest(packets),wall_seconds=wall,wall_fps=len(images)/wall,
                 process_seconds=cpu*1e-9,cpu_pct_one_core=cpu*1e-7/wall,
                 before=before,after=after,timing_ms={k:statistics([r[k] for r in rows]) for k in SEGMENTS},
                 interval_ms=statistics(intervals),first_result_ms=rows[0]['published_ns']/1e6)
    return summary,rows,packets

# 〔原第 160 行〕第二轮颠倒模式顺序。相同样本重复两轮，仅扩大时间样本量，不增加独立图像数量。
def benchmark(detector,images,src,repeats,output):
    baseline=None
    all_runs=[]
    csv_data=[]
    for n in range(repeats):
        order=list(MODES)
        if n%2:order.reverse()
        for mode in order:
            # 预热同一路径两张。正式测试的分母始终为全部 128 张，含第一张。
            run_trial(detector,images[:2],src,mode)
            rec,rows,packets=run_trial(detector,images,src,mode)
            if baseline is None:
                baseline=packets
                with gzip.open(output/'packets.jsonl.gz','wt',encoding='utf-8',newline='\n') as f:
                    for p in packets:f.write(json.dumps(p,allow_nan=False,separators=(',',':'))+'\n')
            if packets!=baseline or digest(baseline)!=rec['output_sha256']:
                raise ArithmeticError('output differs across scheduling variants')
            rec['round']=n+1
            all_runs.append(rec)
            for r in rows:csv_data.append(dict(mode=mode,round=n+1,**r))
            print('WINDOW',n+1,mode,'fps',round(rec['wall_fps'],3),
                  'response mean/p95',*(round(rec['timing_ms']['response_ms'][x],3) for x in ('mean','p95')),
                  'cpu_pct',round(rec['cpu_pct_one_core'],2),'matched',len(packets),flush=True)
    path=output/'frames.csv'
    with path.open('w',encoding='utf-8',newline='') as f:
        writer=csv.DictWriter(f,fieldnames=list(csv_data[0]))
        writer.writeheader()
        writer.writerows(csv_data)
    return dict(repeats=repeats,warmup_images_per_trial=2,results=all_runs,
                csv_sha256=sha256(path),packets_sha256=sha256(output/'packets.jsonl.gz'),
                frames=len(images),output_sha256=digest(baseline))


# 〔原第 193 行〕只允许在对应板卡 Linux 上调用实板入口。离线 QA 直接调用内部函数，
# 与实板记录隔离。
def main():
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--model',choices=['v8n','v5s'],required=True)
    ap.add_argument('--repeat',type=int,choices=[1,2,3],default=2)
    cfg=ap.parse_args()
    if sys.platform!='linux' or platform.machine() not in ('aarch64','arm64'):
        raise RuntimeError('KV260 ARM Linux required')
    from cpu_nms import load,SOURCE_SHA
    load()
    src=HERE/'val128'
    manifest=src/'manifest.json'
    asset=json.loads((HERE/'assets.json').read_text(encoding='utf-8'))
    file_hash=sha256(manifest)
    if file_hash!=asset['datasets']['val128']['sha256']:raise ValueError('wrong validation manifest')
    images=json.loads(manifest.read_text(encoding='utf-8'))['images']
    if len(images)!=128 or len(set(p['id'] for p in images))!=128:
        raise ValueError('wrong samples')
    output=HERE/'results'/('window_'+cfg.model+'_'+uuid.uuid4().hex[:12])
    output.mkdir(parents=True,exist_ok=False)
    print('WINDOW_DIR',output,flush=True)
    start=CLOCK()
    obj=ResearchDetector(cfg.model,'dpu',threads=1)
    try:
        startup_ms=(CLOCK()-start)/1e6
        runner=obj.runner
        if obj.sparse is None or len(runner.ops)!=1 or runner.ops[0][0]!='dpu':
            raise ValueError('only one verified DPU subgraph is supported here')
        data=benchmark(obj,images,src,cfg.repeat,output)
        data.update(model=cfg.model,backend=runner.backend,model_sha256=runner.cfg['sha256'],
                    runtime=runner.info,startup_ms=startup_ms)
    finally:
        obj.close()
    data.update(machine=platform.machine(),python=platform.python_version(),numpy=np.__version__,
                opencv=cv2.__version__,cv_threads=cv2.getNumThreads(),data_sha256=file_hash,
                source_sha256=sha256(Path(__file__)),stream_source_sha256=sha256(HERE/'stream_bench.py'),
                nms_source_sha256=SOURCE_SHA,
                input_size=320,batch=1,confidence=CONF,iou=IOU,max_det=300,
                clock='monotonic perf_counter_ns',process_clock='process_time_ns',
                elapsed_definition='enqueue first JPEG through final in-memory detections including file IO+SHA',
                response_definition='input queue admission through in-order full in-memory detections, queue included',
                excluded='model setup, first empty task warmup, display, archival, network and benchmark verification')
    (output/'window.json').write_text(json.dumps(data,allow_nan=False,indent=1),encoding='utf-8')
    print('WINDOW_OK',data['output_sha256'],flush=True)


if __name__=='__main__':main()
