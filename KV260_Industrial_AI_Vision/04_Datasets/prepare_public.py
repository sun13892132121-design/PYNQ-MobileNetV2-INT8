"""PC 将公开测试视频前 12 秒等比例转成 MJPEG。原片帧率由文件读取，不制造检测数据。"""
from pathlib import Path
import cv2,hashlib,json
root=Path(__file__).resolve().parent/'public'
cap=cv2.VideoCapture(str(root/'vtest.avi'))
assert cap.isOpened()
fps=cap.get(cv2.CAP_PROP_FPS)
assert 1 <= fps <= 60
width=640;height=round(width*cap.get(cv2.CAP_PROP_FRAME_HEIGHT)/cap.get(cv2.CAP_PROP_FRAME_WIDTH)/2)*2
dst=root/'demo.avi'
writer=cv2.VideoWriter(str(dst),cv2.VideoWriter_fourcc(*'MJPG'),fps,(width,height))
assert writer.isOpened()
try:
    for i in range(int(fps*12)):
        ok,frame=cap.read()
        assert ok
        writer.write(cv2.resize(frame,(width,height),interpolation=cv2.INTER_AREA))
finally:
    cap.release();writer.release()
cap=cv2.VideoCapture(str(dst))
n=0
while cap.read()[0]: n+=1
cap.release()
assert n == int(fps*12)
info=dict(codec='MJPG',fps=fps,frames=n,width=width,height=height,sha256=hashlib.sha256(dst.read_bytes()).hexdigest())
(root/'demo.json').write_text(json.dumps(info,indent=2),encoding='utf-8')
print(info)
