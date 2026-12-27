"""智能相机输入层。只处理系统内置文件、浏览器传入的像素和明确选择的 UVC 设备。"""
import hashlib
import io
import os
from pathlib import Path
import re
import stat
from time import perf_counter

from PIL import Image

PHOTO_SHA = "c02019c4979c191eb739ddd944445ef408dad5679acab6fd520ef9d434bfbc63"
VIDEO_SHA = "1bae38e25f193bc059c64762bc7258b316f2e55e7cc7001acf117092a48f29e2"
MAX_BLOB = 8 * 1024 * 1024
MAX_PIXELS = 12_500_000
BILINEAR = getattr(Image, "Resampling", Image).BILINEAR
SOURCES = {"demo_image": "公开示例图片", "demo_video": "公开视频文件",
           "image_batch": "多图抽检", "upload_image": "上传的图片", "browser_video": "本地视频文件", "camera": "USB 相机"}


class DisplayError(Exception):
    """允许直接给操作人员显示的错误，不包含源文件路径、进程信息和内部令牌。"""


def public_file(root, video=False):
    """只有两份公开数据可从板端文件系统读入，且须与生成时的大小范围和哈希一致。"""
    base = Path(root) / "04_Datasets/public"
    path = base / ("demo.avi" if video else "demo.jpg")
    limit = 32 * 1024 * 1024 if video else MAX_BLOB
    try:
        if (path.is_symlink() or not path.is_file() or path.stat().st_size > limit
                or path.resolve().parent != base.resolve() or Path(root).resolve() not in path.resolve().parents):
            raise DisplayError("缺少公开演示文件，请检查素材部署。")
        blob = path.read_bytes()
    except OSError as exc:
        raise DisplayError("无法读取公开演示文件。") from exc
    if hashlib.sha256(blob).hexdigest() != (VIDEO_SHA if video else PHOTO_SHA):
        raise DisplayError("演示文件校验失败，请恢复已审核的版本。")
    return blob


def picture(blob, preview=True):
    """保留输入的原始编码，另制缩略图供前端。模型永远不使用预览 JPEG。"""
    if not (0 < len(blob) <= MAX_BLOB):
        raise DisplayError("图片为空或超过 8 MiB。")
    try:
        # 只解码三种预期格式，避免自动进入无关格式的外部解码器。
        with Image.open(io.BytesIO(blob), formats=["JPEG", "PNG", "BMP"]) as im:
            w, h = im.size
            if min(w, h) <= 0 or w * h > MAX_PIXELS or max(w, h) > 8192:
                raise DisplayError("图片上限为 1250 万像素，单边最长 8192 像素。")
            if getattr(im, "n_frames", 1) != 1:
                raise DisplayError("请上传单张静态图像。")
            ext = {"JPEG": "jpg", "BMP": "bmp", "PNG": "png"}[im.format]
            im.load()
            if not preview:
                return w, h, ext, b""
            # 预览按相同像素坐标生成，不依赖 EXIF 自动旋转，便于检测框精确恢复。
            im.thumbnail((960, 720), BILINEAR)
            with io.BytesIO() as stream:
                im.convert("RGB").save(stream, format="JPEG", quality=84, optimize=False)
                return w, h, ext, stream.getvalue()
    except DisplayError:
        raise
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError, KeyError, TypeError, EOFError) as exc:
        raise DisplayError("无法读取图片，请选择未损坏的 JPG、PNG 或 BMP。") from exc


def demo_frames(root):
    """专用于已核验的 120 帧 MJPEG 示例。读取 00dc / 00db 块，不触发任意 URL 或外部解码。

    有些精简的板载 OpenCV 缺少 AVI 解复用器。MJPEG 各帧本身是 JPEG，直接提取即可
    使用原编码做推理。这里有意不提供面向任意上传文件的 AVI 解析器。
    """
    data = public_file(root, video=True)
    if data[:4] != b"RIFF" or data[8:12] != b"AVI ":
        raise DisplayError("演示视频格式不匹配。")
    pos = data.index(b"movi") + 4
    frames = 0
    while pos + 8 <= len(data) and frames < 120:
        kind = data[pos:pos+4]
        size = int.from_bytes(data[pos+4:pos+8], "little")
        start = pos + 8
        pos = start + size + (size & 1)
        if kind not in (b"00dc", b"00db"):
            continue
        frame = data[start:start+size]
        if not frame.startswith(b"\xff\xd8") or len(frame) > MAX_BLOB:
            raise DisplayError("演示视频缺少合法的 MJPEG 帧。")
        yield frame, frames / 10.0
        frames += 1
    if frames != 120:
        raise DisplayError("演示视频帧数校验失败。")


def devices():
    """只列可信 sysfs 报告的 USB UVC 主节点。枚举不打开摄像头，不碰 ISP 或编解码器节点。"""
    result = []
    for node in sorted(Path("/sys/class/video4linux").glob("video*")):
        if not re.fullmatch(r"video[0-9]{1,3}", node.name):
            continue
        dev = Path("/dev") / node.name
        try:
            if (not stat.S_ISCHR(dev.stat().st_mode) or dev.is_symlink()
                    or not os.access(dev, os.R_OK | os.W_OK)
                    or (node / "device/driver").resolve().name != "uvcvideo"):
                continue
            if (node / "index").is_file() and (node / "index").read_text().strip() != "0":
                continue
            label = (node / "name").read_text(encoding="utf-8", errors="replace").strip()[:56]
            result.append({"id": node.name, "name": (label or "USB UVC") + " · " + node.name})
        except OSError:
            continue
    return result


def camera_frames(device, stop):
    """相机由工作线程独占，退出时统一释放。仅打开用户明确选择且存在的 UVC 字符设备。"""
    import cv2
    if device not in {item["id"] for item in devices()}:
        raise DisplayError("未检测到可用 USB UVC 相机。请检查设备、权限，或选择视频文件。")
    dev = "/dev/" + device
    cap = None
    try:
        cap = cv2.VideoCapture(dev, cv2.CAP_V4L2)
        if not cap.isOpened() and hasattr(cv2, "CAP_GSTREAMER"):
            cap.release()
            # 固定管线，全程没有用户提供的管线片段或任意地址。
            pipeline = ("v4l2src device=" + dev + " ! videoconvert ! video/x-raw,format=BGR "
                        "! appsink max-buffers=1 drop=true sync=false")
            cap = cv2.VideoCapture(pipeline, cv2.CAP_GSTREAMER)
        if not cap.isOpened():
            raise DisplayError("无法打开 USB 相机。请确认设备空闲且支持 V4L2。")
        t0 = perf_counter()
        while not stop.is_set():
            ok, bgr = cap.read()
            if not ok or bgr is None:
                raise DisplayError("未读到 USB 相机帧，已结束本次采集。")
            if bgr.shape[0] * bgr.shape[1] > MAX_PIXELS:
                raise DisplayError("相机分辨率过高，请先在驱动层降低分辨率。")
            ok, encoded = cv2.imencode(".jpg", bgr, [cv2.IMWRITE_JPEG_QUALITY, 96])
            if not ok:
                raise DisplayError("相机帧编码失败。")
            yield encoded.tobytes(), perf_counter()-t0
    finally:
        if cap is not None:
            cap.release()
