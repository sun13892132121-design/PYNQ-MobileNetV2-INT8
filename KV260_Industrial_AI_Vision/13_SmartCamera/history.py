"""本机受限证据库。输入来自服务器内部，客户端无权指定任意文件名或目录。"""
from collections import deque
import csv
import io
import json
from pathlib import Path
import re
import shutil
import stat
from threading import RLock
import zipfile


# 为 ARM 留出空间。达到配额就提示归档，保留原始历史，不自动删除证据。
MAX_RECORDS = 12000
MAX_LOG = 16 * 1024 * 1024
MAX_EVIDENCE = 96 * 1024 * 1024
MIN_FREE = 128 * 1024 * 1024
MAX_SNAPSHOT = 8 * 1024 * 1024
NAME = re.compile(r"[a-f0-9]{24}\.(?:jpg|png|bmp)\Z")
COLUMNS = (
    ("id", "记录ID"), ("run", "任务ID"), ("utc", "系统时间UTC"),
    ("source", "来源"), ("frame", "帧序号"), ("media_s", "来源时间秒"),
    ("model", "模型ID"), ("backend", "后端"), ("kind", "输出类型"),
    ("prediction", "类别编号"), ("class_name", "类别或目标"), ("confidence", "分数0到1"),
    ("box_count", "检测框数"), ("preprocess_ms", "预处理ms"), ("model_ms", "模型ms"),
    ("postprocess_ms", "后处理ms"), ("e2e_ms", "模型端到端ms"), ("capture_ms", "获取帧ms"),
    ("review", "复核原因"), ("file", "原图文件名"), ("width", "宽"), ("height", "高"),
    ("boxes", "目标框原图坐标JSON"), ("review_classes", "关注类别JSON"),
    ("min_confidence", "复核阈值"), ("save_mode", "留样规则"),
)


def safe_cell(value):
    """CSV 会被 Excel/WPS 打开。字符串看似公式时保留可见内容，禁止解释为公式。"""
    if value is None:
        return ""
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    if isinstance(value, str) and value.lstrip().startswith(("=", "+", "-", "@")):
        return "'" + value
    return value


def regular(path):
    return not path.is_symlink() and path.is_file() and stat.S_ISREG(path.stat().st_mode)


def private_dir(parent, name):
    path = Path(parent) / name
    if path.is_symlink():
        raise RuntimeError("记录目录不能为符号链接")
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    if not path.is_dir() or path.resolve().parent != Path(parent).resolve():
        raise RuntimeError("记录目录越界")
    return path


class History:
    """用受限 JSONL 保存历史，断电留下的不完整尾行跳过并显式告警。

    不依赖 sqlite3 / pandas。导出基于已记录的固定 ID，绝不拼接用户提交的相对路径。
    """
    def __init__(self, root):
        self.root = private_dir(root, "private")
        self.images = private_dir(self.root, "evidence")
        self.log = self.root / "events.jsonl"
        self.lock = RLock()
        self.warning = ""
        self.recent = deque(maxlen=36)
        self.index = set()
        self.total = 0
        self.log_bytes = 0
        self.image_bytes = sum(p.stat().st_size for p in self.images.iterdir() if regular(p))
        self.recovery_separator = False
        if self.log.is_symlink() or (self.log.exists() and not regular(self.log)):
            raise RuntimeError("记录文件类型无效")
        if self.log.exists():
            self.log_bytes = self.log.stat().st_size
            if self.log_bytes > MAX_LOG:
                raise RuntimeError("历史记录已超限，请先归档")
            with self.log.open("rb") as f:
                for line in f:
                    self.recovery_separator = not line.endswith(b"\n")
                    try:
                        row = json.loads(line)
                        if not isinstance(row, dict) or not all(k in row for k, _ in COLUMNS):
                            raise ValueError("记录字段不全")
                        self._remember(row)
                    except (ValueError, TypeError, UnicodeError, KeyError):
                        self.warning = "历史中有不完整记录，已保留原文件并跳过该行。"
        self._capacity()

    def _capacity(self):
        if self.total >= MAX_RECORDS or self.log_bytes >= MAX_LOG:
            self.warning = "记录达到上限。请导出并由管理员归档后再运行。"
            return False
        if shutil.disk_usage(self.root).free < MIN_FREE:
            self.warning = "剩余空间不足，已暂停写入。请先归档。"
            return False
        if self.image_bytes >= MAX_EVIDENCE:
            self.warning = "留样区已满。继续记录分类结果，暂停保存原图。"
        return True

    def _remember(self, row):
        small = {k: row[k] for k, _ in COLUMNS if k not in ("boxes", "review_classes")}
        if small.get("file"):
            if not NAME.fullmatch(small["file"]):
                raise ValueError("原图 ID 错误")
            self.index.add(small["file"])
        self.total += 1
        self.recent.appendleft(small)

    def append(self, row, blob, ext, save):
        # 先检查日志容量，再保存证据，最后写含图片名的记录。失败时不伪报成功。
        with self.lock:
            if not self._capacity():
                return False
            if ext not in {"jpg", "png", "bmp"} or not re.fullmatch(r"[a-f0-9]{24}", row["id"]):
                raise ValueError("留样类型或 ID 不合法")
            row["file"] = ""
            reserve = len(json.dumps(row, ensure_ascii=False, allow_nan=False).encode("utf-8")) + 48
            if self.log_bytes + reserve > MAX_LOG:
                self.warning = "历史空间不足，已停止写入。请导出并归档。"
                return False
            if save:
                if self.image_bytes + len(blob) > MAX_EVIDENCE or len(blob) > MAX_SNAPSHOT:
                    self.warning = "下一张原图会超出留样上限。继续记录，暂停保存该图。"
                else:
                    name = row["id"] + "." + ext
                    try:
                        with (self.images / name).open("xb") as f:
                            f.write(blob)
                        self.image_bytes += len(blob)
                        row["file"] = name
                    except OSError:
                        self.warning = "留样写入失败。请检查磁盘可用空间和目录权限。"
            data = json.dumps(row, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8") + b"\n"
            if self.recovery_separator:
                data = b"\n" + data
            if self.log.is_symlink() or (self.log.exists() and not regular(self.log)):
                raise RuntimeError("记录文件异常")
            try:
                with self.log.open("ab") as f:
                    f.write(data)
                self.log_bytes += len(data)
                self.recovery_separator = False
            except OSError:
                self.warning = "记录写入失败，已暂停任务。"
                return False
            self._remember(row)
            return True

    def summary(self):
        with self.lock:
            return {"history": list(self.recent), "history_count": self.total, "image_count": len(self.index),
                    "image_bytes": self.image_bytes, "image_limit": MAX_EVIDENCE, "warning": self.warning}

    def image(self, name):
        if not NAME.fullmatch(name):
            raise ValueError("照片编号无效")
        with self.lock:
            if name not in self.index:
                raise ValueError("没有这条留样")
        path = self.images / name
        if not regular(path) or path.stat().st_size > MAX_SNAPSHOT or path.resolve().parent != self.images.resolve():
            raise ValueError("留样已归档或异常")
        return path.read_bytes()

    def image_batch(self, run, count):
        """只向授权的浏览器交付当前批次的数据行。原文件名只在浏览器里拼入 CSV。
        固定导出时的日志末端。发生缺行、重复或乱序时拒绝导出，以免文件错误关联。
        """
        if (not isinstance(run, str) or not re.fullmatch(r"[a-f0-9]{24}", run)
                or type(count) is not int or not 2 <= count <= 128):
            raise ValueError("批次信息无效")
        with self.lock:
            if not regular(self.log):
                raise ValueError("本地历史不可读")
            size = self.log_bytes
        rows = []
        with self.log.open("rb") as f:
            while f.tell() < size:
                line = f.readline(size - f.tell())
                if not line:
                    break
                try:
                    item = json.loads(line)
                except (ValueError, UnicodeError):
                    continue
                if not isinstance(item, dict) or item.get("run") != run:
                    continue
                if (item.get("source") != "image_batch" or type(item.get("frame")) is not int or
                        item["frame"] != len(rows)+1 or len(rows) >= count):
                    raise ValueError("历史中的帧序号不连续")
                rows.append([safe_cell(item[key]) for key, _ in COLUMNS])
        if len(rows) != count:
            raise ValueError("批次未完整写入")
        return {"run_id": run, "header": [label for _, label in COLUMNS], "rows": rows}

    def export_csv(self):
        """导出当前快照，UTF-8 BOM 让 Windows 表格软件正确识别中文。"""
        with self.lock:
            if self.log.is_symlink() or (self.log.exists() and not regular(self.log)):
                raise ValueError("记录文件异常")
            size = self.log_bytes
        fp = io.StringIO(newline="")
        writer = csv.writer(fp)
        writer.writerow([label for _, label in COLUMNS])
        images = []
        if size:
            with self.log.open("rb") as f:
                # 限定为开始导出时已落盘的长度，允许采集线程同时追加完整新行。
                while f.tell() < size:
                    line = f.readline(size - f.tell())
                    if not line:
                        break
                    try:
                        row = json.loads(line)
                        writer.writerow([safe_cell(row[key]) for key, _ in COLUMNS])
                        if row["file"] and NAME.fullmatch(row["file"]):
                            images.append(row["file"])
                    except (ValueError, KeyError, TypeError, UnicodeError):
                        continue
        return fp.getvalue().encode("utf-8-sig"), images

    def export_zip(self, target):
        """接收可写流，避免在 KV260 内存中组装 100 MiB 压缩包。"""
        data, files = self.export_csv()
        with zipfile.ZipFile(target, "w", compression=zipfile.ZIP_STORED) as z:
            z.writestr("events.csv", data)
            for name in files:
                try:
                    raw = self.image(name)
                except (ValueError, OSError):
                    z.writestr("missing/" + name + ".txt", "file archived or unavailable")
                    continue
                z.writestr("evidence/" + name, raw)
