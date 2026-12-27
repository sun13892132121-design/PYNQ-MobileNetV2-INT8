"""直接用 DPU 的 NHWC 有符号 8 位输出筛选候选点，再执行与基线相同的几何计算。

只改变 ARM 对输出缓冲区的读取方式。模型、硬件分图、量化位置、阈值、NMS 顺序均不变。
模型形状限定为 320×320。只有显式选择 KVI_SPARSE=1 时才会走此路径。
"""
import cv2
import numpy as np
from postprocess import sigmoid,nms


# 〔原第 11 行〕优化目标是尽量少读取不可能产生框的激活。先确保原图形成的网络输入保持不变。
# 解码器、EXIF 方向策略、线性缩放和补边颜色都与基线一致。
def from_bytes(blob,size):
    # 保留原图解码器和插值算法。仅用 OpenCV 实现通道反转与常数填充。
    image=cv2.imdecode(np.frombuffer(blob,np.uint8),cv2.IMREAD_COLOR|cv2.IMREAD_IGNORE_ORIENTATION)
    if image is None:raise ValueError('image decode failed')
    h,w=image.shape[:2]
    if not(0<h<=12000 and 0<w<=12000 and size==320):raise ValueError('invalid image dimensions')
    # 〔原第 17 行〕这里沿用基线的 round 取整、左上优先补边规则。只将 NumPy 反向通道复制改成 OpenCV
    # 的 cvtColor 和 copyMakeBorder，两份输出用逐字节测试核对。
    ratio=min(size/w,size/h)
    rw,rh=round(w*ratio),round(h*ratio)
    left,top=(size-rw)//2,(size-rh)//2
    small=cv2.resize(image,(rw,rh),interpolation=cv2.INTER_LINEAR) if (rw,rh)!=(w,h) else image
    rgb=cv2.cvtColor(small,cv2.COLOR_BGR2RGB)
    result=cv2.copyMakeBorder(rgb,top,size-rh-top,left,size-rw-left,cv2.BORDER_CONSTANT,value=(114,114,114))
    return result,(ratio,left,top,w,h)


# 〔原第 26 行〕关键优化是在原始字节上筛候选。此类持有 VART 数组的视图，只能在本帧完成后、
# 下一帧写入前读取。锁的范围由 ResearchDetector 提供。
class SparseDecoder:
    def __init__(self,meta,heads):
        self.meta=meta
        self.heads={}
        self.logistic={}
        self.scales={}
        self.bins=np.arange(16,dtype=np.float32)
        self.anchors={}
        # 这里存储的是 Runner 的输出数组引用。每次 forward 后内容刷新，不能并发复用同一实例。
        # 〔原第 35 行〕对固定的三层网格和通道进行匹配。这里的 reshape 假定 NHWC、C 连续且 batch=1，
        # 其他布局需重新写解码和验证。
        for raw,position in heads:
            b,h,w,c=raw.shape
            if b!=1 or h!=w or h not in (40,20,10) or raw.dtype!=np.int8 or not raw.flags.c_contiguous:
                raise ValueError('unsupported DPU output')
            # 〔原第 39 行〕每个头保存独立的 2^(−fix) 尺度。若类别不同通道使用不同量化尺度，
            # 就不能直接在整数上求最大值。
            sig=(320//h,c)
            if sig in self.heads or not -16<=position<=16:raise ValueError('invalid quantization descriptor')
            self.heads[sig]=raw[0]
            self.scales[sig]=np.float32(2.**(-position))
            if c!=64:
                # 帧间预测复用固定尺度。把 256 个可能输入提前变换为 float32 概率。
                # view(uint8) 仅重解释字节。补码 -1 的查表下标为 255。
                # 〔原第 46 行〕预计算 256 个可表示值的 Sigmoid。负值以 uint8 视图进入 128…255 下标，避免
                # Python 对负下标的隐式处理。分类头和 v5 头复用此表，DFL 头仍走 Softmax。
                x=np.arange(256,dtype=np.uint8).view(np.int8).astype(np.float32)
                self.logistic[sig]=sigmoid(x*self.scales[sig])
        # 〔原第 48 行〕v5 的 255 个通道按 3 个锚框解释，v8 的回归必须有 16 个距离格。
        # 混用模型元数据时拒绝推理。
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

    # 〔原第 59 行〕每个尺度独立筛选并按固定顺序合并。计算后保持与完整路径相同的候选顺序，
    # 使相同分数时的稳定排序一致。
    def raw_boxes(self,confidence):
        parts=[]
        for stride in (8,16,32):
            n=320//stride
            if self.family=='v5s':
                # 对象存在概率是最终分数上界。先按它过滤，再读每个幸存点的 80 个类别。
                # 保持 anchor、行、列顺序，确保相同分数时结果与 NumPy 稳定排序一致。
                # 〔原第 66 行〕先读各 anchor 的 objectness。类别概率不大于 1，所以 objectness
                # 已低于阈值时最终得分必低，跳过其余通道不会丢失合格框。
                data=self.heads[stride,255].reshape(n,n,3,85).transpose(2,0,1,3).view(np.uint8)
                lut=self.logistic[stride,255]
                obj=lut[data[...,4]]
                a,r,c=np.where(obj>=confidence)
                if not len(a):continue
                active=data[a,r,c]
                # LUT 输入矩阵为 N×85，输出为 float32。空候选时已在上行跳过。
                # 〔原第 73 行〕cv2.LUT 只访问通过筛选的 N×85 个值。反量化和 Sigmoid 合为一次查表，
                # 框宽高与概率乘积仍沿用基线 float32 次序。
                p=cv2.LUT(active,lut)
                xy=(p[:,:2]*2-.5+np.column_stack((c,r)).astype(np.float32))*stride
                wh=(p[:,2:4]*2)**2*self.anchors[stride][a]
                xyxy=np.concatenate([xy-wh*.5,xy+wh*.5],axis=1)
                scores=obj[a,r,c,None]*p[:,5:]
            else:
                # Sigmoid 单调递增，同一张量所有类别共享定点位置。
                # 先在 int8 上求类别最大值，低于阈值时无需读取 4×16 个回归通道。
                # 〔原第 81 行〕注意先在 signed INT8 上求类别最大值，之后才将最大值的字节重解释为 uint8 查表。
                # 若提前改为 unsigned，负数就可能被误认为高分。
                logits=self.heads[stride,80]
                lut=self.logistic[stride,80]
                r,c=np.where(lut[logits.max(axis=-1).view(np.uint8)]>=confidence)
                if not len(r):continue
                # 〔原第 85 行〕v8 的回归头每点有 64 项。先得到候选行列，再按索引访问对应的 4×16 logits。
                # 无候选时跳过读取和指数运算。
                src=self.heads[stride,64][r,c].reshape(-1,4,16)
                # DFL 仍按原来的 float32 稳定 Softmax 算期望，防止回归误差累积。
                # 〔原第 87 行〕DFL 用稳定的 Softmax 求期望，四个方向的格点共享 0 到 15 这一组距离。保留
                # float32 计算以便和完整路径逐项比较。
                probs=src.astype(np.float32)*self.scales[stride,64]
                weights=np.exp(probs-probs.max(axis=-1,keepdims=True))
                dist=(weights*self.bins).sum(-1)/weights.sum(-1)
                center=np.column_stack((c,r)).astype(np.float32)+.5
                xyxy=np.concatenate([center-dist[:,:2],center+dist[:,2:]],axis=1)*stride
                scores=cv2.LUT(logits[r,c].view(np.uint8),lut)
            # 在浮点分数中按原顺序选每点最佳类，保留饱和后并列分数的稳定性。
            # 〔原第 94 行〕整数最大值只用于快速通过门限。类别最终仍取浮点概率中第一个最大值，
            # 避免饱和后并列造成次序变化。
            top=scores.argmax(axis=1)
            conf=scores[np.arange(len(top)),top]
            chosen=np.where(conf>=confidence)[0]
            parts.append(np.column_stack((xyxy[chosen],conf[chosen],top[chosen])).astype(np.float32))
        return np.concatenate(parts,axis=0) if parts else np.empty((0,6),np.float32)

    # 〔原第 100 行〕对同一候选集合复用 NumPy 或 C11 NMS。先抑制再还原比例和裁边，
    # 任何更改都要核查完整输出框而非仅比较最终 AP。
    def decode(self,mapping,confidence=.25,iou=.45,limit=300):
        if not 0<confidence<=1 or not 0<iou<1 or not 1<=limit<=300:
            raise ValueError('invalid detector settings')
        boxes=nms(self.raw_boxes(confidence),iou,limit)
        ratio,left,top,w,h=mapping
        boxes[:,[0,2]]=np.clip((boxes[:,[0,2]]-left)/ratio,0,w)
        boxes[:,[1,3]]=np.clip((boxes[:,[1,3]]-top)/ratio,0,h)
        return boxes[(boxes[:,2]>boxes[:,0]) & (boxes[:,3]>boxes[:,1])]
