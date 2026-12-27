"""ARM 与 RTX 共用的样本、计时口径和指标，兼容 NumPy 1.21 / Python 3.9。"""
import csv
import io
import json
import os
import platform
import random
import sys
import time
import zipfile
from pathlib import Path
from time import perf_counter_ns

import numpy as np
from roll19 import sha256

ZIP_SHA = "c78d88470caee610f0dc3d225b2bce57eb5ccd86a212927a3ad7e61a883596f4"


def read_csv(path):
    with Path(path).open(encoding="utf-8-sig", newline="") as src:
        return list(csv.DictReader(src))


def csv_out(path, rows):
    if not rows:
        raise ValueError("不能保存空结果")
    with Path(path).open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)


def json_out(path, data):
    Path(path).write_text(json.dumps(data, indent=2, ensure_ascii=False, allow_nan=False), encoding="utf-8")


def test_samples(z, names, count=0, seed=26021):
    """用原始索引，避免中文路径字典序造成 '10' 排在 '2' 之前。"""
    raw = z.read("test.csv").decode("utf-8-sig")
    rows = list(csv.DictReader(io.StringIO(raw)))
    if len(rows) != 1760 or len(set(r["path"] for r in rows)) != len(rows):
        raise ValueError("测试集不是冻结的 1760 张清单")
    for row in rows:
        if not row["path"].startswith("test/") or names[int(row["label"])] != row["class_name"]:
            raise ValueError("测试路径或类别语义不匹配")
    if count < 0 or count > len(rows):
        raise ValueError("抽样数量须为 0 至 1760")
    if count and count < len(rows):
        return random.Random(seed).sample(rows, count)
    return rows


def metrics(truth, pred, names):
    """混淆矩阵行是真值、列是预测。宏平均固定按 19 类计，零分母按零分。

    单类别 accuracy 使用该类正确数 / 该类真值数，因此等于该类 recall。
    """
    y, p = (np.asarray(v, dtype=np.int64) for v in (truth, pred))
    n = len(names)
    if y.ndim != 1 or y.shape != p.shape or not y.size or y.min() < 0 or p.min() < 0 or max(y.max(), p.max()) >= n:
        raise ValueError("标签或预测超界")
    matrix = np.bincount(n*y + p, minlength=n*n).reshape(n, n)
    support = matrix.sum(1)
    estimated = matrix.sum(0)
    tp = np.diagonal(matrix)
    precision = tp / np.maximum(1, estimated)
    recall = tp / np.maximum(1, support)
    f1 = 2 * tp / np.maximum(1, support + estimated)
    summary = dict(images=int(y.size), correct=int(tp.sum()), accuracy=float(tp.sum()/y.size),
                   precision_macro=float(precision.mean()), recall_macro=float(recall.mean()),
                   macro_f1=float(f1.mean()), weighted_f1=float(np.average(f1, weights=support)),
                   class_coverage=int((support > 0).sum()))
    per_class = [dict(label=i, class_name=names[i], support=int(support[i]), predicted=int(estimated[i]),
                      correct=int(tp[i]), precision=float(precision[i]), recall=float(recall[i]),
                      class_accuracy=float(recall[i]), f1=float(f1[i])) for i in range(n)]
    return summary, per_class, matrix


def save_accuracy(out, truth, pred, names, prefix=""):
    out = Path(out)
    summary, by_class, matrix = metrics(truth, pred, names)
    csv_out(out / (prefix + "per_class.csv"), by_class)
    with (out / (prefix + "confusion.csv")).open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(["真值（行）/预测（列）", *names])
        for name, numbers in zip(names, matrix):
            w.writerow([name, *numbers.tolist()])
    return summary


def stats(values):
    a = np.asarray(values, dtype=np.float64)
    if not np.isfinite(a).all() or np.any(a < 0):
        raise ValueError("出现非法耗时")
    return dict(mean=float(a.mean()), median=float(np.median(a)), p95=float(np.percentile(a, 95)),
                minimum=float(a.min()), maximum=float(a.max()))


def peak_rss():
    try:
        if sys.platform.startswith("linux"):
            import resource
            return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024.0
        import psutil
        return psutil.Process().memory_info().peak_wset / (1 << 20)
    except (ImportError, OSError, AttributeError):
        return None


def benchmark(net, archive, out, count=0, seed=26021, repeat=1, warmup=5, metadata=None):
    """单请求顺序测试，记录两条时间线。

    1. e2e_ms 从压缩图字节就绪到输出类别，与 V20 计时边界尽量接近。
    2. total_ms 再计入 ZIP 读取与解压，wall_fps 还计入当前循环及日志管理。
    两者都排除初始化、整包校验、预热、冷启动和渲染。不把吞吐倒数当作并发响应。
    """
    out = Path(out)
    if min(repeat, warmup) < 1:
        raise ValueError("至少需一次预热和一次正式测试")
    if (out / "results.csv").exists() or (out / "summary.json").exists():
        raise FileExistsError("该输出目录已有实测记录，请另选新目录")
    out.mkdir(parents=True, exist_ok=True)
    t0 = perf_counter_ns()
    if sha256(archive) != ZIP_SHA:
        raise ValueError("测试 ZIP 哈希与冻结档案不一致")
    hash_seconds = (perf_counter_ns() - t0)*1e-9
    passes = []
    data = []
    logits = []
    with zipfile.ZipFile(archive) as z:
        selected = test_samples(z, net.names, count, seed)
        t1 = perf_counter_ns()
        for i in range(warmup):
            net.predict(z.read(selected[i % len(selected)]["path"]))
        warmup_ms = (perf_counter_ns()-t1)*1e-6
        start = perf_counter_ns()
        start_cpu = time.process_time()
        for trial in range(repeat):
            a = perf_counter_ns()
            trial_data = []
            for i, row in enumerate(selected):
                x = perf_counter_ns()
                blob = z.read(row["path"])
                y = perf_counter_ns()
                out_dict = net.predict(blob)
                zz = perf_counter_ns()
                p = int(out_dict["prediction"])
                rec = dict(trial=trial+1, index=i, path=row["path"], label=int(row["label"]),
                           prediction=p, confidence=out_dict["confidence"], correct=int(p == int(row["label"])),
                           read_ms=(y-x)*1e-6, total_ms=(zz-x)*1e-6)
                rec.update({k: v for k, v in out_dict.items() if k.endswith("_ms")})
                logits.append(out_dict["logits"])
                trial_data.append(rec)
                if (i+1) % 250 == 0:
                    print("完成", trial+1, i+1, "/", len(selected), flush=True)
            seconds = (perf_counter_ns() - a)*1e-9
            data.extend(trial_data)
            passes.append(dict(trial=trial+1, wall_s=seconds, wall_fps=len(selected)/seconds,
                               e2e_ms=stats([v["e2e_ms"] for v in trial_data])))
        cpu_s = time.process_time() - start_cpu
        wall_s = (perf_counter_ns()-start)*1e-9
    csv_out(out / "results.csv", data)
    full = np.asarray(logits, dtype=np.float32).reshape(repeat, len(selected), len(net.names))
    np.save(out / "logits.npy", full, allow_pickle=False)
    if not np.isfinite(full).all():
        raise ValueError("出现非有限输出")
    preds = np.asarray([r["prediction"] for r in data]).reshape(repeat, -1)
    if not np.array_equal(preds, full.argmax(axis=2)):
        raise ValueError("分类编号与原始输出不一致")
    truth = [int(r["label"]) for r in selected]
    acc = save_accuracy(out, truth, preds[0], net.names)
    drift = dict(changed_top1=int((preds[1:] != preds[0]).sum()),
                 max_abs_delta=float(np.max(np.abs(full - full[:1]))))
    metrics_ms = {k: stats([r[k] for r in data]) for k in data[0] if k.endswith("_ms")}
    summary = dict(**acc, machine=platform.machine(), os=platform.system(), python=platform.python_version(),
                   model_backend=net.backend, backend_version=net.version, threads=net.threads,
                   init_ms=net.init_ms, test_zip_sha256=ZIP_SHA, hash_s=hash_seconds,
                   warmup=warmup, warmup_ms=warmup_ms, measured_frames=len(data), batch_size=1,
                   repeat=repeat, sample_seed=seed if len(selected)<1760 else None,
                   timings_ms=metrics_ms, e2e_fps=1000/metrics_ms["e2e_ms"]["mean"],
                   wall_fps=len(data)/wall_s, wall_s=wall_s, passes=passes, repeat_consistency=drift,
                   cpu_process_seconds=cpu_s, cpu_process_percent_one_core=100.0*cpu_s/wall_s,
                   cpu_logical=os.cpu_count(), process_peak_rss_mib=peak_rss(), details=metadata or {})
    json_out(out / "summary.json", summary)
    return summary

