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

TIMES=('preprocess_ms','model_ms','postprocess_ms','e2e_ms')


def stats(series):
    a=np.array(series,dtype=np.float64)
    if not np.isfinite(a).all() or (a<0).any():raise ValueError('invalid timing')
    return {'mean':float(a.mean()),'median':float(np.median(a)),'p95':float(np.percentile(a,95)),
            'min':float(a.min()),'max':float(a.max())}


def sample(entry,where):
    name=entry['file_name']
    if not re.fullmatch(r'[0-9]{12}\.jpg',name) or entry['id']!=int(name[:12]):
        raise ValueError('invalid image name')
    f=where/name
    if f.is_symlink() or not f.is_file() or f.stat().st_size>8388608:raise ValueError('unexpected image file')
    img=f.read_bytes()
    if hashlib.sha256(img).hexdigest()!=entry['sha256']:raise ValueError('input checksum mismatch')
    return img


def audit_heads(out,detector,images,src,conf,iou):
    """Repeat inference after timing. Hash original runner buffers and each dequantized head."""
    runner=detector.runner
    if not getattr(runner,'nhwc',False) or not hasattr(runner,'heads'):
        raise ValueError('DPU runner required for raw INT8 audit')
    areas=[]
    fix_points={}
    expected={'p8','p16','p32'} if runner.meta['family']=='v5s' else {k+str(s) for k in ('box','cls') for s in (8,16,32)}
    pixels=np.empty((len(images),320,320,3),np.uint8)
    with gzip.open(str(out/'boxes.jsonl.gz'),'rt',encoding='utf-8') as stream:
        for i,item in enumerate(images):
            ref=json.loads(next(stream))
            rec=detector.measure(sample(item,src),conf,iou,keep_raw=True)
            if ref['image_id']!=item['id'] or ref['boxes']!=rec['boxes']:
                raise RuntimeError('audit differs from measured results')
            pixels[i]=rec['_rgb']
            digests=dict(image_id=item['id'],rgb_sha256=hashlib.sha256(pixels[i].tobytes()).hexdigest())
            if len(rec['_heads'])!=len(runner.heads):raise ValueError('DPU output count mismatch')
            names=set()
            for float_head,(raw,fp) in zip(rec['_heads'],runner.heads):
                b,h,w,c=raw.shape
                if b!=1 or h!=w or h not in (40,20,10) or raw.dtype!=np.int8:
                    raise ValueError('unexpected raw output')
                name={255:'p',64:'box',80:'cls'}[c]+str(320//h)
                if name in names or (name in fix_points and fix_points[name]!=fp):
                    raise ValueError('unstable raw output signature')
                names.add(name)
                fix_points[name]=int(fp)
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


def run_one(model,cfg,dest):
    src=HERE/cfg.data
    manifest=src/'manifest.json'
    file_info=json.loads((HERE/'assets.json').read_text(encoding='utf-8'))
    if sha256(manifest)!=file_info['datasets'][cfg.data]['sha256']:raise ValueError('dataset checksum mismatch')
    ds=json.loads(manifest.read_text(encoding='utf-8'))
    images=ds['images']
    if len(images)!=(5 if cfg.data=='smoke' else 128):raise RuntimeError('wrong sample count')
    if cfg.data=='val128':
        conf=.001
        iou=.7
    else:
        conf=.25
        iou=.45
    out=dest/model
    out.mkdir()
    print('RESEARCH_START',model,cfg.backend,'threads',cfg.threads,'images',len(images),flush=True)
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
        frame=sample(images[0],src)
        warm=detector.measure(frame,conf,iou)
        print('WARMUP',model,len(warm['boxes']),'detections',round(warm['e2e_ms'],2),'ms',flush=True)
        start=time.perf_counter()
        with gzip.open(str(out/'boxes.jsonl.gz'),'wt',compresslevel=2,encoding='utf-8',newline='\n') as file:
            for i,p in enumerate(images):
                x=sample(p,src)
                rec=detector.measure(x,conf,iou,keep_raw=(i==0 and cfg.data=='smoke'))
                if rec['width']!=p['width'] or rec['height']!=p['height']:
                    raise ValueError('image dimensions differ from COCO source')
                row={'image_id':p['id'],'sha256':p['sha256'],'boxes':len(rec['boxes']),
                     'top_class':rec['class_name'],'top_confidence':rec['confidence']}
                for key in columns:row[key]=rec[key]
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
    if audit is not None:summary['audit']=audit
    if runtime_info is not None:
        summary['runtime']=runtime_info
        (out/'runtime.json').write_text(json.dumps(runtime_info,indent=2),encoding='utf-8')
    (out/'summary.json').write_text(json.dumps(summary,ensure_ascii=False,indent=2),encoding='utf-8')
    print('RESEARCH_DONE',model,real_backend,len(rows),'mean',round(timed['e2e_ms']['mean'],3),
          'ms P95',round(timed['e2e_ms']['p95'],3),'ms',flush=True)


def main():
    a=argparse.ArgumentParser(description=__doc__)
    a.add_argument('--backend',choices=['arm','dpu'],default='arm')
    a.add_argument('--data',choices=['smoke','val128'],default='smoke')
    a.add_argument('--model',choices=['both','v5s','v8n'],default='both')
    a.add_argument('--threads',type=int,choices=(1,2,3,4),default=3)
    cfg=a.parse_args()
    if not (HERE/cfg.data/'manifest.json').is_file():
        raise FileNotFoundError('copy the requested manifest and images under '+cfg.data)
    tag=datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')+'_'+cfg.backend+'_'+cfg.data+'_'+uuid.uuid4().hex[:8]
    dest=HERE/'results'/tag
    dest.mkdir(parents=True,exist_ok=False)
    print('RESULTS',dest,flush=True)
    for key in (['v5s','v8n'] if cfg.model=='both' else [cfg.model]):
        run_one(key,cfg,dest)
    print('ALL_OK',dest,flush=True)


if __name__=='__main__':main()
