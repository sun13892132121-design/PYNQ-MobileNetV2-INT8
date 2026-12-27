"""像素级独立审计。识别伪扩展名、跨集合重复并核对 LUT 校准输入。

全程按既有清单读取，任何发现只报告，不改变原始划分或样本文件。
"""
import argparse
from collections import Counter
import hashlib
import io
import json
from pathlib import Path
import sys

import numpy as np
from PIL import Image

from audit_dataset import DEFAULT_BASE, DEFAULT_OUT, check, load, sha
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "05_MobileNetV2"))
from roll19 import normalize, pixels


def audit(base, out):
    data = base / "data/current_19class_v2"
    report = {"splits": {}, "duplicates": {}, "calibration": {}}
    original, resized = {}, {}
    for split in ("train", "val", "test"):
        formats, modes, ext, sizes = (Counter() for _ in range(4))
        current = load(data / (split + ".csv"))
        for i, row in enumerate(current):
            blob = (data / row["path"]).read_bytes()
            check(sha(blob) == row["sha256"], "字节变更")
            with Image.open(io.BytesIO(blob)) as im:
                formats[im.format] += 1
                modes[im.mode] += 1
                ext[Path(row["path"]).suffix.lower()] += 1
                sizes[f"{im.width}x{im.height}"] += 1
                if im.mode == "RGBA":
                    rgba = np.asarray(im)
                    check(np.all(rgba[..., :3] == rgba[..., :1]) and np.all(rgba[..., 3] == 255),
                          "RGBA 存在颜色或非实心透明度，不符合原灰度假设")
                # 以全图尺寸及原始灰度像素独立判重，不依赖原项目的像素哈希实现。
                image = im.getchannel("R") if im.mode == "RGBA" else im
                raw_id = sha(f"{im.width}x{im.height}\n".encode() + image.tobytes())
                p = pixels(im)
                resized_id = sha(p.tobytes())
            for cache, key, text in ((original, raw_id, "gray_original"), (resized, resized_id, "gray_256")):
                if key in cache:
                    report["duplicates"].setdefault(text, []).append([cache[key], [split, i]])
                else:
                    cache[key] = [split, i]
        report["splits"][split] = {"count": len(current), "formats": formats, "modes": modes,
                                  "extensions": ext, "shape_counts": sizes}
    report.update(unique_gray_original=len(original), unique_gray_256=len(resized))
    for n in (128, 256):
        rows = load(out / f"calibration_train_{n}.csv")
        check(len(rows) == n, "校准数量异常")
        h, u = hashlib.sha256(), hashlib.sha256()
        for row in rows:
            check(row["path"].startswith("train/"), "校准包含非训练样本")
            with Image.open(data / row["path"]) as im:
                g = pixels(im)
            u.update(g.tobytes())
            h.update(normalize(g).astype("<f4", copy=False).tobytes(order="C"))
        report["calibration"][n] = {"uint8_hw": u.hexdigest(), "float32_nchw_le": h.hexdigest()}
    (out / "pixel_audit.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print("灰度原始独立图", len(original), "灰度缩放后独立图", len(resized))
    print("重复检查", {k: len(v) for k, v in report["duplicates"].items()})
    for split, m in report["splits"].items():
        print(split, m["modes"], m["formats"], m["extensions"], len(m["shape_counts"]))
    print("校准输入", report["calibration"])
    check(not report["duplicates"], "发现完全重复，请检查 pixel_audit.json")


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--base", default=DEFAULT_BASE, type=Path)
    p.add_argument("--out", default=DEFAULT_OUT, type=Path)
    opts = p.parse_args()
    audit(opts.base, opts.out)
