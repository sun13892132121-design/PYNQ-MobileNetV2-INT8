"""用公开测试图和文件视频验证板载 YOLOv3。未标注样本只测试功能与速度，不推导 mAP。"""
import json,sys,argparse
from time import perf_counter
from pathlib import Path
import numpy as np
from PIL import Image
from yolo_voc import ROOT,Detector,annotate
sys.path.insert(0,str(ROOT/'15_Benchmark'))
from telemetry import Monitor
from roll_metrics import stats,csv_out,json_out
def bench(out,cap=120):
    import cv2
    media=ROOT/'04_Datasets/public'
    frame=media/'demo.jpg'
    out.mkdir(exist_ok=False,parents=True)
    with Detector() as model:
        img=frame.read_bytes()
        for _ in range(4):model.predict(img)
        one=model.predict(img)
        print('图像',[(r['label'],round(r['score'],3)) for r in one['boxes']],flush=True)
        with Image.open(frame) as im:annotate(im,one['boxes']).save(out/'detected.jpg',quality=95)
        json_out(out/'image.json',one)
        photo=[model.predict(img) for _ in range(20)]
        photo_times=[{k:v for k,v in row.items() if k.endswith('_ms')} for row in photo]
        csv_out(out/'photo.csv',photo_times)
        assert all(d['boxes']==one['boxes'] for d in photo)
        reader=cv2.VideoCapture(str(media/'demo.avi'))
        assert reader.isOpened()
        nominal=reader.get(cv2.CAP_PROP_FPS)
        rows=[];boxes=[]; previews=[]
        mon=Monitor(.1)
        mon.start();a=perf_counter()
        try:
            for i in range(cap):
                t=perf_counter()
                ok,bgr=reader.read()
                t1=perf_counter()
                if not ok:break
                res=model.predict_bgr(bgr)
                end=perf_counter()
                rows.append(dict(frame=i+1,objects=len(res['boxes']),video_read_ms=(t1-t)*1000,
                                 frame_ms=(end-t)*1000,**{k:v for k,v in res.items() if k.endswith('_ms')}))
                boxes.append(res['boxes'])
                if i in (0,29,59,89,119):previews.append((i,bgr))
                if (i+1)%30==0:print('文件视频',i+1,flush=True)
        finally:
            dur=perf_counter()-a;mon.stop();reader.release()
        if len(rows)!=cap:raise RuntimeError('视频帧数不完整')
        energy=mon.save(out,len(rows))
        csv_out(out/'video.csv',rows)
        json_out(out/'boxes.json',boxes)
        for i,mat in previews:
            annotate(Image.fromarray(mat[:,:,::-1]),boxes[i]).save(out/('frame_%03d.jpg'%(i+1)),quality=95)
        summary={'model':model.hw.info,'init_ms':model.init_ms,'warmup':4,'batch':1,
          'source':'OpenCV vtest.avi 公开文件，按能达到的最大速度解码','native_fps':nominal,
          'photo':{k:stats([r[k] for r in photo_times]) for k in photo_times[0]},
          'photo_detections':len(one['boxes']),'video_frames':len(rows),'video_boxes':sum(map(len,boxes)),
          'frames_with_objects':sum(bool(objs) for objs in boxes),'wall_s':dur,'wall_fps':len(rows)/dur,
          'video':{k:stats([r[k] for r in rows]) for k in rows[0] if k.endswith('_ms')},
          'mean_W':energy['mean_W'],'frames_per_joule':energy['frames_per_joule']}
        json_out(out/'summary.json',summary)
        print('YOLO 验证',len(rows),'帧',summary['video_boxes'],'个框，循环 FPS',round(summary['wall_fps'],3),
              'VART ms',round(summary['video']['model_ms']['mean'],3),flush=True)
if __name__=='__main__':
    p=argparse.ArgumentParser()
    p.add_argument('--out',type=Path,required=True)
    p.add_argument('--frames',type=int,choices=range(1,121),default=120)
    a=p.parse_args()
    bench(a.out,a.frames)
