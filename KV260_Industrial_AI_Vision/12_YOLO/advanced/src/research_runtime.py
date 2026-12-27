"""Research-only runtime using a fixed relative asset directory. No downloads or board switch."""
from pathlib import Path
import hashlib,json,time,os,threading
import cv2
import numpy as np
from postprocess import from_bytes, normalized, decode, to_records,dequantized

HERE=Path(__file__).resolve().parent


def sha256(path):
    with path.open('rb') as fp:
        h=hashlib.sha256()
        for buf in iter(lambda:fp.read(262144),b''):h.update(buf)
        return h.hexdigest()


def read_settings(model,backend):
    if model not in ('v5s','v8n') or backend not in ('arm','dpu'):
        raise ValueError('unknown detector')
    cfg=json.loads((HERE/'assets.json').read_text(encoding='utf-8'))['models'][model][backend]
    ext='onnx' if backend=='arm' else 'xmodel'
    path=HERE/(model+'.'+ext)
    if sha256(path)!=cfg['sha256']:raise ValueError('asset digest mismatch')
    if cfg['size']!=320 or cfg['meta']['family']!=model:raise ValueError('model signature mismatch')
    return cfg,path


class ArmRunner:
    def __init__(self,model,threads=3):
        cfg,path=read_settings(model,'arm')
        if not 1<=threads<=4:raise ValueError('choose 1 to 4 threads')
        cv2.setNumThreads(threads)
        self.cfg=cfg
        self.meta=cfg['meta']
        self.size=cfg['size']
        self.net=cv2.dnn.readNetFromONNX(str(path))
        self.net.setPreferableBackend(cv2.dnn.DNN_BACKEND_OPENCV)
        self.net.setPreferableTarget(cv2.dnn.DNN_TARGET_CPU)
        self.names=self.net.getUnconnectedOutLayersNames()
        if set(self.names)!=set(cfg['head_names']):raise ValueError('unexpected output heads')
        self.backend='OpenCV '+cv2.__version__+' CPU '+model
        self.nhwc=False

    def prepare(self,rgb):
        return np.ascontiguousarray(normalized(rgb).transpose(2,0,1)[None])

    def forward(self,tensor):
        if self.net is None:raise RuntimeError('closed runner')
        self.net.setInput(tensor)
        return self.net.forward(self.names)

    def close(self):
        self.net=None


class ResearchDetector:
    def __init__(self,model,backend='arm',threads=3):
        self.sync=threading.Lock()
        self.sparse=None
        self.preprocess=from_bytes
        if os.environ.get('KVI_SPARSE')=='1' and backend!='dpu':
            raise ValueError('KVI_SPARSE requires a DPU model')
        if backend=='arm':
            self.runner=ArmRunner(model,threads)
        elif backend=='dpu':
            # Explicit opt-in only, with a separately validated artifact and runtime.
            from dpu_runtime import DpuRunner
            self.runner=DpuRunner(model,threads)
            try:
                if os.environ.get('KVI_SPARSE')=='1':
                    import sparse_int8
                    self.sparse=sparse_int8.SparseDecoder(self.runner.meta,self.runner.heads)
                    self.preprocess=sparse_int8.from_bytes
                    self.runner.backend+=' sparse-INT8'
            except BaseException:
                self.close()
                raise
        else:raise ValueError('unknown backend')

    def measure(self,blob,confidence=.25,iou=.45,keep_raw=False):
        # 保护推理和结果读取的整个区间，避免另一帧覆盖正在解码的共享输出。
        with self.sync:
            return self._measure(blob,confidence,iou,keep_raw)

    def _measure(self,blob,confidence,iou,keep_raw):
        r=self.runner
        if r is None:raise RuntimeError('detector closed')
        t0=time.perf_counter_ns()
        rgb,mapping=self.preprocess(blob,r.size)
        x=r.prepare(rgb)
        t1=time.perf_counter_ns()
        if self.sparse is not None:
            # 快速路径只在幸存候选上反量化。计时分界随之移动，应比较总耗时。
            r.forward(x,dequantize=False)
            t2=time.perf_counter_ns()
            boxes=self.sparse.decode(mapping,confidence,iou,300)
        else:
            heads=r.forward(x)
            t2=time.perf_counter_ns()
            boxes=decode(heads,r.meta,mapping,r.size,nhwc=r.nhwc,confidence=confidence,iou=iou,limit=300)
        pred=to_records(boxes,r.meta)
        best=pred[0] if pred else None
        t3=time.perf_counter_ns()
        result={'kind':'detection','prediction':None,'class_name':best['label'] if best else '',
                'confidence':best['score'] if best else 0.,'e2e_ms':(t3-t0)/1e6,'model_ms':(t2-t1)/1e6,
                'preprocess_ms':(t1-t0)/1e6,'postprocess_ms':(t3-t2)/1e6,
                'backend':r.backend,'boxes':pred,'width':mapping[-2],'height':mapping[-1]}
        if hasattr(r,'last'):
            result.update(r.last)
        if keep_raw:
            if self.sparse is not None:heads=[dequantized(a,p) for a,p in r.heads]
            result['_heads']=heads
            result['_rgb']=rgb
        return result

    def predict(self,blob):
        return self.measure(blob)

    def close(self):
        with self.sync:
            if self.runner is not None:
                r=self.runner
                self.runner=None
                self.sparse=None
                r.close()
