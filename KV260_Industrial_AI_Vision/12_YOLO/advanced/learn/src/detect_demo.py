"""Single-image public research demo. No downloads or overlays. Run inside an approved package.

Before use: read NOTICE.txt and upstream model licenses. Research only.
Dependencies: NumPy, OpenCV 4.5.2, Python 3.9.
The DPU path also needs the verified B4096 application, VART and XIR 3.0 on KV260.
Example: python3 -B detect_demo.py --model v8n --backend dpu --sample 4
"""
import argparse,json,os,uuid
from pathlib import Path
import cv2
import numpy as np
from research_runtime import HERE,ResearchDetector,sha256
from verify_arm import sample

COLORS=((202,242,45),(68,213,255),(255,194,111),(155,146,247),(122,246,176),(215,166,247))


# 〔原第 18 行〕输入原始 JPEG 再次解码并核对尺寸，用检测输出的原图坐标绘图。
# 绘制和保存不进入测量。检测结果来自已经返回的模型输出。
def annotate(blob,record):
    """Draw source-pixel coordinates, best score first in the JSON, highest drawn last."""
    src=cv2.imdecode(np.frombuffer(blob,np.uint8),cv2.IMREAD_COLOR|cv2.IMREAD_IGNORE_ORIENTATION)
    if src is None or src.shape[:2]!=(record['height'],record['width']):
        raise ValueError('image dimensions changed')
    h,w=src.shape[:2]
    # Keep all labels outside the camera frame. Use the same rank and color on boxes and in the rail.
    font=cv2.FONT_HERSHEY_SIMPLEX
    # 〔原第 26 行〕显示区只为置信度最高的前 12 个框放置标签，JSON 保留全部结果。
    # 没有检测结果时仍然保存原图和 0 个检测的记录。
    boxes=record['boxes']
    count=len(boxes)
    shown=min(count,12)
    rail=274
    height=max(h,126+shown*30)
    canvas=np.full((height,w+rail,3),(38,30,24),np.uint8)
    y_camera=(height-h)//2
    canvas[y_camera:y_camera+h,:w]=src
    frame=canvas[y_camera:y_camera+h,:w]
    def label(text,x,y,size=.45,tint=(238,241,242),thickness=1):
        cv2.putText(canvas,text,(x,y),font,size,tint,thickness,cv2.LINE_AA)
    def badge(pic,x,y,n,color):
        s=str(n)
        tw=cv2.getTextSize(s,font,.39,1)[0][0]
        # 〔原第 40 行〕先画低分框后画高分框，屏幕显示用四舍五入的像素坐标。评估仍用 JSON 内未取整的
        # xyxy，禁止读取截图反推精度。
        cv2.rectangle(pic,(x,y),(x+20,y+17),color,-1)
        cv2.putText(pic,s,(x+10-tw//2,y+13),font,.39,(16,26,28),1,cv2.LINE_AA)
    coords=[]
    for i,box in enumerate(boxes):
        a,b,c,d=[int(round(x)) for x in box['xyxy']]
        coords.append((a,b,min(w-1,c),min(h-1,d)))
    for i in reversed(range(count)):
        # 〔原第 47 行〕在边角候选位置中选择与已放标签重叠较小的位置。
        # 序号和颜色同步出现在画面和右侧列表，保持类别名与具体框的对应关系。
        a,b,c,d=coords[i]
        cv2.rectangle(frame,(a,b),(c,d),COLORS[i%len(COLORS)],max(1,round(w/375)),cv2.LINE_AA)
    taken=[]
    for i in range(shown):
        a,b,c,d=coords[i]
        ideal=[(a,b),(c-20,b),(a,d-17),(c-20,d-17),(a-20,b),(a,b-17),(c,b),(a,d)]
        candidates=[(min(w-22,max(0,x)),min(h-19,max(0,y))) for x,y in ideal]
        x,y=min(candidates,key=lambda p:sum(abs(p[0]-x0)<23 and abs(p[1]-y0)<20 for x0,y0 in taken))
        badge(frame,x,y,i+1,COLORS[i%len(COLORS)])
        taken.append((x,y))
    label('KV260   /   PUBLIC SAMPLE',w+16,24,.40,(156,176,182))
    label(str(count)+' detections',w+16,53,.63,(244,248,248),2)
    cv2.line(canvas,(w+16,69),(w+rail-16,69),(75,63,49),1)
    for i,box in enumerate(boxes[:shown]):
        y=95+i*30
        color=COLORS[i%len(COLORS)]
        badge(canvas,w+16,y-13,i+1,color)
        name=box['label']
        length=cv2.getTextSize(name,font,1.,1)[0][0]
        label(name,w+47,y,min(.46,144/max(length,1)))
        conf=format(box['score'],'.1%')
        tw=cv2.getTextSize(conf,font,.44,1)[0][0]
        label(conf,w+rail-16-tw,y,.44,color)
    tail='Top 12 shown   /   all boxes in JSON' if count>12 else 'COCO val2017   /   score >= 0.25'
    label(tail,w+16,height-15,.37,(156,176,182))
    ok,jpg=cv2.imencode('.jpg',canvas,[cv2.IMWRITE_JPEG_QUALITY,95])
    if not ok:raise RuntimeError('image encoding failed')
    return jpg.tobytes()


# 〔原第 77 行〕演示入参只接受打包好的 5 张公开照片，默认第 4 张。检查清单和原始字节，
# 绝不从公司数据目录随机取图。
def run(model,backend,index=4):
    if index not in range(1,6):raise ValueError('choose a public sample from 1 to 5')
    cfg=json.loads((HERE/'assets.json').read_text(encoding='utf-8'))
    check=cfg['models'][model][backend]
    path=HERE/'smoke'/'manifest.json'
    if sha256(path)!=cfg['datasets']['smoke']['sha256']:raise ValueError('invalid manifest')
    first=json.loads(path.read_text(encoding='utf-8'))['images'][index-1]
    blob=sample(first,path.parent)
    # 〔原第 85 行〕为单张图创建运行器，完成后释放。这里没有独立预热，单图输出用于核查类别、
    # 分数与坐标，不能当作稳定帧率。
    detector=ResearchDetector(model,backend,threads=3)
    try:record=detector.predict(blob)
    finally:detector.close()
    record.update(image_id=first['id'],image_sha256=first['sha256'],model_sha256=check['sha256'],
                  thresholds={'confidence':.25,'iou':.45},nms='C11' if os.environ.get('KVI_C_NMS')=='1' else 'numpy',
                  timing_note='one cold frame, not a benchmark',license_notice='read NOTICE.txt before use')
    # 〔原第 91 行〕结果目录使用随机编号且拒绝覆盖。保存由同一检测记录得到的 JPEG 和未取整的 JSON，
    # 人工和脚本可以分别检查。
    target=HERE/'results'/('demo_'+model+'_'+uuid.uuid4().hex[:12])
    target.mkdir(parents=True,exist_ok=False)
    (target/'overlay.jpg').write_bytes(annotate(blob,record))
    (target/'prediction.json').write_text(json.dumps(record,ensure_ascii=False,indent=2,allow_nan=False),encoding='utf-8')
    print('MODEL',record['backend'],'IMAGE',first['id'],'BOXES',len(record['boxes']))
    for b in record['boxes']:
        print(b['label'],format(b['score'],'.3f'),[round(x,2) for x in b['xyxy']])
    print('DEMO_DIR',str(target))
    return target


# 〔原第 102 行〕CLI 限定模型和后端，显式 --sample 4 能复查同一公开图。切换到 DPU
# 前先验证当前硬件环境和资源。
if __name__=='__main__':
    args=argparse.ArgumentParser(description=__doc__)
    args.add_argument('--model',choices=('v5s','v8n'),required=True)
    args.add_argument('--backend',choices=('arm','dpu'),required=True)
    args.add_argument('--sample',type=int,choices=range(1,6),default=4)
    opt=args.parse_args()
    run(opt.model,opt.backend,opt.sample)
