"""C11 候选解码对照。在单 DPU 模型包内使用，只研究已验收的公开 320×320 模型。

需原 stream_bench.py、window_bench.py、cpu_nms.py 和其本地 C11 库。
先运行 python3 -B candidates.py --build，随后用本脚本 --model v8n --repeat 2。
"""
import argparse,csv,gzip,hashlib,json,os,platform,sys,time,uuid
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
from stream_bench import CLOCK,CONF,IOU,HERE,ResearchDetector,sha256,sample,digest,statistics

# 同一配置交错比较 NumPy 稀疏解码和 C11 解码。两者使用完全相同的本地 C11 NMS。
MODES=[mode+'_'+tag for mode in ('serial','copy2','direct2','direct3') for tag in ('np','c')]


# 〔原第 25 行〕在单独的预检阶段验证 NMS 前候选。计时试验和候选正确性试验使用不同分母。
def audit(detector,images,src,folder):
    """在参加计时之前，逐图比较两种算法的 NMS 前原始候选。"""
    runner=detector.runner
    sparse=detector.sparse
    native=candidates.CandidateDecoder(runner.meta,runner.heads)
    rows=[]
    for i,frame in enumerate(images):
        rgb,_=detector.preprocess(sample(frame,src),runner.size)
        # 〔原第 33 行〕只提交一次 DPU，然后两种算法轮流先读同一个输出头，回避不同图像造成的偏差。
        runner.forward(runner.prepare(rgb),dequantize=False)
        for conf in (CONF,.25):
            # 同一组 DPU 输出，轮换两种算法的运行先后，避免只给一种方法热缓存。
            values={}
            row=dict(seq=i,image_id=frame['id'],confidence=conf,first='np' if i%2==0 else 'c')
            methods=[('np',sparse),('c',native)]
            if i%2:methods.reverse()
            for tag,decoder in methods:
                t0=CLOCK()
                raw=decoder.raw_boxes(conf)
                row[tag+'_ms']=(CLOCK()-t0)/1e6
                values[tag]=raw
            a,b=values['np'],values['c']
            if (a.dtype!=np.float32 or b.dtype!=np.float32 or a.shape!=b.shape or
                    not np.array_equal(a,b) or not np.isfinite(b).all()):
                raise ArithmeticError('different raw proposals at '+str((i,conf,a.shape,b.shape)))
            # 报告保留两条摘要，逐字节验证坐标、置信度、类别和排列顺序。
            row.update(count=len(a),numpy_sha=hashlib.sha256(a.astype('<f4',copy=False).tobytes()).hexdigest(),
                       native_sha=hashlib.sha256(b.astype('<f4',copy=False).tobytes()).hexdigest())
            if row['numpy_sha']!=row['native_sha']:raise ArithmeticError('signed zero or byte mismatch')
            rows.append(row)
    path=folder/'proposals.csv'
    # 〔原第 55 行〕独立存储两种阈值、两组摘要以及每个阶段时间，未通过时不发布成功记录。
    with path.open('w',encoding='utf-8',newline='') as f:
        writer=csv.DictWriter(f,fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    results=[]
    for conf in (CONF,.25):
        subset=[r for r in rows if r['confidence']==conf]
        results.append(dict(confidence=conf,images=len(subset),count=sum(r['count'] for r in subset),
                            numpy_ms=statistics([r['np_ms'] for r in subset]),
                            native_ms=statistics([r['c_ms'] for r in subset])))
    print('PROPOSAL_EXACT',len(rows),'raw checks',sum(r['count'] for r in rows),flush=True)
    return dict(proposals_sha256=sha256(path),audit_frames=len(images),raw_results=results)


# 〔原第 69 行〕串行对照使用原始基准的时间定义。输出交接对照复用窗口队列，保留同一 DPU Runner。
def run_trial(detector,images,src,mode):
    key,tag=mode.split('_')
    if key=='serial':
        # 在同一个 Runner 上比较单张串行延迟。计时范围仍从文件排队到完整结果发布。
        original=detector.sparse
        try:
            if tag=='c':detector.sparse=candidates.CandidateDecoder(detector.runner.meta,detector.runner.heads)
            rec,rows,packets=stream.run_trial(detector,images,src,'serial')
        finally:
            detector.sparse=original
        # 串行没有异步接管和乱序发布。字段统一到 window_bench 的时间戳约定。
        for row in rows:
            row['decoded_ns']=row['published_ns']
            row['handed_ns']=row.pop('snapshotted_ns')
            row['release_ms']=0.
            row['slot']=0
        rec.update(direct=False,post_threads=0,user_slot_bytes=0,vart_order=[])
        rec['timing_ms']['release_ms']=statistics([0.]*len(images))
    else:
        # 单独的实验进程内、工作线程启动前临时切换槽位解码器的构造函数。
        # 原基准和相机进程完全不变。任务退出（含异常）时先回收线程再恢复构造函数。
        factory=window.SparseDecoder
        try:
            if tag=='c':window.SparseDecoder=candidates.CandidateDecoder
            rec,rows,packets=window.run_trial(detector,images,src,key)
        finally:
            window.SparseDecoder=factory
    rec.update(mode=mode,strategy=key,decoder=tag)
    return rec,rows,packets

# 〔原第 99 行〕每个模式分别预热两帧，第一轮按列表运行，第二轮逆向。每轮都用全部 128 张。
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
                # 〔原第 112 行〕保存第一轮所有框。只有其余每一轮与该基线完全一致，输出报告才有效。
                with gzip.open(output/'packets.jsonl.gz','wt',encoding='utf-8',newline='\n') as f:
                    for p in packets:f.write(json.dumps(p,allow_nan=False,separators=(',',':'))+'\n')
            if packets!=baseline or digest(baseline)!=rec['output_sha256']:
                raise ArithmeticError('output differs across scheduling variants')
            rec['round']=n+1
            all_runs.append(rec)
            for r in rows:csv_data.append(dict(mode=mode,round=n+1,**r))
            print('NATIVE',n+1,mode,'fps',round(rec['wall_fps'],3),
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


def main():
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--model',choices=['v8n','v5s'],required=True)
    ap.add_argument('--repeat',type=int,choices=[1,2,3],default=2)
    cfg=ap.parse_args()
    if sys.platform!='linux' or platform.machine() not in ('aarch64','arm64'):
        raise RuntimeError('KV260 ARM Linux required')
    from cpu_nms import load,SOURCE_SHA
    load()
    candidates.load()
    src=HERE/'val128'
    manifest=src/'manifest.json'
    asset=json.loads((HERE/'assets.json').read_text(encoding='utf-8'))
    file_hash=sha256(manifest)
    if file_hash!=asset['datasets']['val128']['sha256']:raise ValueError('wrong validation manifest')
    images=json.loads(manifest.read_text(encoding='utf-8'))['images']
    if len(images)!=128 or len(set(p['id'] for p in images))!=128:
        raise ValueError('wrong samples')
    output=HERE/'results'/('native_'+cfg.model+'_'+uuid.uuid4().hex[:12])
    output.mkdir(parents=True,exist_ok=False)
    print('NATIVE_DIR',output,flush=True)
    start=CLOCK()
    obj=ResearchDetector(cfg.model,'dpu',threads=1)
    try:
        startup_ms=(CLOCK()-start)/1e6
        runner=obj.runner
        if obj.sparse is None or len(runner.ops)!=1 or runner.ops[0][0]!='dpu':
            raise ValueError('only one verified DPU subgraph is supported here')
        # 〔原第 160 行〕验收和计时都复用同一个 Detector，finally 关闭并释放硬件锁。
        data=audit(obj,images,src,output)
        data.update(benchmark(obj,images,src,cfg.repeat,output))
        data.update(model=cfg.model,backend=runner.backend,model_sha256=runner.cfg['sha256'],
                    runtime=runner.info,startup_ms=startup_ms)
    finally:
        obj.close()
    data.update(machine=platform.machine(),python=platform.python_version(),numpy=np.__version__,
                opencv=cv2.__version__,cv_threads=cv2.getNumThreads(),data_sha256=file_hash,
                source_sha256=sha256(Path(__file__)),stream_source_sha256=sha256(HERE/'stream_bench.py'),
                nms_source_sha256=SOURCE_SHA,window_source_sha256=sha256(HERE/'window_bench.py'),
                # 〔原第 170 行〕保留运行时版本和独立 C11 编译记录，便于检查编译器是否改变浮点运算顺序。
                candidate_python_sha256=sha256(HERE/'candidates.py'),candidate_source_sha256=candidates.SOURCE_SHA,
                native_build=json.loads((candidates.FOLDER/'build.json').read_text(encoding='utf-8')),
                input_size=320,batch=1,confidence=CONF,iou=IOU,max_det=300,
                clock='monotonic perf_counter_ns',process_clock='process_time_ns',
                elapsed_definition='enqueue first JPEG through final in-memory detections including file IO+SHA',
                response_definition='input queue admission through in-order full in-memory detections, queue included',
                excluded='model setup, first empty task warmup, display, archival, network and benchmark verification')
    (output/'native.json').write_text(json.dumps(data,allow_nan=False,indent=1),encoding='utf-8')
    print('NATIVE_OK',data['output_sha256'],flush=True)


if __name__=='__main__':main()
