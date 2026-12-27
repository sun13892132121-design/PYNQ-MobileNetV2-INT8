"""Research-only runtime using a fixed relative asset directory. No downloads or board switch."""
from pathlib import Path
import hashlib,json,time,os,threading
import cv2
import numpy as np
from postprocess import from_bytes, normalized, decode, to_records,dequantized

# 〔原第 8 行〕运行时以部署脚本所在目录为基准，模型和计划采用相对路径。这样从 Notebook
# 或另一工作目录调用时仍读取同一套资产。
HERE=Path(__file__).resolve().parent


# 〔原第 11 行〕分块计算 SHA256，避免一次再分配数十兆模型字节。摘要用于核对文件所属版本，
# 不用于推断精度。
def sha256(path):
    with path.open('rb') as fp:
        h=hashlib.sha256()
        for buf in iter(lambda:fp.read(262144),b''):h.update(buf)
        return h.hexdigest()


# 〔原第 18 行〕后端与模型名必须来自固定集合。先核对 SHA、输入边长与模型家族，防止误将 v5
# 的锚框逻辑用在 v8 的分布式框回归输出上。
def read_settings(model,backend):
    if model not in ('v5s','v8n') or backend not in ('arm','dpu'):
        raise ValueError('unknown detector')
    cfg=json.loads((HERE/'assets.json').read_text(encoding='utf-8'))['models'][model][backend]
    ext='onnx' if backend=='arm' else 'xmodel'
    path=HERE/(model+'.'+ext)
    if sha256(path)!=cfg['sha256']:raise ValueError('asset digest mismatch')
    if cfg['size']!=320 or cfg['meta']['family']!=model:raise ValueError('model signature mismatch')
    return cfg,path


# 〔原第 29 行〕ARM 路径在 OpenCV DNN 的 CPU 后端加载 ONNX，验证输出名。只用它衡量板上 CPU
# 运行，不启动 DPU，也不将结果归给 PL。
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

    # 〔原第 45 行〕归一化后把 HWC 转成 1×3×320×320，转置得到的数组未必连续，ascontiguousarray 保证
    # C 端可按平坦地址读取。
    def prepare(self,rgb):
        return np.ascontiguousarray(normalized(rgb).transpose(2,0,1)[None])

    # 〔原第 48 行〕以保存在 self.names 中的所有输出头执行一次前向。若只取默认末端头，
    # 可能丢失另外两个尺度。
    def forward(self,tensor):
        if self.net is None:raise RuntimeError('closed runner')
        self.net.setInput(tensor)
        return self.net.forward(self.names)

    def close(self):
        self.net=None


# 〔原第 57 行〕ResearchDetector 统一外层协议。一张图片从收到编码字节到返回原图坐标，
# 输入方式和时间边界不依赖具体后端。
class ResearchDetector:
    def __init__(self,model,backend='arm',threads=3):
        self.sync=threading.Lock()
        self.sparse=None
        self.preprocess=from_bytes
        # 〔原第 62 行〕稀疏路径需要有符号 INT8 检测头及其 fix，纯 FP32 的 ARM ONNX 不具备这些输入，
        # 不做静默回退。
        if os.environ.get('KVI_SPARSE')=='1' and backend!='dpu':
            raise ValueError('KVI_SPARSE requires a DPU model')
        if backend=='arm':
            self.runner=ArmRunner(model,threads)
        # 〔原第 66 行〕只在使用硬件时导入 XIR 和 VART，方便主机离线测试 ARM 代码。创建稀疏解码器时复用
        # Runner 输出，异常时要关闭已创建的硬件资源。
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

    # 〔原第 81 行〕互斥范围覆盖推理和后处理。因为下一帧的 DPU 调用会复写上一帧头部数组，只锁住
    # forward 会让稀疏解码读错帧。
    def measure(self,blob,confidence=.25,iou=.45,keep_raw=False):
        # 保护推理和结果读取的整个区间，避免另一帧覆盖正在解码的共享输出。
        with self.sync:
            return self._measure(blob,confidence,iou,keep_raw)

    def _measure(self,blob,confidence,iou,keep_raw):
        r=self.runner
        if r is None:raise RuntimeError('detector closed')
        # 〔原第 89 行〕t0 到 t1 包含解码、缩放、补边、通道顺序和后端输入格式。
        # 文件从磁盘取出和网络传输在此计时之前。
        t0=time.perf_counter_ns()
        rgb,mapping=self.preprocess(blob,r.size)
        x=r.prepare(rgb)
        t1=time.perf_counter_ns()
        # 〔原第 93 行〕稀疏版先保留 DPU 原始 INT8 结果，只对候选点算回归。全量路径先全部反量化。
        # 分项时间跨路径会移动，应主要比较完整 t3−t0。
        if self.sparse is not None:
            # 快速路径只在幸存候选上反量化。计时分界随之移动，应比较总耗时。
            r.forward(x,dequantize=False)
            t2=time.perf_counter_ns()
            boxes=self.sparse.decode(mapping,confidence,iou,300)
        else:
            heads=r.forward(x)
            t2=time.perf_counter_ns()
            boxes=decode(heads,r.meta,mapping,r.size,nhwc=r.nhwc,confidence=confidence,iou=iou,limit=300)
        # 〔原第 102 行〕NMS 保留结果已按分数降序。空检测返回空类别和零分数，不臆造背景或合格判断。
        # 检测数组里的每个元素有自己的坐标、类别与分数。
        pred=to_records(boxes,r.meta)
        best=pred[0] if pred else None
        t3=time.perf_counter_ns()
        result={'kind':'detection','prediction':None,'class_name':best['label'] if best else '',
                'confidence':best['score'] if best else 0.,'e2e_ms':(t3-t0)/1e6,'model_ms':(t2-t1)/1e6,
                'preprocess_ms':(t1-t0)/1e6,'postprocess_ms':(t3-t2)/1e6,
                'backend':r.backend,'boxes':pred,'width':mapping[-2],'height':mapping[-1]}
        if hasattr(r,'last'):
            result.update(r.last)
        # 〔原第 111 行〕keep_raw 只在独立审计或首帧抽检时开启。原始 RGB 和 NCHW 对照所需的张量另存，
        # 避免把诊断数据传给前端 JSON。
        if keep_raw:
            if self.sparse is not None:heads=[dequantized(a,p) for a,p in r.heads]
            result['_heads']=heads
            result['_rgb']=rgb
        return result

    def predict(self,blob):
        return self.measure(blob)

    # 〔原第 120 行〕close 也拿同一把锁，先使当前对象不可再次使用，再释放后端运行器，
    # 避免与仍在执行的测量过程竞争。
    def close(self):
        with self.sync:
            if self.runner is not None:
                r=self.runner
                self.runner=None
                self.sparse=None
                r.close()
