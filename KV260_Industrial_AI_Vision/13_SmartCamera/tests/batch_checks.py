"""用内存中的合成图验证多图队列、异常回收和顺序。此测试不使用 FPGA，不能用于测速。"""
from pathlib import Path
from threading import Event
from tempfile import TemporaryDirectory
from io import BytesIO
import sys, time
from PIL import Image

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))
from camera_runtime import Runtime, Busy
from capture import DisplayError

def sample(fmt, width):
    buf=BytesIO()
    Image.new("RGB",(width,14),(13,127,97)).save(buf,format=fmt)
    return buf.getvalue()

class Probe:
    """门控第一帧，第二帧填满单槽，第三帧第一次提交必然遇到反压。"""
    def __init__(self):
        self.loads=self.releases=0
        self.seen=[]
        self.block=Event()
        self.first=Event()
    def available(self):
        return {"arm19":"顺序测试桩","yolo8lab":"仅公开示例"}
    def make(self,kind):
        assert kind=="arm19"
        self.loads+=1
        return self
    def predict(self,blob):
        self.seen.append(blob)
        self.first.set()
        if not self.block.wait(5):raise RuntimeError('单元测试超时')
        return dict(kind="classification",prediction=0,confidence=.75)
    def close(self):
        self.releases+=1

def expect(exc,fn):
    try:fn()
    except exc:return
    raise AssertionError("预期拒绝异常输入")

def wait_state(app, goal):
    start=time.monotonic()
    while time.monotonic()-start<5:
        cur=app.status_view()
        if cur["status"]==goal:
            if goal in ("stopped","done","error"):
                app.worker.join(2)
                assert not app.worker.is_alive()
            return cur
        time.sleep(.008)
    raise AssertionError((goal,cur["status"],cur["message"]))

def test(folder):
    probe=Probe()
    app=Runtime(HERE.parent,probe,folder)
    opts=dict(model_id="arm19",source="image_batch",save_mode="none",max_frames=3)
    images=[sample(kind,width) for width,kind in enumerate(("PNG","BMP","JPEG"),13)]
    try:
        for bad in [dict(max_frames=1),dict(max_frames=129),dict(max_frames=True),dict(model_id="yolo8lab")]:
            expect(DisplayError,lambda:app.start({**opts,**bad}))
        run=app.start(opts)['run_id']
        wait_state(app,"running")
        expect(Busy,lambda:app.start(opts))
        expect(Busy,lambda:app.push("wrong",images[0],0,1))
        expect(DisplayError,lambda:app.push(run,None,None))
        for wrong in [None,0,True,3,2]:
            expect(DisplayError,lambda:app.push(run,images[0],0,wrong))
        assert app.push(run,images[0],0,1)["position"]==1
        assert probe.first.wait(2)
        expect(DisplayError,lambda:app.push(run,images[0],0,1))
        assert app.push(run,images[1],0,2)["position"]==2
        expect(Busy,lambda:app.push(run,images[2],0,3))
        assert app.received==2
        probe.block.set()
        for _ in range(200):
            try:
                assert app.push(run,images[2],0,3)["position"]==3
                break
            except Busy:time.sleep(.01)
        out=wait_state(app,"done")
        assert probe.seen==images and probe.loads==probe.releases==1
        assert out["processed"]==3 and out["last"]["media_s"] is None
        assert out["last"]["frame"]==3 and out["last"]["width"]==15 and out["saved_count"]==0
        expect(Busy,lambda:app.push(run,images[0],0,4))
        run=app.start(opts)["run_id"]
        wait_state(app,"running")
        app.push(run,b"not an image",0,1)
        assert wait_state(app,"error")["processed"]==0
        assert probe.loads==probe.releases==2
        run=app.start(opts)["run_id"]
        wait_state(app,"running")
        app.stop(run)
        assert wait_state(app,"stopped")["processed"]==0
        assert probe.loads==probe.releases==3
        # 单图路径使用原有入口，上一批的未完成帧不能混入。
        app.set_image(images[1])
        app.start(dict(model_id="arm19",source="upload_image",save_mode="none"))
        assert wait_state(app,"done")["processed"]==1
        assert probe.loads==probe.releases==4 and probe.seen==images+[images[1]]
        # 新协议另外检查按长度拼包、重复序号、跨包边界、总长度与停止顺序。
        run=app.start(opts)["run_id"]
        first=images[0]+images[1]
        for bad in [(),(10,),(0,len(first)),(-1,len(first)+1), (True,len(first)-1),(1,)*33]:
            expect(DisplayError,lambda:app.push_batch(run,1,bad,first))
        sizes=tuple(map(len,images[:2]))
        expect(Busy,lambda:app.push_batch("stale",1,sizes,first))
        expect(DisplayError,lambda:app.push_batch(run,2,sizes,first))
        assert app.push_batch(run,1,sizes,first)["position"]==2
        expect(DisplayError,lambda:app.push_batch(run,1,sizes,first))
        expect(DisplayError,lambda:app.push_batch(run,3,sizes,first))
        assert app.push_batch(run,3,(len(images[2]),),images[2])["position"]==3
        out=wait_state(app,"done")
        assert out["processed"]==3 and out["last"]["width"]==15
        assert probe.loads==probe.releases==5 and probe.seen[-3:]==images
        report=app.history.image_batch(run,3)
        assert report["run_id"]==run and len(report["rows"])==3
        where=report["header"].index("帧序号")
        assert [item[where] for item in report["rows"]]==[1,2,3]
        assert "本机文件名" not in report["header"]
        for id0,n in [(run,2),(run,4),(run,129),("",3),("0"*24,3),(run,True)]:
            expect(ValueError,lambda:app.history.image_batch(id0,n))
        run=app.start(opts)["run_id"]
        assert app.push_batch(run,1,(len(images[0]),3,len(images[2])),images[0]+b"BAD"+images[2])["position"]==3
        assert wait_state(app,"error")["processed"]==1
        assert probe.loads==probe.releases==6 and app.video_frames.empty()
        print("BATCH_TEST_OK order=3 loads=6 releases=6 original_bytes=PNG_BMP_JPEG")
    finally:
        probe.block.set()
        app.close()

if __name__=="__main__":
    if not __debug__:raise RuntimeError("测试需要启用断言")
    with TemporaryDirectory() as temp:test(Path(temp))
