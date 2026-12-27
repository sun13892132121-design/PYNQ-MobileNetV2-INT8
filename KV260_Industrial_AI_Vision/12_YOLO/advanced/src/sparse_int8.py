"""直接用 DPU 的 NHWC 有符号 8 位输出筛选候选点，再执行与基线相同的几何计算。

只改变 ARM 对输出缓冲区的读取方式。模型、硬件分图、量化位置、阈值、NMS 顺序均不变。
模型形状限定为 320×320。只有显式选择 KVI_SPARSE=1 时才会走此路径。
"""
import cv2
import numpy as np
from postprocess import sigmoid,nms


def from_bytes(blob,size):
    # 保留原图解码器和插值算法。仅用 OpenCV 实现通道反转与常数填充。
    image=cv2.imdecode(np.frombuffer(blob,np.uint8),cv2.IMREAD_COLOR|cv2.IMREAD_IGNORE_ORIENTATION)
    if image is None:raise ValueError('image decode failed')
    h,w=image.shape[:2]
    if not(0<h<=12000 and 0<w<=12000 and size==320):raise ValueError('invalid image dimensions')
    ratio=min(size/w,size/h)
    rw,rh=round(w*ratio),round(h*ratio)
    left,top=(size-rw)//2,(size-rh)//2
    small=cv2.resize(image,(rw,rh),interpolation=cv2.INTER_LINEAR) if (rw,rh)!=(w,h) else image
    rgb=cv2.cvtColor(small,cv2.COLOR_BGR2RGB)
    result=cv2.copyMakeBorder(rgb,top,size-rh-top,left,size-rw-left,cv2.BORDER_CONSTANT,value=(114,114,114))
    return result,(ratio,left,top,w,h)


class SparseDecoder:
    def __init__(self,meta,heads):
        self.meta=meta
        self.heads={}
        self.logistic={}
        self.scales={}
        self.bins=np.arange(16,dtype=np.float32)
        self.anchors={}
        # 这里存储的是 Runner 的输出数组引用。每次 forward 后内容刷新，不能并发复用同一实例。
        for raw,position in heads:
            b,h,w,c=raw.shape
            if b!=1 or h!=w or h not in (40,20,10) or raw.dtype!=np.int8 or not raw.flags.c_contiguous:
                raise ValueError('unsupported DPU output')
            sig=(320//h,c)
            if sig in self.heads or not -16<=position<=16:raise ValueError('invalid quantization descriptor')
            self.heads[sig]=raw[0]
            self.scales[sig]=np.float32(2.**(-position))
            if c!=64:
                # 帧间预测复用固定尺度。把 256 个可能输入提前变换为 float32 概率。
                # view(uint8) 仅重解释字节。补码 -1 的查表下标为 255。
                x=np.arange(256,dtype=np.uint8).view(np.int8).astype(np.float32)
                self.logistic[sig]=sigmoid(x*self.scales[sig])
        family=meta['family']
        if family=='v5s':
            widths=(255,)
            for level,stride in enumerate((8,16,32)):
                self.anchors[stride]=np.asarray(meta['anchors_xy_pixels'][level],np.float32)
        elif family=='v8n' and meta['reg_max']==16:widths=(64,80)
        else:raise ValueError('unknown detection family')
        if set(self.heads)!={(s,c) for s in (8,16,32) for c in widths}:
            raise ValueError('missing output head')
        self.family=family

    def raw_boxes(self,confidence):
        parts=[]
        for stride in (8,16,32):
            n=320//stride
            if self.family=='v5s':
                # 对象存在概率是最终分数上界。先按它过滤，再读每个幸存点的 80 个类别。
                # 保持 anchor、行、列顺序，确保相同分数时结果与 NumPy 稳定排序一致。
                data=self.heads[stride,255].reshape(n,n,3,85).transpose(2,0,1,3).view(np.uint8)
                lut=self.logistic[stride,255]
                obj=lut[data[...,4]]
                a,r,c=np.where(obj>=confidence)
                if not len(a):continue
                active=data[a,r,c]
                # LUT 输入矩阵为 N×85，输出为 float32。空候选时已在上行跳过。
                p=cv2.LUT(active,lut)
                xy=(p[:,:2]*2-.5+np.column_stack((c,r)).astype(np.float32))*stride
                wh=(p[:,2:4]*2)**2*self.anchors[stride][a]
                xyxy=np.concatenate([xy-wh*.5,xy+wh*.5],axis=1)
                scores=obj[a,r,c,None]*p[:,5:]
            else:
                # Sigmoid 单调递增，同一张量所有类别共享定点位置。
                # 先在 int8 上求类别最大值，低于阈值时无需读取 4×16 个回归通道。
                logits=self.heads[stride,80]
                lut=self.logistic[stride,80]
                r,c=np.where(lut[logits.max(axis=-1).view(np.uint8)]>=confidence)
                if not len(r):continue
                src=self.heads[stride,64][r,c].reshape(-1,4,16)
                # DFL 仍按原来的 float32 稳定 Softmax 算期望，防止回归误差累积。
                probs=src.astype(np.float32)*self.scales[stride,64]
                weights=np.exp(probs-probs.max(axis=-1,keepdims=True))
                dist=(weights*self.bins).sum(-1)/weights.sum(-1)
                center=np.column_stack((c,r)).astype(np.float32)+.5
                xyxy=np.concatenate([center-dist[:,:2],center+dist[:,2:]],axis=1)*stride
                scores=cv2.LUT(logits[r,c].view(np.uint8),lut)
            # 在浮点分数中按原顺序选每点最佳类，保留饱和后并列分数的稳定性。
            top=scores.argmax(axis=1)
            conf=scores[np.arange(len(top)),top]
            chosen=np.where(conf>=confidence)[0]
            parts.append(np.column_stack((xyxy[chosen],conf[chosen],top[chosen])).astype(np.float32))
        return np.concatenate(parts,axis=0) if parts else np.empty((0,6),np.float32)

    def decode(self,mapping,confidence=.25,iou=.45,limit=300):
        if not 0<confidence<=1 or not 0<iou<1 or not 1<=limit<=300:
            raise ValueError('invalid detector settings')
        boxes=nms(self.raw_boxes(confidence),iou,limit)
        ratio,left,top,w,h=mapping
        boxes[:,[0,2]]=np.clip((boxes[:,[0,2]]-left)/ratio,0,w)
        boxes[:,[1,3]]=np.clip((boxes[:,[1,3]]-top)/ratio,0,h)
        return boxes[(boxes[:,2]>boxes[:,0]) & (boxes[:,3]>boxes[:,1])]
