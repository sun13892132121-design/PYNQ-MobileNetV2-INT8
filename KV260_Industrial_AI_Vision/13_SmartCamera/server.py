"""KV260 本机智能相机服务器。只接受 SSH 转发到回环端口 18889 的已认证请求。"""
import hmac
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import signal
import sys
from threading import BoundedSemaphore, Event

from capture import DisplayError, MAX_BLOB, demo_frames, public_file
from camera_runtime import Busy, Runtime

HOST = "127.0.0.1"
PORT = 18889
AUTHORITY = f"{HOST}:{PORT}"
ORIGIN = "http://" + AUTHORITY
HERE = Path(__file__).resolve().parent
STATIC = {"/": ("index.html", "text/html; charset=utf-8"),
          "/app.js": ("app.js", "text/javascript; charset=utf-8"),
          "/app.css": ("app.css", "text/css; charset=utf-8"),
          "/mark.svg": ("mark.svg", "image/svg+xml")}
MIMES = {"jpg": "image/jpeg", "png": "image/png", "bmp": "image/bmp"}
JSON = "application/json; charset=utf-8"


class Failure(Exception):
    def __init__(self, code, message):
        self.code, self.message = code, message


def strict_object(pairs):
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise ValueError("duplicate field")
        obj[key] = value
    return obj


def no_nan(text):
    raise ValueError("non-finite JSON")


class Web(ThreadingHTTPServer):
    """外部可见地址是固定常量，禁止从配置、请求或命令行改为全网监听。"""
    daemon_threads = False
    allow_reuse_address = os.name != "nt"
    request_queue_size = 10

    def __init__(self, runtime, boot_key):
        if not re.fullmatch(r"[a-f0-9]{64}", boot_key):
            raise ValueError("KVI_BOOT_KEY 格式无效")
        self.runtime = runtime
        self.auth = ("token " + boot_key).encode("ascii")
        self.preview = public_file(runtime.root)
        self.video_preview = next(demo_frames(runtime.root))[0]
        self.upload = BoundedSemaphore(2)
        self.export = BoundedSemaphore(1)
        self.slots = BoundedSemaphore(12)
        super().__init__((HOST, PORT), Handler)
        self.timeout = .5

    def process_request(self, request, client_address):
        # 限制并发线程数，防止预览和慢客户端挤占板端内存。
        if not self.slots.acquire(blocking=False):
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except BaseException:
            self.slots.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.slots.release()

    def handle_error(self, request, client_address):
        # 不把请求原文、HTTP 头和认证内容发到日志中。
        print("SmartCamera transport error", flush=True)


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.0"
    server_version = "KVI"
    sys_version = ""

    def setup(self):
        super().setup()
        self.connection.settimeout(15)
        self.started = False

    def log_message(self, *unused):
        pass

    def send_error(self, code, message=None, explain=None):
        if not self.started:
            self.json_reply({"error": "请求无效。"}, code)

    def headers_for(self, code, mime, size=None, filename=None):
        self.started = True
        self.send_response(code)
        self.send_header("Content-Type", mime)
        if size is not None:
            self.send_header("Content-Length", str(size))
        if filename is not None:
            self.send_header("Content-Disposition", 'attachment; filename="' + filename + '"')
        self.send_header("Content-Security-Policy", "default-src 'none'; script-src 'self'; style-src 'self'; "
                         "img-src 'self' blob: data:; media-src blob:; connect-src 'self'; object-src 'none'; "
                         "base-uri 'none'; form-action 'none'; frame-ancestors 'none'")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        self.send_header("Cross-Origin-Opener-Policy", "same-origin")
        self.send_header("Cache-Control", "private, no-store")
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True

    def body(self, data, mime, code=200, filename=None):
        self.headers_for(code, mime, len(data), filename)
        if self.command != "HEAD":
            self.wfile.write(data)

    def json_reply(self, data, code=200):
        self.body(json.dumps(data, ensure_ascii=False, allow_nan=False,
                             separators=(",", ":")).encode("utf-8"), JSON, code)

    def one(self, header):
        values = self.headers.get_all(header, [])
        if len(values) > 1:
            raise Failure(400, "重复的请求字段。")
        return values[0] if values else None

    def gate(self):
        if self.client_address[0] != HOST or self.one("Host") != AUTHORITY:
            raise Failure(403, "请从本机专用入口访问。")
        if self.one("Origin") not in (None, ORIGIN) or self.one("Sec-Fetch-Site") not in (None, "same-origin", "none"):
            raise Failure(403, "不接受跨站请求。")
        if self.one("Transfer-Encoding") is not None or self.one("Content-Encoding") is not None:
            raise Failure(400, "不支持该请求编码。")
        if self.command == "GET" and self.path in STATIC:
            return
        # 令牌只读 Authorization 头，禁止查询参数、cookie 或静态资源目录替代认证。
        supplied = self.one("Authorization") or ""
        if not hmac.compare_digest(supplied.encode("latin-1"), self.server.auth):
            raise Failure(401, "会话已失效，请重新从本机启动入口打开。")
        if (not self.path.startswith("/api/") or len(self.path) > 128
                or not re.fullmatch(r"/api/[A-Za-z0-9_./-]+", self.path)
                or ".." in self.path or "//" in self.path):
            raise Failure(404, "未找到该接口。")

    def receive(self, limit, accepted):
        value = self.one("Content-Length")
        if not value or not re.fullmatch(r"\d{1,10}", value):
            raise Failure(411, "请提供明确的请求长度。")
        length = int(value)
        if length > limit:
            raise Failure(413, "请求内容超过大小上限。")
        mime = (self.one("Content-Type") or "").split(";", 1)[0].strip().lower()
        if mime not in accepted:
            raise Failure(415, "不支持的上传类型。")
        payload = self.rfile.read(length)
        if len(payload) != length:
            raise Failure(400, "上传中断。")
        return payload

    def request_object(self):
        payload = self.receive(4096, {"application/json"})
        try:
            obj = json.loads(payload.decode("utf-8"), object_pairs_hook=strict_object, parse_constant=no_nan)
            if not isinstance(obj, dict):
                raise ValueError("object expected")
            return obj
        except (ValueError, UnicodeError, RecursionError) as exc:
            raise Failure(400, "请求数据格式不正确。") from exc

    def read_api(self):
        path = self.path
        app = self.server.runtime
        if path in STATIC:
            name, mime = STATIC[path]
            return self.body((HERE / "web" / name).read_bytes(), mime)
        if path == "/api/health":
            return self.json_reply({"ok": True, "service": "KVI-SmartCamera", "models": app.models,
                                    "state": app.status, "locked": app.broken})
        if path in ("/api/state", "/api/latest"):
            view = app.status_view(preview=path == "/api/latest")
            # 当画面无变化时，不在 SSH 中重复搬运相同的原图预览。
            if view["last"] and self.one("X-Frame-Id") == view["last"]["id"]:
                view["preview"] = None
            return self.json_reply(view)
        if path == "/api/demo.jpg":
            return self.body(self.server.preview, "image/jpeg")
        if path == "/api/video.jpg":
            return self.body(self.server.video_preview, "image/jpeg")
        if path.startswith("/api/evidence/"):
            name = path[len("/api/evidence/"):]
            try:
                blob = app.history.image(name)
            except (ValueError, OSError) as exc:
                raise Failure(404, "本条原图未留样或已归档。") from exc
            return self.body(blob, MIMES[name.split(".")[-1]], filename=name)
        if path == "/api/batch":
            # 地址中不放任务号或原图名称，仍走统一的来源与会话认证。
            # 新任务已经开始或页面有旧状态时，禁止将旧文件名与另一批输出拼到一起。
            view = app.status_view(touch=False)
            current = self.one("X-Run-Id")
            if (not current or current != view["run_id"] or view["status"] != "done" or
                    view["settings"].get("source") != "image_batch" or
                    view["processed"] != view["settings"].get("max_frames")):
                raise Failure(409, "只能在本批全部完成后、切换任务前导出。")
            if not self.server.export.acquire(blocking=False):
                raise Failure(409, "正在导出，请稍后重试。")
            try:
                try:
                    report = app.history.image_batch(current, view["processed"])
                except (KeyError, ValueError, OSError) as exc:
                    raise Failure(409, "记录不完整，请检查全部历史。") from exc
                return self.json_reply(report)
            finally:
                self.server.export.release()
        if path in ("/api/export.csv", "/api/evidence.zip"):
            if not self.server.export.acquire(blocking=False):
                raise Failure(409, "正在导出，请稍后重试。")
            try:
                if path.endswith(".csv"):
                    data, _ = app.history.export_csv()
                    return self.body(data, "text/csv; charset=utf-8", filename="KVI-events.csv")
                # 输出 ZIP 直写本机回环连接，避免将全部留样读入内存。
                self.headers_for(200, "application/zip", filename="KVI-evidence.zip")
                return app.history.export_zip(self.wfile)
            finally:
                self.server.export.release()
        raise Failure(404, "未知读取接口。")

    def write_api(self):
        app = self.server.runtime
        if self.path in ("/api/image", "/api/frame", "/api/images"):
            if not self.server.upload.acquire(blocking=False):
                raise Failure(429, "传输繁忙，请稍后重试。")
            try:
                blob = self.receive(MAX_BLOB, {"image/jpeg", "image/png", "image/bmp", "application/octet-stream"})
                if self.path == "/api/image":
                    return self.json_reply(app.set_image(blob))
                if self.path == "/api/images":
                    # 只有条数、长度、任务编号和图片内容。请求体沿用 8 MiB 上限。
                    start = self.one("X-Batch-Position") or ""
                    sizes = self.one("X-Image-Bytes") or ""
                    if not (re.fullmatch("[1-9][0-9]{0,2}", start) and len(sizes) <= 255 and
                            re.fullmatch("[1-9][0-9]{0,6}(?:,[1-9][0-9]{0,6}){0,31}", sizes)):
                        raise Failure(400, "图片包头部无效。")
                    return self.json_reply(app.push_batch(self.one("X-Run-Id"), int(start),
                                                         tuple(map(int,sizes.split(","))), blob))
                try:
                    media_s = float(self.one("X-Media-Time") or "0")
                except ValueError as exc:
                    raise Failure(400, "无效帧时间。") from exc
                seq = self.one("X-Batch-Position")
                if seq is not None and not (seq.isascii() and seq.isdecimal() and 1 <= len(seq) <= 3):
                    raise Failure(400, "图片序号无效。")
                return self.json_reply(app.push(self.one("X-Run-Id"), blob, media_s,
                                                int(seq) if seq is not None else None))
            finally:
                self.server.upload.release()
        if self.path not in ("/api/start", "/api/stop", "/api/finish", "/api/rescan"):
            raise Failure(404, "未知控制接口。")
        opts = self.request_object()
        if self.path == "/api/start":
            return self.json_reply(app.start(opts))
        if set(opts) - {"run_id"}:
            raise Failure(400, "无效任务参数。")
        if self.path == "/api/stop":
            return self.json_reply(app.stop(opts.get("run_id")))
        if self.path == "/api/finish":
            return self.json_reply(app.push(opts.get("run_id"), None, None))
        return self.json_reply(app.rescan())

    def route(self):
        try:
            self.gate()
            if self.command == "GET":
                self.read_api()
            elif self.command == "POST":
                self.write_api()
            else:
                raise Failure(405, "不支持的请求方法。")
        except (BrokenPipeError, ConnectionResetError, TimeoutError):
            return
        except Failure as exc:
            if not self.started:
                self.json_reply({"error": exc.message}, exc.code)
        except DisplayError as exc:
            if not self.started:
                self.json_reply({"error": str(exc)}, 409 if isinstance(exc, Busy) else 400)
        except Exception as exc:
            print("SmartCamera request", type(exc).__name__, flush=True)
            if not self.started:
                self.json_reply({"error": "服务暂时不可用，请检查设备和记录目录。"}, 500)

    do_GET = do_POST = do_HEAD = do_OPTIONS = do_DELETE = do_PUT = do_PATCH = route


def serve(root, backend, key, history_root=HERE):
    app = Runtime(root, backend, history_root)
    web = Web(app, key)
    quit_event = Event()

    def request_quit(*args):
        quit_event.set()

    signal.signal(signal.SIGTERM, request_quit)
    signal.signal(signal.SIGINT, request_quit)
    try:
        print("KVI SmartCamera ready at loopback port 18889", flush=True)
        while not quit_event.is_set():
            web.handle_request()
    finally:
        app.stop(close=True)
        web.server_close()
        app.close()


def main():
    # 先清除启动密钥环境变量，后续子模块和子进程不应继承。决不输出密钥或完整 URL。
    key = os.environ.pop("KVI_BOOT_KEY", "")
    if not re.fullmatch(r"[a-f0-9]{64}", key):
        raise SystemExit("启动入口未提供有效授权。")
    root = Path(os.environ["KVI_ROOT"]).resolve()
    if root != HERE.parent:
        raise SystemExit("KVI_ROOT 与实际项目目录不一致。")
    os.umask(0o077)
    sys.dont_write_bytecode = True
    sys.path.insert(0, str(root / "07_DPU_Deploy"))
    import vision_backend
    if Path(vision_backend.__file__).resolve() != root / "07_DPU_Deploy/vision_backend.py":
        raise SystemExit("后端来源异常。")
    # 公开版直接使用部署方提供的推理后端。
    serve(root, vision_backend, key)


if __name__ == "__main__":
    main()
