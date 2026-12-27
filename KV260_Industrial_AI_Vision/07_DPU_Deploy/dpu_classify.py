"""公司 19 类 INT8 与板载 1000 类样例分开实现。ARM 负责预处理与 softmax。"""
import io, sys, numpy as np
from time import perf_counter_ns as tick
from PIL import Image
from dpu_engine import Dpu, ROOT
from roll19 import load_classes, pixels, LUT, decode

class Classifier:
    def __init__(self,tag='dpu19',frontend='pillow'):
        if tag not in ('sample','pilot','dpu19','ptq19'):raise ValueError(tag)
        begin=tick()
        if frontend not in ('pillow','native','direct','neon'):raise ValueError('预处理模式无效')
        if tag!='dpu19' and frontend!='pillow':raise ValueError('快速路径仅用于已核对的正式模型')
        self.front=None
        self.tag=tag
        self.backend='VART '+tag
        self.version='3.0.0'
        self.threads=1
        self.hw=Dpu(tag)
        try:
            scale=2.**self.hw.input_fix
            self.out_scale=2.**(-self.hw.out_info[0]['fix'])
            if tag=='sample':
                self.names=(ROOT/'04_Datasets/public/imagenet_classes.txt').read_text(encoding='utf8').splitlines()
                if len(self.names)!=1000:raise ValueError('请核对 ImageNet 类别表')
                self.mean=np.array([104,117,123],dtype=np.float32)
                self.scale=scale*np.float32(0.00392157)
            else:
                self.names=load_classes()
                # 用冻结浮点归一化表再量化，当前模型在校准时使用舍入到最近的整数。
                # 每个像素可取 0..255，将三个通道预计算到同一行，以 NHWC 直接查表。
                self.lut=np.ascontiguousarray(np.clip(np.rint(LUT.T*scale),-128,127).astype(np.int8))
            if frontend!='pillow':
                sys.path.insert(0,str(ROOT/'11_Board_Driver'))
                from front21 import Frontend
                self.front=Frontend('dpu',True,self.hw.input_fix,simd=frontend=='neon')
                if not np.array_equal(self.lut,self.front.lut):raise RuntimeError('输入定点表不匹配')
                if frontend in ('direct','neon'):
                    # 只复用本任务持有的 ndarray，wait 返回前不处理下一张图。
                    # VART 内部的传输仍由运行时管理，此处仅省一次 ARM 内存复制。
                    self.hw.input=self.front.data
                    self.hw.ib=[self.hw.input]
                self.backend+=' / '+frontend
            self.init_ms=(tick()-begin)/1e6
        except BaseException:self.close();raise
    def prepare(self,blob,allow_color=False):
        if self.front is not None:return self.front(blob,allow_color)
        with Image.open(io.BytesIO(blob)) as im:
            if im.width*im.height>32000000:raise ValueError('图像尺寸超限')
            if self.tag=='sample':
                import cv2
                # 根据模型 prototxt 的 CAFFE 路径，RGB 转 BGR、减均值、乘通道缩放。
                bgr=np.ascontiguousarray(np.asarray(im.convert('RGB'))[:,:,::-1])
                x=cv2.resize(bgr,(224,224),interpolation=cv2.INTER_LINEAR)
                x=np.clip(np.rint((x.astype(np.float32)-self.mean)*self.scale),-128,127).astype(np.int8)
            else:
                x=self.lut[pixels(im,allow_color=allow_color)]
            return x[None,...]
    def predict(self,blob,allow_color=False):
        a=tick()
        x=self.prepare(blob,allow_color)
        b=tick()
        raw,meta=self.hw.run(x)
        c=tick()
        q=raw[0].reshape(-1)
        logits=q.astype(np.float32)*self.out_scale
        if self.tag=='sample':
            pred=int(np.argmax(logits))
            prob=np.exp(logits-logits[pred]);prob/=prob.sum()
            result=dict(prediction=pred,class_name=self.names[pred],confidence=float(prob[pred]),
                        top5=[(self.names[i],float(prob[i])) for i in np.argsort(-prob)[:5]])
        else:
            result=decode(logits,self.names)
        result.update(kind='classification',backend=self.backend,boxes=[],logits=logits.tolist(),
                      scores_int8=q.tolist(),preprocess_ms=(b-a)/1e6,**meta)
        d=tick()
        result.update(postprocess_ms=(d-c)/1e6,e2e_ms=(d-a)/1e6)
        return result
    def close(self):self.hw.close()
    def __enter__(self):return self
    def __exit__(self,*_):self.close()
