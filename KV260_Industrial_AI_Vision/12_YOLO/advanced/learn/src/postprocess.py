"""Pure NumPy decode of three-scale YOLOv5s & YOLOv8n heads. No Torch/VAI dependency."""
import os
import numpy as np
import cv2


# 〔原第 7 行〕等比例缩放并填充为固定正方形。输入是 OpenCV 的 uint8 BGR，输出是连续 uint8 RGB。
# 记录实际左、上边距和缩放系数，用于还原原图坐标。
def letterbox(bgr,size=320):
    """Return uint8 RGB HWC and the inverse mapping. Fixed square, no auto padding."""
    h,w=bgr.shape[:2]
    if not (0<h<=12000 and 0<w<=12000 and 0<size<=1280 and size%32==0):
        raise ValueError('invalid image dimensions')
    # 〔原第 12 行〕若原图宽 640 高 480，缩至 320×240，左右补 0，上下各补 40。
    # 总补边为奇数时将多出来的一个像素放在右或下侧。
    ratio=min(size/w,size/h)
    rw,rh=round(w*ratio),round(h*ratio)
    left,top=(size-rw)//2,(size-rh)//2
    resized=cv2.resize(bgr,(rw,rh),interpolation=cv2.INTER_LINEAR) if (rw,rh)!=(w,h) else bgr
    # 〔原第 16 行〕先一次分配目标数组并填 114，再把 BGR 视图反向拷入。
    # 不要把负步长的切片直接传给需要连续内存的硬件或 Torch。
    out=np.full((size,size,3),114,np.uint8)
    out[top:top+rh,left:left+rw]=resized[:,:,::-1]
    return out,(ratio,left,top,w,h)


# 〔原第 21 行〕blob 是编码后的字节，不是像素数组。frombuffer 生成只读视图，imdecode
# 分配解码结果。禁用方向自动旋转，确保仍在标注坐标系中。
def from_bytes(blob,size=320):
    img=cv2.imdecode(np.frombuffer(blob,np.uint8),cv2.IMREAD_COLOR|cv2.IMREAD_IGNORE_ORIENTATION)
    if img is None:raise ValueError('image decode failed')
    return letterbox(img,size)


# 〔原第 27 行〕FP32 路线按 255 归一化。传给 ARM 网络时还要增加 batch 维并从 HWC 转到 NCHW。
def normalized(pixels):
    return np.ascontiguousarray(pixels.astype(np.float32)/np.float32(255.))


# 〔原第 31 行〕DPU 输入按当前编译图的 fix_point 定标。输入非负，q=min(127,
# floor(pixel×2^f/255+0.5))。256 项查表把除法和舍入移出逐像素计算。
def quantized(pixels,fix_point):
    """DPU input HWC. Saturate after nearest rounding with nonnegative tie up."""
    if type(fix_point)!=int or not -16<=fix_point<=20:raise ValueError('invalid input fix point')
    table=np.minimum(np.floor(np.arange(256,dtype=np.float64)*(2.**fix_point)/255.+.5),127).astype(np.int8)
    return np.ascontiguousarray(table[pixels])


# 〔原第 38 行〕反量化 x≈q×2^(−f)，先转 float32 再乘尺度，避免 INT8 溢出。每个输出头有自己的 f，
# 禁止套用输入张量的定点位置。
def dequantized(array,fix_point):
    if array.dtype!=np.int8 or type(fix_point)!=int or not -32<=fix_point<=32:
        raise ValueError('invalid INT8 output')
    return array.astype(np.float32)*np.float32(2.**(-fix_point))


# 〔原第 44 行〕先夹紧指数输入，防止 exp 数值溢出。类别分支使用逐类别 Sigmoid，不对 80
# 类做总和为 1 的约束。
def sigmoid(z):
    return 1/(1+np.exp(-np.clip(z,-60.,60.)))


# 〔原第 48 行〕通过网格步幅和通道数匹配张量。PyTorch 给 NCHW，DPU 运行器给 NHWC，
# 头的顺序可能改变，不能仅按返回下标解码。
def collect(outputs,meta,size,nhwc=False):
    """Map by signature. The DPU is free to reorder its output tensors."""
    table={}
    if meta['family']=='v5s':channels=(255,)
    elif meta['family']=='v8n':channels=(64,80)
    else:raise ValueError('unknown model')
    for item in outputs:
        a=np.asarray(item)
        if a.ndim!=4 or a.shape[0]!=1 or a.dtype.kind!='f':
            raise ValueError('one floating-point batch required')
        hwc=a[0] if nhwc else a[0].transpose(1,2,0)
        h,w,c=hwc.shape
        # 〔原第 60 行〕头数、通道、空间大小、重复键和非有限值均要检查。缺一路就拒绝推理，
        # 避免部分检测结果被误当作完整输出。
        if h!=w or size%h or size//h not in (8,16,32) or c not in channels:
            raise ValueError('unexpected head shape '+str(hwc.shape))
        k=(size//h,c)
        if k in table:raise ValueError('duplicate output head')
        if not np.isfinite(hwc).all():raise ValueError('nonfinite head')
        table[k]=hwc
    if set(table)!={(s,c) for s in (8,16,32) for c in channels}:raise ValueError('incomplete heads')
    return table


# 〔原第 70 行〕将各尺度候选框整理成 N×6 浮点数组，列依次为原始网络坐标 x1、y1、x2、y2、置信度、
# 类别索引。
def raw_boxes(outputs,meta,size=320,nhwc=False,confidence=.25):
    table=collect(outputs,meta,size,nhwc)
    parts=[]
    for level,stride in enumerate(meta['stride']):
        n=size//stride
        if meta['family']=='v5s':
            # 〔原第 76 行〕v5 每个格子按 3 组 85 元素重排，遍历顺序为 anchor、行、列。
            # 只有目标存在概率达阈值才需继续读取类别，因为最终分数不可能超过该概率。
            data=table[stride,255].reshape(n,n,3,85).transpose(2,0,1,3)
            obj=sigmoid(data[...,4])
            a,r,c=np.where(obj>=confidence)
            p=data[a,r,c]
            # 〔原第 80 行〕v5 中心坐标为 (2σ(t)−0.5+网格)×步幅，宽高为 (2σ(t))²×像素锚框。
            # 锚框来源是导出的模型元数据，不能再乘步幅。
            xy=(sigmoid(p[:,:2])*2-.5+np.column_stack((c,r)).astype(np.float32))*stride
            kernels=np.asarray(meta['anchors_xy_pixels'][level],np.float32)[a]
            wh=(sigmoid(p[:,2:4])*2)**2*kernels
            xyxy=np.concatenate([xy-wh*.5,xy+wh*.5],axis=1)
            # 〔原第 84 行〕分类分数是 objectness 与对应类别独立概率的乘积。与 v8 的直接类别置信度不同。
            scores=obj[a,r,c,None]*sigmoid(p[:,5:])
        else:
            # Separate distributions for left, top, right and bottom distances.
            # 〔原第 87 行〕v8 的 80 个值是原始分类 logits。Sigmoid 单调，
            # 先求最大值再求概率就能判断是否需要读取该位置的回归分布。
            logits=table[stride,80]
            r,c=np.where(sigmoid(logits.max(axis=-1))>=confidence)
            # 〔原第 89 行〕每个方向的 16 个值做数值稳定的 Softmax。先减最大值，再以 0…15 为距离格点求期望。
            # 四个期望是中心点到左、上、右、下边界的距离。
            probs=table[stride,64][r,c].reshape(-1,4,16)
            weights=np.exp(probs-probs.max(axis=-1,keepdims=True))
            bins=np.arange(meta['reg_max'],dtype=np.float32)
            dist=(weights*bins).sum(-1)/weights.sum(-1)
            # 〔原第 93 行〕网格中心在半个格子处。中心减左上距离、加右下距离，最后乘步幅，
            # 得到网络输入图像上的 xyxy。
            center=np.column_stack((c,r)).astype(np.float32)+.5
            xyxy=np.concatenate([center-dist[:,:2],center+dist[:,2:]],axis=1)*stride
            scores=sigmoid(logits[r,c])
        # 〔原第 96 行〕每个候选点保留得分最高的一类，再检查分数阈值。不同多标签检测协议的 AP
        # 不能直接与此处比较。
        top=scores.argmax(axis=1)
        conf=scores[np.arange(len(top)),top]
        active=np.where(conf>=confidence)[0]
        parts.append(np.column_stack((xyxy[active],conf[active],top[active])).astype(np.float32))
    return np.concatenate(parts,axis=0)


# 〔原第 103 行〕IoU 等于交集面积除以并集面积。负宽高截为 0，分母保留极小正数。连续像素边界采用
# x2−x1，不额外加 1。
def iou_one(box,others):
    xy=np.maximum(others[:,:2],box[:2])
    end=np.minimum(others[:,2:4],box[2:4])
    area=np.prod(np.maximum(end-xy,0.),axis=1)
    b1=np.prod(np.maximum(box[2:4]-box[:2],0.))
    b2=np.prod(np.maximum(others[:,2:4]-others[:,:2],0.),axis=1)
    return area/np.maximum(b1+b2-area,1e-9)


# 〔原第 112 行〕单类内贪心抑制。按分数稳定降序排列，平分时保留原顺序，避免 INT8
# 平分改变保留框。最多处理 30,000 个候选，输出最多 300 个框。
def numpy_nms(pred,iou=.45,limit=300):
    if len(pred)==0:return pred.copy()
    # Keep the highest-scoring class per anchor. Suppress only within the same class.
    order=np.argsort(-pred[:,4],kind='stable')[:30000]
    keep=[]
    while len(order) and len(keep)<limit:
        j=order[0]
        keep.append(j)
        rest=order[1:]
        # 〔原第 121 行〕只比较同一类别。严格大于阈值才删除，与门限相等时继续保留。C11
        # 版本必须逐项复现这一边界。
        same=pred[rest,5]==pred[j,5]
        drop=np.zeros(len(rest),bool)
        drop[same]=iou_one(pred[j,:4],pred[rest[same],:4])>iou
        order=rest[~drop]
    return pred[keep]


# 〔原第 128 行〕默认 NumPy 实现无需编译。明确设置 KVI_C_NMS=1 才启用本地 C11 实现。
# 启用失败会报错，避免性能对照偷偷回落。
def nms(pred,iou=.45,limit=300):
    if os.environ.get('KVI_C_NMS')=='1':
        from cpu_nms import suppress
        return suppress(pred,iou,limit)
    return numpy_nms(pred,iou,limit)


# 〔原第 135 行〕NMS 在统一的网络坐标中完成，然后减补边、除比例、裁剪到原图。
# 先裁剪可能改变框面积及 IoU，从而改变抑制结果。
def decode(outputs,meta,mapping,size=320,nhwc=False,confidence=.25,iou=.45,limit=300):
    if not 0<confidence<=1 or not 0<iou<1 or not 1<=limit<=300:
        raise ValueError('invalid detector settings')
    boxes=nms(raw_boxes(outputs,meta,size,nhwc,confidence),iou,limit)
    ratio,left,top,w,h=mapping
    boxes[:,[0,2]]=np.clip((boxes[:,[0,2]]-left)/ratio,0,w)
    boxes[:,[1,3]]=np.clip((boxes[:,[1,3]]-top)/ratio,0,h)
    return boxes[(boxes[:,2]>boxes[:,0]) & (boxes[:,3]>boxes[:,1])]


# 〔原第 145 行〕将 NumPy 标量转成 Python 数值便于 JSON 导出。class_index 是连续模型索引，换成
# COCO 的稀疏 category_id 要查映射表。
def to_records(boxes,meta):
    return [{'xyxy':[float(x) for x in r[:4]],'score':float(r[4]),'label':meta['class_names'][int(r[5])],
             'class_index':int(r[5])} for r in boxes]
