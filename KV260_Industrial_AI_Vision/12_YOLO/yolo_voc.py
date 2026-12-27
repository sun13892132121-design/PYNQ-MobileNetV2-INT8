"""板载 yolov3_voc_tf。固定 416×416 输入，3 个网格、20 类 VOC、每格 3 个候选框。"""
from pathlib import Path
import sys,io
from time import perf_counter_ns as tick
import numpy as np
from PIL import Image, ImageDraw, ImageFont

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'07_DPU_Deploy'))
from dpu_engine import Dpu
LABELS='aeroplane bicycle bird boat bottle bus car cat chair cow diningtable dog horse motorbike person pottedplant sheep sofa train tvmonitor'.split()
# 以输出网格大小绑定锚框。板上 VART 的实际返回顺序为 13、52、26，不能按数组下标推断。
ANCHORS={52:[(10,13),(16,30),(33,23)],26:[(30,61),(62,45),(59,119)],
         13:[(116,90),(156,198),(373,326)]}
def sigmoid(x):
    return 1./(1.+np.exp(-np.clip(x,-60.,60.)))
def nms(box,score,threshold=.45):
    """对一种类别做贪心去重。坐标是连续区间，面积不额外加 1。"""
    order=np.argsort(-score,kind='stable')
    area=(box[:,2]-box[:,0])*(box[:,3]-box[:,1])
    keep=[]
    while len(order)>0:
        i=order[0];keep.append(i)
        rest=order[1:]
        x0=np.maximum(box[i,0],box[rest,0]); y0=np.maximum(box[i,1],box[rest,1])
        x1=np.minimum(box[i,2],box[rest,2]); y1=np.minimum(box[i,3],box[rest,3])
        inter=np.maximum(x1-x0,0)*np.maximum(y1-y0,0)
        iou=inter/np.maximum(1e-7,area[i]+area[rest]-inter)
        order=rest[iou<=threshold]
    return keep
def decode(raw,info,width,height,threshold=.30,iou=.45):
    """先剔除低目标概率网格再算 20 类，避免 A53 全量处理 10647 组候选框。"""
    if not 0<threshold<1 or not 0<iou<1:raise ValueError('阈值应位于 0 到 1 之间')
    proposals=[]
    for data,t in zip(raw,info):
        n=data.shape[1]
        if n not in ANCHORS or data.shape!=(1,n,n,75):raise ValueError('输出维度不符')
        z=data.reshape(n,n,3,25)
        scale=np.float32(2.**(-t['fix']))
        # 若 objectness 小于阈值，乘上任何类别概率后仍不可能通过。
        sy,sx,ai=np.where(z[:,:,:,4].astype(np.float32)*scale>=np.log(threshold/(1.-threshold)))
        if not len(sx):continue
        v=z[sy,sx,ai].astype(np.float32)*scale
        scores=sigmoid(v[:,4:5])*sigmoid(v[:,5:])
        idx,labels=np.where(scores>=threshold)
        if not len(idx):continue
        centers=(sigmoid(v[idx,:2])+np.column_stack((sx[idx],sy[idx])))/n
        wh=np.exp(np.clip(v[idx,2:4],-20,20))*np.asarray(ANCHORS[n],np.float32)[ai[idx]]/416.
        xyxy=np.column_stack((centers-wh*.5,centers+wh*.5))
        xyxy=np.clip(xyxy,0.,1.)*np.array([width,height,width,height])
        proposals.append(np.column_stack((xyxy,scores[idx,labels],labels)))
    if not proposals:return []
    items=np.concatenate(proposals)
    items=items[(items[:,2]>items[:,0])&(items[:,3]>items[:,1])]
    out=[]
    for j,label in enumerate(LABELS):
        same=items[items[:,5]==j]
        if not len(same):continue
        for k in nms(same[:,:4],same[:,4],iou):
            out.append(dict(xyxy=same[k,:4].tolist(),label=label,class_id=j,score=float(same[k,4])))
    return sorted(out,key=lambda x:-x['score'])[:300]

class Detector:
    """预处理、VART 和 NMS 分段计时。JPEG 字节已在内存，绘制和读视频另计。"""
    def __init__(self):
        t=tick()
        self.hw=Dpu('yolo')
        self.backend='VART YOLOv3 VOC'
        self.scale=np.float32(2.**self.hw.input_fix/256.)
        self.lut=np.clip(np.rint(np.arange(256,dtype=np.float32)*self.scale),-128,127).astype(np.int8)
        import cv2
        cv2.setNumThreads(1)
        self.cv=cv2
        self.init_ms=(tick()-t)/1e6
    def predict(self,blob):
        a=tick()
        with Image.open(io.BytesIO(blob)) as im:
            if im.width*im.height>32000000:raise ValueError('图像尺寸超限')
            rgb=np.asarray(im.convert('RGB'))
        b=tick()
        return self._predict(rgb,a,b)
    def predict_bgr(self,frame):
        """视频帧已经解码，输入为 OpenCV BGR。避免反复 JPEG 编码和解码。"""
        a=tick()
        rgb=self.cv.cvtColor(frame,self.cv.COLOR_BGR2RGB)
        return self._predict(rgb,a,tick())
    def _predict(self,rgb,a,b):
        height,width=rgb.shape[:2]
        x=self.lut[self.cv.resize(rgb,(416,416),interpolation=self.cv.INTER_LINEAR)][None,...]
        c=tick()
        raw,meta=self.hw.run(x)
        d=tick()
        boxes=decode(raw,self.hw.out_info,width,height)
        e=tick()
        return dict(kind='detection',backend=self.backend,prediction=None,
                    class_name=boxes[0]['label'] if boxes else '未检出',
                    confidence=boxes[0]['score'] if boxes else 0.,boxes=boxes,
                    preprocess_ms=(c-a)/1e6,decode_or_color_ms=(b-a)/1e6,postprocess_ms=(e-d)/1e6,
                    e2e_ms=(e-a)/1e6,**meta)
    def close(self):self.hw.close()
    def __enter__(self):return self
    def __exit__(self,*_):self.close()

def annotate(image,boxes):
    """仅给检测输出画框。分类模型严禁使用此函数生成虚构的定位。"""
    image=image.convert('RGB').copy()
    d=ImageDraw.Draw(image)
    size=max(14,min(32,image.width//38))
    font=ImageFont.truetype(str(ROOT/'04_Datasets/public/NotoSansCJKsc-Regular.otf'),size)
    for obj in boxes:
        xy=[int(round(x)) for x in obj['xyxy']]
        label='%s  %.0f%%'%(obj['label'],obj['score']*100)
        color='#1BDCA0' if obj['label']=='person' else '#F4BE3C'
        d.rectangle(xy,outline=color,width=max(2,size//6))
        l,t,r,b=d.textbbox((0,0),label,font=font)
        x=max(0,min(xy[0],image.width-r-12));y=max(0,xy[1]-(b-t)-10)
        d.rectangle([x,y,x+r+10,y+b-t+8],fill=color)
        d.text((x+5,y-t+3),label,font=font,fill='#092032')
    return image
