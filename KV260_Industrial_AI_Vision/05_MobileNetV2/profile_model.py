"""记录 19 类 MobileNetV2 的真实前向形状、图连接、参数和乘加次数。

模型先按归档哈希和类别恢复，torch.fx 把残差加、池化和摊平等非子模块操作也纳入表。
本脚本只用一个全零输入确定静态尺寸，不读取训练和测试集做调参。
"""
import argparse
import csv
import json
import math
import operator
from collections import Counter, defaultdict
from pathlib import Path

import torch
from torch import nn
from torch.fx import symbolic_trace
from torch.fx.passes.shape_prop import ShapeProp

from recover_model import BASE, ROOT, FP_HASH, recover


def dims(node):
    """统一记 NCHW，向量保留真实的 batch 维。"""
    return tuple(node.meta["tensor_meta"].shape)


def pretty(node):
    return "x".join(map(str, dims(node)))


def operator_stats(node, graph):
    # MAC 口径与公司 complexity.json 对齐。一次乘加记一个 MAC。
    # BN、激活、残差、池化仍出现在逐层表中，单独计形状和参数。
    rows = {
        "kind": "", "kernel": "", "stride": "", "padding": "", "groups": "",
        "params": 0, "buffer_bytes": 0, "macs": 0,
    }
    if node.op == "call_module":
        module = graph.get_submodule(node.target)
        rows["kind"] = type(module).__name__
        rows["params"] = sum(p.numel() for p in module.parameters(recurse=False))
        rows["buffer_bytes"] = sum(b.numel() * b.element_size() for b in module.buffers(recurse=False))
        if isinstance(module, nn.Conv2d):
            # 使用含组数的真实权重尺寸，以免把深度卷积多算 Cin 倍。
            rows.update(kernel="x".join(map(str, module.kernel_size)),
                        stride="x".join(map(str, module.stride)),
                        padding="x".join(map(str, module.padding)), groups=module.groups)
            if module.groups == module.in_channels == module.out_channels:
                rows["kind"] = "DW"
            elif module.kernel_size == (1, 1) and module.groups == 1:
                rows["kind"] = "PW"
            else:
                rows["kind"] = "Stem"
            rows["macs"] = math.prod(dims(node)) * math.prod(module.weight.shape[1:])
        if isinstance(module, nn.Linear):
            rows["macs"] = math.prod(dims(node)) * module.in_features
    elif node.op == "call_function":
        if node.target is operator.add:
            rows["kind"] = "Add"
        elif node.target is torch.nn.functional.adaptive_avg_pool2d:
            rows["kind"] = "GlobalAveragePool"
        elif node.target is torch.flatten:
            rows["kind"] = "Flatten"
        else:
            raise ValueError(f"未审计操作 {node.target}")
    else:
        raise ValueError(f"未审计节点 {node.op}")
    return rows


def layer_table(model):
    # 实际执行一次形状传播，并确认被追踪的运算与原图输出没有差异。
    net = symbolic_trace(model)
    dummy = torch.zeros(1, 3, 256, 256)
    with torch.inference_mode():
        out = ShapeProp(net).propagate(dummy)
        torch.testing.assert_close(out, model(dummy), rtol=0, atol=0)
    rows = []
    for node in net.graph.nodes:
        if node.op in ("placeholder", "output"):
            continue
        stats = operator_stats(node, net)
        # features.i 表示一个倒残差块。函数形式的 Add 跟在所属的投影层之后。
        if node.op == "call_module" and node.target.startswith("features."):
            stage = ".".join(node.target.split(".")[:2])
        elif stats["kind"] == "Add":
            stage = rows[-1]["stage"]
        else:
            stage = "classifier"
        rows.append({
            "index": len(rows) + 1, "stage": stage, "node": node.name,
            "module": str(node.target) if node.op == "call_module" else "",
            "parents": "|".join(n.name for n in node.all_input_nodes),
            "input_nchw": "|".join(pretty(n) for n in node.all_input_nodes),
            "output_nchw": pretty(node), "out_elements": math.prod(dims(node)), **stats,
        })
    return rows


def stage_table(rows):
    stages = defaultdict(list)
    for row in rows:
        stages[row["stage"]].append(row)
    return [{
        "stage": stage, "input_nchw": group[0]["input_nchw"], "output_nchw": group[-1]["output_nchw"],
        "ops": "+".join(row["kind"] for row in group),
        "stride_spatial": next((row["stride"] for row in group if row["kind"] in ("DW", "Stem")), "1x1" if stage != "classifier" else ""),
        "max_tensor_elements": max(row["out_elements"] for row in group),
        "params": sum(row["params"] for row in group), "macs": sum(row["macs"] for row in group),
    } for stage, group in stages.items()]


def write_csv(path, table):
    with path.open("w", encoding="utf-8-sig", newline="") as f:
        wr = csv.DictWriter(f, list(table[0]))
        wr.writeheader()
        wr.writerows(table)


def collect(base, out):
    torch.set_num_threads(2)
    model, names, epoch = recover(base)
    rows = layer_table(model)
    stages = stage_table(rows)
    out.mkdir(parents=True, exist_ok=True)
    counts = Counter(row["kind"] for row in rows)
    macs = Counter()
    params = Counter()
    for row in rows:
        macs[row["kind"]] += row["macs"]
        params[row["kind"]] += row["params"]
    total_params = sum(p.numel() for p in model.parameters())
    if total_params != sum(params.values()):
        raise ValueError("参数表未覆盖所有参数，或共享权重被重复计算。")
    report = {
        "model": "mobilenet_v2", "classes": len(names), "epoch": epoch, "best_pt_sha256": FP_HASH,
        "input": [1, 3, 256, 256], "output": [1, 19], "batch": 1,
        "operators": counts, "macs_per_operator": macs, "params_per_operator": params,
        "params": total_params, "macs": sum(macs.values()), "flops_conv_linear": 2 * sum(macs.values()),
        "fp32_parameter_bytes": sum(p.numel() * p.element_size() for p in model.parameters()),
        "buffer_bytes": sum(row["buffer_bytes"] for row in rows),
        "max_single_activation_elements": max(row["out_elements"] for row in rows),
        "best_pt_bytes": (base / "weights/mobilenet_v2/best.pt").stat().st_size,
        "onnx_fp32_bytes": (base / "software/onnx/mobilenet_v2.onnx").stat().st_size,
        "int8_pack_bytes": (base / "weights/mobilenet_v2/int8_parameters.npz").stat().st_size,
        "counted_macs": ["Conv2d", "Linear"],
        "excluded_macs": ["bias", "BatchNorm2d", "ReLU6", "Add", "GlobalAveragePool", "Flatten", "Dropout"],
    }
    reference = json.loads((base / "runs/19class_v2/experiments/mobilenet_v2/complexity.json").read_text(encoding="utf-8-sig"))
    for key in ("params", "macs", "flops_conv_linear", "fp32_parameter_bytes", "max_single_activation_elements"):
        if report[key] != reference[key]:
            raise ValueError(f"与归档 {key} 不同，请检查模型与输入尺寸。")
    if sum(row["macs"] for row in stages) != report["macs"]:
        raise ValueError("分块统计和逐层统计不同。")
    write_csv(out / "layers.csv", rows)
    write_csv(out / "stages.csv", stages)
    (out / "structure.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", type=Path, default=BASE)
    parser.add_argument("--out", type=Path, default=ROOT / "reports")
    options = parser.parse_args()
    collect(options.base, options.out)
