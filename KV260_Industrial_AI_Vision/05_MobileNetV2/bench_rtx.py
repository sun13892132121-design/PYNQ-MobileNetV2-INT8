"""公司 19 类 MobileNetV2 在 RTX 上的可复现浮点基准。

用 CUDA 同步隔开 CPU 预处理、主机到显存、网络计算和读回，记录每一段真实墙钟时间。
这里不使用 TensorRT、AMP 或 TF32；测量对象是 batch=1、串行 PyTorch eager。
"""
import argparse
from pathlib import Path
from time import perf_counter_ns

import numpy as np
import torch
import torchvision
from PIL import __version__ as pillow_version
from recover_model import BASE, ROOT, FP_HASH, recover
from roll19 import LUT, decode, preprocess
from roll_metrics import benchmark


class CudaClassifier:
    def __init__(self, base=BASE, threads=2):
        t0 = perf_counter_ns()
        if not torch.cuda.is_available():
            raise RuntimeError("CUDA 不可用，不能将 CPU 结果标成 RTX")
        torch.set_num_threads(threads)
        torch.manual_seed(42)
        torch.cuda.manual_seed_all(42)
        torch.backends.cudnn.benchmark = False
        torch.backends.cudnn.deterministic = True
        # 关闭 RTX Ampere 上的默认低尾数快速路径。量化前参考保持完整 FP32。
        torch.backends.cuda.matmul.allow_tf32 = False
        torch.backends.cudnn.allow_tf32 = False
        self.threads = torch.get_num_threads()
        self.backend = "PyTorch eager FP32 CUDA"
        self.version = str(torch.__version__)
        model, self.names, self.epoch = recover(base)
        self.model = model.cuda()
        torch.cuda.synchronize()
        self.init_ms = (perf_counter_ns() - t0)*1e-6
        self.validate_lut()

    def validate_lut(self):
        # 原始 software/common.py 的 prepare 对 256 个灰度值逐项求出参考结果。
        x = torch.arange(256, dtype=torch.uint8).reshape(1, 1, 1, -1)
        y = x.float().div_(255.).repeat(1, 3, 1, 1)
        mean = x.new_tensor([.485, .456, .406], dtype=torch.float32)[None, :, None, None]
        std = x.new_tensor([.229, .224, .225], dtype=torch.float32)[None, :, None, None]
        expected = ((y-mean)/std).numpy().reshape(3, 256)
        if not np.array_equal(expected, LUT):
            raise RuntimeError("归一化表与原始 FP32 流程不一致")

    @torch.inference_mode()
    def predict(self, blob):
        a = perf_counter_ns()
        x = torch.from_numpy(preprocess(blob))
        b = perf_counter_ns()
        g = x.to(device="cuda", dtype=torch.float32, non_blocking=False)
        torch.cuda.synchronize()
        c = perf_counter_ns()
        logits = self.model(g)
        torch.cuda.synchronize()
        d = perf_counter_ns()
        host = logits.cpu().numpy()
        e = perf_counter_ns()
        result = decode(host, self.names)
        f = perf_counter_ns()
        result.update(preprocess_ms=(b-a)*1e-6, h2d_ms=(c-b)*1e-6, model_ms=(d-c)*1e-6,
                      d2h_ms=(e-d)*1e-6, postprocess_ms=(f-e)*1e-6, e2e_ms=(f-a)*1e-6,
                      logits=host.reshape(-1).tolist())
        return result

    def metadata(self):
        return dict(device=torch.cuda.get_device_name(), cuda=torch.version.cuda,
                    cudnn=torch.backends.cudnn.version(), precision="FP32", epoch=self.epoch,
                    checkpoint_sha256=FP_HASH, matmul_allow_tf32=torch.backends.cuda.matmul.allow_tf32,
                    cudnn_allow_tf32=torch.backends.cudnn.allow_tf32, numpy=str(np.__version__),
                    torchvision=str(torchvision.__version__), pillow=str(pillow_version),
                    lut_matches_256_codes=True, model_time="serialized CUDA synchronized wall time")


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--base", type=Path, default=BASE)
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--threads", type=int, default=2)
    p.add_argument("--count", type=int, default=0)
    p.add_argument("--seed", type=int, default=26021)
    p.add_argument("--repeat", type=int, default=1)
    p.add_argument("--warmup", type=int, default=10)
    a = p.parse_args()
    if a.out.resolve().is_relative_to(a.base.resolve()) and not a.out.resolve().is_relative_to(ROOT):
        raise ValueError("不得写入历史公司工程目录")
    net = CudaClassifier(a.base, a.threads)
    print("CUDA 设备", net.metadata(), flush=True)
    archive = a.base / "quantization/mobilenet_v2/random_test.zip"
    s = benchmark(net, archive, a.out, count=a.count, seed=a.seed, repeat=a.repeat, warmup=a.warmup,
                  metadata=net.metadata())
    print("正确", s["correct"], "/", s["images"], "批次", s["batch_size"], "重复", s["repeat"],
          "平均", s["timings_ms"]["e2e_ms"]["mean"], "ms, 串行", s["e2e_fps"], "FPS")
    print("复测差异", s["repeat_consistency"])


if __name__ == "__main__":
    main()

