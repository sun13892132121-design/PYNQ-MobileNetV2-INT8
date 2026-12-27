"""在 KV260 的 ARM 上使用公司浮点 ONNX 模型。不会接触 FPGA 寄存器。"""
import argparse
from pathlib import Path
from roll19 import ArmClassifier, CLASS_FILE, MODEL_FILE
from roll_metrics import benchmark


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--zip", type=Path, required=True, help="历史 random_test.zip")
    p.add_argument("--out", type=Path, required=True, help="新的结果目录，已有报告不会覆盖")
    p.add_argument("--model", type=Path, default=MODEL_FILE)
    p.add_argument("--classes", type=Path, default=CLASS_FILE)
    p.add_argument("--backend", choices=("opencv", "ort"), default="opencv")
    p.add_argument("--threads", type=int, default=2)
    p.add_argument("--count", type=int, default=0, help="0 为 1760 张，正数按固定种子无放回抽取")
    p.add_argument("--seed", type=int, default=26021)
    p.add_argument("--repeat", type=int, default=1)
    p.add_argument("--warmup", type=int, default=5)
    a = p.parse_args()
    net = ArmClassifier(model=a.model, names=a.classes, backend=a.backend, threads=a.threads)
    s = benchmark(net, a.zip, a.out, count=a.count, seed=a.seed, repeat=a.repeat, warmup=a.warmup,
                  metadata={"precision":"FP32", "target":"CPU", "dma":None, "graph":"ONNX opset10"})
    print("运行平台", s["machine"], s["model_backend"], "正确", s["correct"], "/", s["images"],
          "平均", round(s["timings_ms"]["e2e_ms"]["mean"], 3), "ms，串行", round(s["e2e_fps"], 3), "FPS")
    print("记录", a.out)


if __name__ == "__main__":
    main()

