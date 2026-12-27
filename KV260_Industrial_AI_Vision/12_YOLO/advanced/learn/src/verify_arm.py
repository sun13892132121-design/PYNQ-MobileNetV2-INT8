"""Run the research-only public test on the KV260, ordinary user, no network or bitstream changes.

python3 -B verify_arm.py                         # smoke pack, five images
python3 -B verify_arm.py --data val128            # add the val128 directory first
python3 -B verify_arm.py --model v8n --threads 2  # one detector only
"""
from pathlib import Path
from datetime import datetime,timezone
import os, argparse, csv, gzip, hashlib, json, platform, re, sys, time, uuid
import cv2
import numpy as np
from research_runtime import HERE,ResearchDetector,sha256

# 〔原第 14 行〕所有后端都报告预处理、模型、后处理和端到端。硬件路径另给 VART、CPU
# 激活和其他运行时开销，后三级不能再加到端到端。
TIMES=('preprocess_ms','model_ms','postprocess_ms','e2e_ms')


# 〔原第 17 行〕使用 float64 计算统计量，检查负值和非有限值。P95 取整个序列的 95 分位，
# 不是最大值，也不是 95% 置信区间。
def stats(series):
    a=np.array(series,dtype=np.float64)
    if not np.isfinite(a).all() or (a<0).any():raise ValueError('invalid timing')
    return {'mean':float(a.mean()),'median':float(np.median(a)),'p95':float(np.percentile(a,95)),
            'min':float(a.min()),'max':float(a.max())}


# 〔原第 24 行〕只接受清单列出的十二位 COCO 序号文件，拒绝软链接和异常尺寸。
# 读取后按压缩文件字节核对摘要，像素摘要另行记录。
def sample(entry,where):
    name=entry['file_name']
    if not re.fullmatch(r'[0-9]{12}\.jpg',name) or entry['id']!=int(name[:12]):
        raise ValueError('invalid image name')
    f=where/name
    if f.is_symlink() or not f.is_file() or f.stat().st_size>8388608:raise ValueError('unexpected image file')
    img=f.read_bytes()
    if hashlib.sha256(img).hexdigest()!=entry['sha256']:raise ValueError('input checksum mismatch')
    return img


# 〔原第 35 行〕独立的全量审计在正式计时结束后运行。以相同模型和阈值重放每帧，先核对完整框，
# 再根据 RGB 与检测头摘要检查整数推理链路。
def audit_heads(out,detector,images,src,conf,iou):
    """Repeat inference after timing. Hash original runner buffers and each dequantized head."""
    runner=detector.runner
    if not getattr(runner,'nhwc',False) or not hasattr(runner,'heads'):
        raise ValueError('DPU runner required for raw INT8 audit')
    areas=[]
    fix_points={}
    # 〔原第 42 行〕v5 三个预测头，v8 六个预测头。公开验证 128 张时，预留 128×320×320×3=39,321,600
    # 字节 RGB 内存。压缩归档不进入正式推理时间。
    expected={'p8','p16','p32'} if runner.meta['family']=='v5s' else {k+str(s) for k in ('box','cls') for s in (8,16,32)}
    pixels=np.empty((len(images),320,320,3),np.uint8)
    with gzip.open(str(out/'boxes.jsonl.gz'),'rt',encoding='utf-8') as stream:
        for i,item in enumerate(images):
            ref=json.loads(next(stream))
            # 〔原第 47 行〕重测和原始记录的 ID、坐标、分数、类别、顺序必须完全匹配。
            # 只比较框数会漏掉置信度或边框变化。
            rec=detector.measure(sample(item,src),conf,iou,keep_raw=True)
            if ref['image_id']!=item['id'] or ref['boxes']!=rec['boxes']:
                raise RuntimeError('audit differs from measured results')
            pixels[i]=rec['_rgb']
            digests=dict(image_id=item['id'],rgb_sha256=hashlib.sha256(pixels[i].tobytes()).hexdigest())
            if len(rec['_heads'])!=len(runner.heads):raise ValueError('DPU output count mismatch')
            names=set()
            # 〔原第 54 行〕物理输出是 NHWC 的有符号字节，按通道数识别功能，步幅由输入边长除以网格边长求出。
            # 每次审计都检查 fix 保持一致。
            for float_head,(raw,fp) in zip(rec['_heads'],runner.heads):
                b,h,w,c=raw.shape
                if b!=1 or h!=w or h not in (40,20,10) or raw.dtype!=np.int8:
                    raise ValueError('unexpected raw output')
                name={255:'p',64:'box',80:'cls'}[c]+str(320//h)
                if name in names or (name in fix_points and fix_points[name]!=fp):
                    raise ValueError('unstable raw output signature')
                names.add(name)
                fix_points[name]=int(fp)
                # 〔原第 63 行〕将浮点输出转换为小端 float32 的连续 NCHW，原始整数也转换成相同逻辑顺序。核验
                # f32 = q×2^(−f)，再把两个摘要发送给离线重放程序。
                deq=np.ascontiguousarray(float_head.transpose(0,3,1,2),dtype='<f4')
                raw_nchw=np.ascontiguousarray(raw.transpose(0,3,1,2))
                if not np.array_equal(deq,raw_nchw.astype(np.float32)*np.float32(2.**(-int(fp)))):
                    raise ValueError('dequantized head mismatch')
                digests[name]=hashlib.sha256(deq.tobytes()).hexdigest()
                digests[name+'_int8']=hashlib.sha256(raw_nchw.tobytes()).hexdigest()
            if names!=expected:raise ValueError('unexpected set of heads')
            areas.append(digests)
            if (i+1)%32==0:print('OUTPUT_AUDIT',i+1,'/',len(images),flush=True)
        if stream.read():raise RuntimeError('unexpected extra detection rows')
    # 〔原第 73 行〕audit_heads.csv 只存每个头的摘要，节约存储。audit_rgb.npz
    # 存板端真实解码和缩放后的 RGB，避免不同 JPEG 解码器的最后几位差异误判为 DPU 错误。
    heads_csv=out/'audit_heads.csv'
    rgb_file=out/'audit_rgb.npz'
    with heads_csv.open('w',encoding='utf-8',newline='') as f:
        wr=csv.DictWriter(f,fieldnames=list(areas[0]))
        wr.writeheader()
        wr.writerows(areas)
    np.savez_compressed(str(rgb_file),rgb=pixels)
    return dict(protocol='separate replay, one forward pass per image, after timing',
                head_order='NCHW',raw='int8',float_type='little-endian float32',
                fix_points=fix_points,images=len(images),boxes_equal=len(images),
                heads_csv_sha256=sha256(heads_csv),rgb_npz_sha256=sha256(rgb_file))


# 〔原第 86 行〕单个模型构成一个独立的结果目录。先根据打包时记录的清单摘要和图片数确认分组，
# 再开始加载运行器。
def run_one(model,cfg,dest):
    src=HERE/cfg.data
    manifest=src/'manifest.json'
    file_info=json.loads((HERE/'assets.json').read_text(encoding='utf-8'))
    if sha256(manifest)!=file_info['datasets'][cfg.data]['sha256']:raise ValueError('dataset checksum mismatch')
    ds=json.loads(manifest.read_text(encoding='utf-8'))
    images=ds['images']
    if len(images)!=(5 if cfg.data=='smoke' else 128):raise RuntimeError('wrong sample count')
    # 〔原第 94 行〕val128 用 0.001 置信度和 0.70 同类 NMS，保留更多低分候选用于 AP。smoke 用 0.25
    # 和 0.45 检查可见结果。两组候选数和后处理时间不可混作同一口径。
    if cfg.data=='val128':
        conf=.001
        iou=.7
    else:
        conf=.25
        iou=.45
    out=dest/model
    out.mkdir()
    print('RESEARCH_START',model,cfg.backend,'threads',cfg.threads,'images',len(images),flush=True)
    # 〔原第 103 行〕启动时间含可选 C 库加载、模型加载和硬件初始化。启动和预热单列，
    # 稳定运行只复用已创建的实例。
    t0=time.perf_counter()
    audit=None
    nms_impl='numpy'
    if os.environ.get('KVI_C_NMS')=='1':
        from cpu_nms import load,SOURCE_SHA
        load()
        nms_impl='C11 '+SOURCE_SHA
    detector=ResearchDetector(model,cfg.backend,cfg.threads)
    runtime_info=getattr(detector.runner,"info",None)
    columns=TIMES if runtime_info is None else TIMES+("vart_ms","arm_activation_ms","other_runtime_ms")
    startup_ms=(time.perf_counter()-t0)*1000.
    rows=[]
    try:
        # 〔原第 116 行〕用第一张图预热一次，随后正式循环仍包括第一张图。
        # 不能把首次冷启动输出作为全量平均，也不能把第一张的标签从准确率分母剔除。
        frame=sample(images[0],src)
        warm=detector.measure(frame,conf,iou)
        print('WARMUP',model,len(warm['boxes']),'detections',round(warm['e2e_ms'],2),'ms',flush=True)
        # 〔原第 119 行〕外层墙钟包含文件读取、字节校验、推理、JSON 压缩写入和进度显示。逐图端到端由
        # measure 自己记录，不含这些循环开销。
        start=time.perf_counter()
        with gzip.open(str(out/'boxes.jsonl.gz'),'wt',compresslevel=2,encoding='utf-8',newline='\n') as file:
            for i,p in enumerate(images):
                x=sample(p,src)
                rec=detector.measure(x,conf,iou,keep_raw=(i==0 and cfg.data=='smoke'))
                if rec['width']!=p['width'] or rec['height']!=p['height']:
                    raise ValueError('image dimensions differ from COCO source')
                # 〔原第 126 行〕每个 COCO ID 对应一行帧级 CSV 和一条压缩 JSON。前者用于计时和统计，
                # 后者保留完整浮点检测框，允许不访问板卡就复算 AP。
                row={'image_id':p['id'],'sha256':p['sha256'],'boxes':len(rec['boxes']),
                     'top_class':rec['class_name'],'top_confidence':rec['confidence']}
                for key in columns:row[key]=rec[key]
                # 〔原第 129 行〕5 张抽测的首图额外保存真实 RGB 和各输出头，以便与独立参考模型逐项定位差异。
                # 压缩文件写入会拉低这组很短的墙钟吞吐。
                if '_heads' in rec:
                    raw=rec.pop('_heads')
                    rgb=rec.pop('_rgb')
                    row['rgb_sha256']=hashlib.sha256(rgb.tobytes()).hexdigest()
                    # Saving one frame enables a head-by-head comparison and preprocessing audit on Windows.
                    np.savez_compressed(str(out/'first_heads.npz'),rgb=rgb,
                                        **{'head_'+str(j):t for j,t in enumerate(raw)})
                rec.update(image_id=p['id'],sha256=p['sha256'])
                file.write(json.dumps(rec,ensure_ascii=False,separators=(',',':'),allow_nan=False)+'\n')
                rows.append(row)
                if i<5 or (i+1)%8==0:
                    print('FRAME',model,i+1,'/',len(images),p['id'],len(rec['boxes']),
                          rec['class_name'],round(rec['confidence'],4),round(rec['e2e_ms'],2),'ms',flush=True)
        # 〔原第 142 行〕到这里截止墙钟计时。单独执行的 KVI_AUDIT 可能显著延长总任务时长，
        # 但不能计作日常推理的一部分。
        duration=time.perf_counter()-start
        real_backend=detector.runner.backend
        model_sha=detector.runner.cfg['sha256']
        variation=detector.runner.cfg['activation']
        adaptation=detector.runner.cfg.get('adaptation')
        if cfg.backend=='dpu' and os.environ.get('KVI_AUDIT')=='1':
            audit=audit_heads(out,detector,images,src,conf,iou)
    finally:
        detector.close()
    with (out/'frames.csv').open('w',encoding='utf-8-sig',newline='') as f:
        wr=csv.DictWriter(f,fieldnames=list(rows[0]))
        wr.writeheader()
        wr.writerows(rows)
    # 〔原第 155 行〕串行等效 FPS＝1000÷单帧端到端均值。墙钟 FPS＝处理张数÷外层计时秒数。
    # 后者更接近带输入输出和留档的运行速度。
    timed={k:stats([r[k] for r in rows]) for k in columns}
    summary={'model':model,'activation':variation,'sha256':model_sha,
             'backend':real_backend,'route':cfg.backend,'data':cfg.data,
             'data_sha256':sha256(manifest),'images':len(rows),'input_size':320,
             'system':platform.system(),'machine':platform.machine(),'python':sys.version.split()[0],
             'numpy':np.__version__,'cv2':cv2.__version__,'opencv_threads':cv2.getNumThreads(),
             'confidence':conf,'iou':iou,'limit':300,'top_class_only':True,
             'nms_implementation':nms_impl,'adaptation':adaptation,
             'sparse_int8':os.environ.get('KVI_SPARSE')=='1',
             'startup_ms':startup_ms,'warmup_e2e_ms':warm['e2e_ms'],'warmup_count':1,
             'time_ms':timed,'serial_fps_excluding_file_io':1000./timed['e2e_ms']['mean'],
             'elapsed_s_including_io':duration,'wall_fps_with_io':len(rows)/duration,
             'detections':sum(r['boxes'] for r in rows),
             'results_sha256':sha256(out/'boxes.jsonl.gz')}
    # 〔原第 169 行〕同时记录可选审计证据和运行器信息，区分激活种类、子图数量、编译参数、
    # 版本与实际硬件状态。
    if audit is not None:summary['audit']=audit
    if runtime_info is not None:
        summary['runtime']=runtime_info
        (out/'runtime.json').write_text(json.dumps(runtime_info,indent=2),encoding='utf-8')
    (out/'summary.json').write_text(json.dumps(summary,ensure_ascii=False,indent=2),encoding='utf-8')
    print('RESEARCH_DONE',model,real_backend,len(rows),'mean',round(timed['e2e_ms']['mean'],3),
          'ms P95',round(timed['e2e_ms']['p95'],3),'ms',flush=True)


# 〔原第 178 行〕命令行只开放模型、设备路线、样本组和 1…4 线程。一个独立 DPU
# 包通常只有一种模型，要明确指定 --model。
def main():
    a=argparse.ArgumentParser(description=__doc__)
    a.add_argument('--backend',choices=['arm','dpu'],default='arm')
    a.add_argument('--data',choices=['smoke','val128'],default='smoke')
    a.add_argument('--model',choices=['both','v5s','v8n'],default='both')
    a.add_argument('--threads',type=int,choices=(1,2,3,4),default=3)
    cfg=a.parse_args()
    if not (HERE/cfg.data/'manifest.json').is_file():
        raise FileNotFoundError('copy the requested manifest and images under '+cfg.data)
    # 〔原第 187 行〕目录名组合板端时钟与随机标识，避免重跑覆盖。开发板 RTC 可能没有同步，
    # 实际耗时取单调时钟，不能以目录时间倒推性能。
    tag=datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')+'_'+cfg.backend+'_'+cfg.data+'_'+uuid.uuid4().hex[:8]
    dest=HERE/'results'/tag
    dest.mkdir(parents=True,exist_ok=False)
    print('RESULTS',dest,flush=True)
    for key in (['v5s','v8n'] if cfg.model=='both' else [cfg.model]):
        run_one(key,cfg,dest)
    print('ALL_OK',dest,flush=True)


if __name__=='__main__':main()
