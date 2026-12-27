"""Pure NumPy decode of three-scale YOLOv5s & YOLOv8n heads. No Torch/VAI dependency."""
import os
import numpy as np
import cv2


def letterbox(bgr,size=320):
    """Return uint8 RGB HWC and the inverse mapping. Fixed square, no auto padding."""
    h,w=bgr.shape[:2]
    if not (0<h<=12000 and 0<w<=12000 and 0<size<=1280 and size%32==0):
        raise ValueError('invalid image dimensions')
    ratio=min(size/w,size/h)
    rw,rh=round(w*ratio),round(h*ratio)
    left,top=(size-rw)//2,(size-rh)//2
    resized=cv2.resize(bgr,(rw,rh),interpolation=cv2.INTER_LINEAR) if (rw,rh)!=(w,h) else bgr
    out=np.full((size,size,3),114,np.uint8)
    out[top:top+rh,left:left+rw]=resized[:,:,::-1]
    return out,(ratio,left,top,w,h)


def from_bytes(blob,size=320):
    img=cv2.imdecode(np.frombuffer(blob,np.uint8),cv2.IMREAD_COLOR|cv2.IMREAD_IGNORE_ORIENTATION)
    if img is None:raise ValueError('image decode failed')
    return letterbox(img,size)


def normalized(pixels):
    return np.ascontiguousarray(pixels.astype(np.float32)/np.float32(255.))


def quantized(pixels,fix_point):
    """DPU input HWC. Saturate after nearest rounding with nonnegative tie up."""
    if type(fix_point)!=int or not -16<=fix_point<=20:raise ValueError('invalid input fix point')
    table=np.minimum(np.floor(np.arange(256,dtype=np.float64)*(2.**fix_point)/255.+.5),127).astype(np.int8)
    return np.ascontiguousarray(table[pixels])


def dequantized(array,fix_point):
    if array.dtype!=np.int8 or type(fix_point)!=int or not -32<=fix_point<=32:
        raise ValueError('invalid INT8 output')
    return array.astype(np.float32)*np.float32(2.**(-fix_point))


def sigmoid(z):
    return 1/(1+np.exp(-np.clip(z,-60.,60.)))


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
        if h!=w or size%h or size//h not in (8,16,32) or c not in channels:
            raise ValueError('unexpected head shape '+str(hwc.shape))
        k=(size//h,c)
        if k in table:raise ValueError('duplicate output head')
        if not np.isfinite(hwc).all():raise ValueError('nonfinite head')
        table[k]=hwc
    if set(table)!={(s,c) for s in (8,16,32) for c in channels}:raise ValueError('incomplete heads')
    return table


def raw_boxes(outputs,meta,size=320,nhwc=False,confidence=.25):
    table=collect(outputs,meta,size,nhwc)
    parts=[]
    for level,stride in enumerate(meta['stride']):
        n=size//stride
        if meta['family']=='v5s':
            data=table[stride,255].reshape(n,n,3,85).transpose(2,0,1,3)
            obj=sigmoid(data[...,4])
            a,r,c=np.where(obj>=confidence)
            p=data[a,r,c]
            xy=(sigmoid(p[:,:2])*2-.5+np.column_stack((c,r)).astype(np.float32))*stride
            kernels=np.asarray(meta['anchors_xy_pixels'][level],np.float32)[a]
            wh=(sigmoid(p[:,2:4])*2)**2*kernels
            xyxy=np.concatenate([xy-wh*.5,xy+wh*.5],axis=1)
            scores=obj[a,r,c,None]*sigmoid(p[:,5:])
        else:
            # Separate distributions for left, top, right and bottom distances.
            logits=table[stride,80]
            r,c=np.where(sigmoid(logits.max(axis=-1))>=confidence)
            probs=table[stride,64][r,c].reshape(-1,4,16)
            weights=np.exp(probs-probs.max(axis=-1,keepdims=True))
            bins=np.arange(meta['reg_max'],dtype=np.float32)
            dist=(weights*bins).sum(-1)/weights.sum(-1)
            center=np.column_stack((c,r)).astype(np.float32)+.5
            xyxy=np.concatenate([center-dist[:,:2],center+dist[:,2:]],axis=1)*stride
            scores=sigmoid(logits[r,c])
        top=scores.argmax(axis=1)
        conf=scores[np.arange(len(top)),top]
        active=np.where(conf>=confidence)[0]
        parts.append(np.column_stack((xyxy[active],conf[active],top[active])).astype(np.float32))
    return np.concatenate(parts,axis=0)


def iou_one(box,others):
    xy=np.maximum(others[:,:2],box[:2])
    end=np.minimum(others[:,2:4],box[2:4])
    area=np.prod(np.maximum(end-xy,0.),axis=1)
    b1=np.prod(np.maximum(box[2:4]-box[:2],0.))
    b2=np.prod(np.maximum(others[:,2:4]-others[:,:2],0.),axis=1)
    return area/np.maximum(b1+b2-area,1e-9)


def numpy_nms(pred,iou=.45,limit=300):
    if len(pred)==0:return pred.copy()
    # Keep the highest-scoring class per anchor. Suppress only within the same class.
    order=np.argsort(-pred[:,4],kind='stable')[:30000]
    keep=[]
    while len(order) and len(keep)<limit:
        j=order[0]
        keep.append(j)
        rest=order[1:]
        same=pred[rest,5]==pred[j,5]
        drop=np.zeros(len(rest),bool)
        drop[same]=iou_one(pred[j,:4],pred[rest[same],:4])>iou
        order=rest[~drop]
    return pred[keep]


def nms(pred,iou=.45,limit=300):
    if os.environ.get('KVI_C_NMS')=='1':
        from cpu_nms import suppress
        return suppress(pred,iou,limit)
    return numpy_nms(pred,iou,limit)


def decode(outputs,meta,mapping,size=320,nhwc=False,confidence=.25,iou=.45,limit=300):
    if not 0<confidence<=1 or not 0<iou<1 or not 1<=limit<=300:
        raise ValueError('invalid detector settings')
    boxes=nms(raw_boxes(outputs,meta,size,nhwc,confidence),iou,limit)
    ratio,left,top,w,h=mapping
    boxes[:,[0,2]]=np.clip((boxes[:,[0,2]]-left)/ratio,0,w)
    boxes[:,[1,3]]=np.clip((boxes[:,[1,3]]-top)/ratio,0,h)
    return boxes[(boxes[:,2]>boxes[:,0]) & (boxes[:,3]>boxes[:,1])]


def to_records(boxes,meta):
    return [{'xyxy':[float(x) for x in r[:4]],'score':float(r[4]),'label':meta['class_names'][int(r[5])],
             'class_index':int(r[5])} for r in boxes]
