"""单模型单任务执行器。控制面与推理线程分开，共享对象只在短锁内更新。"""
import base64
from collections import Counter, deque
from datetime import datetime, timezone
import math
from numbers import Integral
from queue import Empty, Full, Queue
import secrets
from threading import Event, RLock, Thread
from time import perf_counter

from capture import DisplayError, MAX_BLOB, SOURCES, camera_frames, demo_frames, devices, picture, public_file
from history import History

INDUSTRIAL = {"arm19", "dpu19", "v21"}
KNOWN = INDUSTRIAL | {"sample", "yolo", "yolo8lab"}
REVIEW_MODES = {"review", "none", "all"}
MAX_TASK_FRAMES = 10000
TERMINAL = {"idle", "stopped", "done", "error"}


class Busy(DisplayError):
    """并发启动、过期任务、输入背压等可恢复冲突。"""


def b64(blob):
    return base64.b64encode(blob).decode("ascii")


def number(value, low=0.0, high=1.0):
    if isinstance(value, (str, bytes, bool)) or value is None:
        raise DisplayError("数值类型错误。")
    try:
        n = float(value)
    except (ValueError, TypeError, OverflowError) as exc:
        raise DisplayError("数值类型错误。") from exc
    if not math.isfinite(n) or not low <= n <= high:
        raise DisplayError("数值超出允许的范围。")
    return n


def safe_text(value, default=""):
    if not isinstance(value, str):
        return default
    return " ".join(value.split())[:96] or default


def clean_result(value, model_id, width, height):
    """把模型返回值转为有限的原生数。分类不接受或绘制任何定位框。

    检测坐标为原图像素，前端再按预览画布比例还原。仅允许实际返回的有效矩形。
    """
    if not isinstance(value, dict) or value.get("kind") not in ("classification", "detection"):
        raise DisplayError("模型返回类型错误。")
    result = {"kind": value["kind"], "backend": safe_text(value.get("backend"), model_id),
              "boxes": [], "prediction": None, "class_name": "", "confidence": None}
    for key in ("e2e_ms", "model_ms", "preprocess_ms", "postprocess_ms"):
        v = value.get(key)
        # 未测的阶段保持为空，严禁合成零延迟。
        result[key] = None if v is None else number(v, 0.0, 3600000.0)
    if result["kind"] == "classification":
        idx = value.get("prediction")
        if not isinstance(idx, Integral) or isinstance(idx, bool) or not 0 <= idx < (19 if model_id in INDUSTRIAL else 10000):
            raise DisplayError("分类编号不在模型范围。")
        result.update(prediction=int(idx), class_name=safe_text(value.get("class_name"), "类别 " + str(idx)),
                      confidence=number(value.get("confidence")))
    else:
        boxes = value.get("boxes")
        if not isinstance(boxes, (list, tuple)) or len(boxes) > 300:
            raise DisplayError("检测框格式异常。")
        for obj in boxes:
            if not isinstance(obj, dict) or not isinstance(obj.get("xyxy"), (list, tuple)) or len(obj["xyxy"]) != 4:
                raise DisplayError("检测坐标必须为原图四元组。")
            x1, y1, x2, y2 = [number(q, -100000, 100000) for q in obj["xyxy"]]
            x1, y1 = max(x1, 0), max(y1, 0)
            x2, y2 = min(x2, width), min(y2, height)
            if x1 < x2 and y1 < y2:
                result["boxes"].append({"xyxy": [x1, y1, x2, y2],
                                        "label": safe_text(obj.get("label"), "目标"),
                                        "score": number(obj.get("score"))})
        if result["boxes"]:
            best = max(result["boxes"], key=lambda r: r["score"])
            result.update(class_name=best["label"], confidence=best["score"])
        else:
            result.update(class_name="未检出目标")
    result["box_count"] = len(result["boxes"])
    return result


def review_reason(row, settings):
    # 这里给出人工复核建议。19 类任务没有已确认的 OK 编号，不代替产线剔除判据。
    if row["kind"] == "detection":
        return "含检测目标" if row["box_count"] else ""
    reasons = []
    if row["confidence"] < settings["min_confidence"]:
        reasons.append("低置信度")
    if settings["model_id"] in INDUSTRIAL and row["prediction"] in settings["review_classes"]:
        reasons.append("关注类别")
    return " · ".join(reasons)


def validate_request(opts, models, cameras):
    permitted = {"model_id", "source", "device", "review_classes", "min_confidence", "save_mode", "max_frames"}
    if not isinstance(opts, dict) or set(opts) - permitted:
        raise DisplayError("任务设置包含无法识别的选项。")
    model_id, source = opts.get("model_id"), opts.get("source")
    if not isinstance(model_id, str) or model_id not in models:
        raise DisplayError("当前模型不可用，请重新检测后端。")
    if not isinstance(source, str) or source not in SOURCES:
        raise DisplayError("请选择有效来源。")
    # 研究模型仅使用固定摘要的内置公开样图和视频。就算绕过网页也不可提交其它来源。
    if model_id == "yolo8lab" and source not in {"demo_image", "demo_video"}:
        raise DisplayError("YOLOv8n 研究演示仅支持内置公开示例。")
    device = opts.get("device", "")
    if not isinstance(device, str) or (source == "camera" and device not in {d["id"] for d in cameras}):
        raise DisplayError("请连接并选择已识别的 USB UVC 相机。")
    mode = opts.get("save_mode", "review")
    if not isinstance(mode, str) or mode not in REVIEW_MODES:
        raise DisplayError("无效留样规则。")
    classes = opts.get("review_classes", [])
    if (not isinstance(classes, list) or len(classes) > 19
            or any(type(i) is not int or not 0 <= i < 19 for i in classes)):
        raise DisplayError("关注类别编号应为 0 到 18。")
    limit = opts.get("max_frames", MAX_TASK_FRAMES)
    if type(limit) is not int or not 1 <= limit <= MAX_TASK_FRAMES:
        raise DisplayError("帧数上限应为 1 到 10000。")
    if source == "image_batch" and not 2 <= limit <= 128:
        raise DisplayError("每批请选择 2 至 128 张图片。")
    return {"model_id": model_id, "source": source, "device": device if source == "camera" else "",
            "save_mode": mode, "min_confidence": number(opts.get("min_confidence", .8)),
            "review_classes": sorted(set(classes)) if model_id in INDUSTRIAL else [], "max_frames": limit}


class Runtime:
    def __init__(self, root, backend, history_root):
        self.root = root
        self.backend = backend
        self.history = History(history_root)
        self.lock = RLock()
        self.worker = None
        self.broken = False
        self.shutdown = False
        self.image_blob = None
        self.image_preview = None
        self.stop_event = Event()
        self.video_frames = Queue(maxsize=1)
        self.stream_done = False
        self.models = {}
        self.cameras = []
        self.last_contact = perf_counter()
        self.status, self.message = "idle", "等待选择输入"
        self._clear()
        self.rescan()

    def _clear(self):
        self.run_id = ""
        self.opts = {}
        self.latest, self.preview = None, None
        self.received = 0  # 已成功放入单槽队列的图片数，独立于完成推理的帧数。
        self.processed = self.reviewed = self.saved = self.objects = 0
        self.times = deque(maxlen=30)
        self.totals = Counter()
        self.first_done = None
        self.init_ms = None

    def rescan(self):
        with self.lock:
            if self.status not in TERMINAL:
                raise Busy("请先停止当前任务。")
            supported = self.backend.available()
            self.models = {k: safe_text(v, k) for k,v in supported.items() if k in KNOWN}
            self.cameras = devices()
            return {"models": self.models, "devices": self.cameras}

    def set_image(self, blob):
        width, height, _, preview = picture(blob)
        with self.lock:
            if self.status not in TERMINAL:
                raise Busy("已有任务正在读取输入，请先停止。")
            self.image_blob, self.image_preview = blob, b64(preview)
            return {"width": width, "height": height, "preview": self.image_preview}

    def status_view(self, preview=False, touch=True):
        with self.lock:
            if touch:
                self.last_contact = perf_counter()
            elapsed = self.times[-1] - self.times[0] if len(self.times) > 1 else 0
            window_fps = (len(self.times) - 1) / elapsed if elapsed > 0 else None
            duration = self.times[-1] - self.first_done if self.first_done is not None else 0
            view = {
                "status": self.status, "running": self.status not in TERMINAL,
                "message": self.message, "run_id": self.run_id,
                "models": self.models, "devices": self.cameras, "sources": SOURCES, "settings": self.opts,
                "processed": self.processed, "review_count": self.reviewed, "saved_count": self.saved,
                "object_count": self.objects, "counts": dict(self.totals), "init_ms": self.init_ms,
                "fps": window_fps, "mean_fps": (self.processed - 1) / duration if duration > 0 else None,
                "last": self.latest, "has_upload": self.image_blob is not None,
                "stream_ready": self.opts.get("source") in ("browser_video", "image_batch") and self.status == "running"
                                and not self.video_frames.full() and not self.stream_done,
                "locked": self.broken,
            }
            if preview:
                view["preview"] = self.preview
        view.update(self.history.summary())
        return view

    def start(self, opts):
        with self.lock:
            if self.shutdown or self.broken:
                raise Busy("后端已锁定，请确认资源释放后重新启动服务。")
            if self.status not in TERMINAL or (self.worker and self.worker.is_alive()):
                raise Busy("一个任务正在运行，请等待释放后再切换。")
            config = validate_request(opts, self.models, self.cameras)
            if config["source"] == "upload_image" and self.image_blob is None:
                raise DisplayError("请先上传图片。")
            self._clear()
            self.run_id = secrets.token_hex(12)
            self.opts = config
            self.last_contact = perf_counter()
            self.stop_event = Event()
            self.video_frames = Queue(maxsize=1)
            self.stream_done = False
            self.status, self.message = "starting", "正在加载模型"
            self.worker = Thread(target=self._run, name="kvi-inference", daemon=False)
            self.worker.start()
            return {"run_id": self.run_id, "status": self.status}

    def push(self, run, blob, media_s, position=None):
        # 浏览器负责本地视频解码。一次请求只带一张像素帧，队列满时调用方等候。
        with self.lock:
            mode = self.opts.get("source")
            if (run != self.run_id or mode not in ("browser_video", "image_batch")
                    or self.status != "running" or self.stream_done):
                raise Busy("输入任务已结束或切换。")
            self.last_contact = perf_counter()
            if mode == "image_batch":
                # 每批只有一次模型加载。上传序号从 1 开始，返回成功后才能递增。
                # 前端无需上传电脑文件名。原始字节在 _one 内经 picture 检查，禁止先转为有损 JPEG。
                if blob is None or type(position) is not int or position != self.received + 1:
                    raise DisplayError("图片序号缺失、重复或错位，已拒绝该帧。")
                if not isinstance(blob, bytes) or not 0 < len(blob) <= MAX_BLOB:
                    raise DisplayError("图片为空或超过 8 MiB。")
                try:
                    self.video_frames.put_nowait((blob, None))
                except Full as exc:
                    raise Busy("处理队列已满，请稍后重试。") from exc
                self.received += 1
                self.stream_done = self.received == self.opts["max_frames"]
                return {"accepted": True, "position": self.received}
            if position is not None:
                raise DisplayError("错误的文件来源。")
            if blob is None:
                self.stream_done = True
                return {"accepted": True}
            if not blob.startswith(b"\xff\xd8"):
                raise DisplayError("浏览器视频只接收 JPEG 帧。")
            try:
                self.video_frames.put_nowait((blob, number(media_s, 0, 86400)))
            except Full as exc:
                raise Busy("处理队列已满，请稍后重试。") from exc
            return {"accepted": True}

    def push_batch(self, run, start, lengths, payload):
        """批量模式的原始图片包。一个包占一个槽，总长不超过单图上限。
        只认可连续序号和已知长度。模型准备期间可放入第一包；出现错误或停止后拒绝后续包。
        """
        if (type(start) is not int or not isinstance(payload, bytes) or
                not isinstance(lengths, tuple) or not 1 <= len(lengths) <= 32 or
                any(type(n) is not int or not 0 < n <= MAX_BLOB for n in lengths)
                or len(payload) > MAX_BLOB or sum(lengths) != len(payload)):
            raise DisplayError("图片包长度或条数不匹配。")
        end = start + len(lengths) - 1
        expiry = perf_counter() + 12
        while True:
            with self.lock:
                if (not run or run != self.run_id or self.opts.get("source") != "image_batch"
                        or self.status not in ("starting", "running") or self.stream_done):
                    raise Busy("任务已结束，未提交这一包图片。")
                if start != self.received + 1 or end > self.opts["max_frames"]:
                    raise DisplayError("批内图片序号不连续或超过总张数。")
                if not self.video_frames.full():
                    # 写入端共用短锁，消费端只取不放。队列满时不占着锁等待推理。
                    self.video_frames.put_nowait((payload, lengths))
                    self.received = end
                    self.stream_done = end == self.opts["max_frames"]
                    self.last_contact = perf_counter()
                    return {"accepted": True, "position": end}
                stop = self.stop_event
            if stop.wait(.015) or perf_counter() >= expiry:
                raise Busy("前一包尚未消费或任务已停止，未提交下一包。")

    def stop(self, run=None, close=False):
        with self.lock:
            if run and run != self.run_id:
                raise Busy("任务已切换，停止请求未生效。")
            if close:
                self.shutdown = True
            if self.status not in TERMINAL:
                self.status, self.message = "stopping", "等待当前帧结束，正在释放设备"
                self.stop_event.set()
            return {"status": self.status, "run_id": self.run_id}

    def close(self):
        self.stop(close=True)
        if self.worker:
            # 等待正在执行的硬件前向完成，禁止强制重置共享的加速器。
            self.worker.join()

    def _frames(self):
        source = self.opts["source"]
        if source == "upload_image":
            yield self.image_blob, None
        elif source == "demo_image":
            yield public_file(self.root), None
        elif source == "demo_video":
            begin = perf_counter()
            for blob, t in demo_frames(self.root):
                if self.stop_event.wait(max(0, begin + t - perf_counter())):
                    break
                yield blob, t
        elif source == "camera":
            yield from camera_frames(self.opts["device"], self.stop_event)
        else:
            last_input = perf_counter()
            while not self.stop_event.is_set():
                if self.stream_done and self.video_frames.empty():
                    break
                try:
                    frame = self.video_frames.get(timeout=.25)
                except Empty:
                    if perf_counter() - last_input > 25:
                        raise DisplayError("25 秒内未收到下一帧，任务已停止。请检查连接和文件。")
                    continue
                last_input = perf_counter()
                if source == "image_batch" and isinstance(frame[1], tuple):
                    # 每次只切出正在推理的那张。_one 在调用模型前再验证格式、像素和尺寸。
                    offset = 0
                    for size in frame[1]:
                        if self.stop_event.is_set():
                            return
                        yield frame[0][offset:offset+size], None
                        offset += size
                    del frame
                    last_input = perf_counter()
                else:
                    yield frame

    def _run(self):
        model, stream = None, None
        terminal, note = "done", "本次任务完成"
        try:
            t0 = perf_counter()
            model = self.backend.make(self.opts["model_id"])
            with self.lock:
                self.init_ms = (perf_counter() - t0) * 1000
                if not self.stop_event.is_set():
                    self.status, self.message = "running", SOURCES[self.opts["source"]] + " · 正在推理"
            stream = self._frames()
            while not self.stop_event.is_set():
                if self.opts["source"] == "camera" and perf_counter() - self.last_contact > 45:
                    terminal, note = "stopped", "页面失去联系，已自动关闭相机"
                    break
                before = perf_counter()
                try:
                    blob, media_time = next(stream)
                except StopIteration:
                    break
                capture_ms = (perf_counter() - before) * 1000
                if self.stop_event.is_set():
                    break
                self._one(model, blob, media_time, capture_ms)
                if self.processed >= self.opts["max_frames"]:
                    note = ("批量抽检完成，共 %d 张" % self.processed if self.opts["source"] == "image_batch"
                            else "已达到本次处理帧数上限")
                    break
            if self.stop_event.is_set():
                terminal, note = "stopped", "已停止，设备已释放"
            elif self.processed == 0:
                raise DisplayError("本次未取得有效图像，请检查输入。")
        except DisplayError as exc:
            terminal, note = "error", str(exc)
        except Exception as exc:
            terminal, note = "error", "模型或采集后端执行失败，请检查部署、权限和设备占用。"
            print("SmartCamera backend", type(exc).__name__, flush=True)
        finally:
            # 先停采集，再关模型。即使前者失败也必须尝试释放后者。
            for resource in (stream, model):
                if resource is None:
                    continue
                try:
                    resource.close()
                except Exception as exc:
                    print("SmartCamera release", type(exc).__name__, flush=True)
                    self.broken = True
                    terminal, note = "error", "无法确认资源释放，后续任务已锁定。请管理员检查。"
            with self.lock:
                self.status, self.message = terminal, note
                # 提前停止与解码失败后也及时归还尚未消费的图像。
                self.video_frames = Queue(maxsize=1)

    def _one(self, model, blob, stamp, capture_ms):
        w, h, ext, preview = picture(blob)
        # 对上传工业图片直接传入未重编码 blob。相机和视频使用各自的已解码帧。
        settings = self.opts
        row = clean_result(model.predict(blob), settings["model_id"], w, h)
        row.update(id=secrets.token_hex(12), run=self.run_id,
                   utc=datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
                   frame=self.processed+1, media_s=stamp, source=settings["source"],
                   model=settings["model_id"], capture_ms=capture_ms, width=w, height=h,
                   min_confidence=settings["min_confidence"], review_classes=settings["review_classes"],
                   save_mode=settings["save_mode"], file="")
        row["review"] = review_reason(row, settings)
        save = settings["save_mode"] == "all" or (bool(row["review"]) and settings["save_mode"] == "review")
        if not self.history.append(row, blob, ext, save):
            raise DisplayError("记录未能写入，已停止。请先归档，检查磁盘容量和目录权限。")
        encoded = b64(preview)
        with self.lock:
            now = perf_counter()
            if self.first_done is None:
                self.first_done = now
            self.times.append(now)
            self.processed += 1
            self.reviewed += int(bool(row["review"]))
            self.saved += int(bool(row["file"]))
            self.objects += row["box_count"]
            if row["kind"] == "classification":
                self.totals[row["class_name"]] += 1
            else:
                self.totals.update(b["label"] for b in row["boxes"])
            # 结果和预览成对发布，浏览器永远拿到同一帧的数据。
            self.latest, self.preview = row, encoded
