"""V15 opcode 12. Shared packet layout for the PYNQ driver and RTL tests.

The driver only rewires single-consumer PW -> DW edges. We keep the DW id
and output name for the check/capture API, preserving both quantizers. Only
the DW output leaves the accelerator. No convolution runs in this module.
"""
from collections import Counter
import json
from pathlib import Path

import numpy as np


def execution_plan(plan):
    """Rewrite a copy of the schedule, never the model or its parameters."""
    uses = Counter(name for op in plan["ops"] for name in op["inputs"])
    uses[plan["output"]] += 1
    schedule = []
    for dw in plan["ops"]:
        pw = schedule[-1] if schedule else None
        if (pw and pw["kind"] == dw["kind"] == "Conv"
                and pw["groups"] == 1 and pw["weight_shape"][2:] == [1, 1]
                and dw["groups"] > 1 and dw["inputs"] == [pw["output"]]
                and uses[pw["output"]] == 1):
            if pw["output_shape"] != dw["input_shape"] or pw["output_scale"] != dw["input_scale"]:
                raise ValueError("Incompatible PW/DW input: " + dw["id"])
            schedule[-1] = dict(dw, fused_pw=pw, inputs=pw["inputs"],
                                input_shape=pw["input_shape"], input_scale=pw["input_scale"])
        else:
            schedule.append(dw)
    return dict(plan, ops=schedule)


def _windows(height, out_h, stride, max_rows):
    """Partition *output* rows. A boundary row must not be padded twice.

    DW output [y, z) consumes PW rows [y*s-1, (z-1)*s+2). Clip to image
    bounds. Adjacent tiles overlap by 3-s real rows. Top/bottom flags are
    set only where the receptive field actually extends beyond the image.
    """
    y = 0
    while y < out_h:
        begin = max(0, y * stride - 1)
        limit = begin + max_rows
        z = out_h if limit >= height else min(out_h, 1 + (limit - 2) // stride)
        if z <= y:
            raise ValueError("PW/DW tile cannot hold one receptive field")
        end = min(height, (z - 1) * stride + 2)
        yield y, z, begin, end, int(y == 0), int((z - 1) * stride + 2 > height)
        y = z


def compile_fused(op, engine):
    """Return word offsets, static words and writable activation slices.

    Descriptor columns match struct tile_desc in transfer.c. Offsets are
    relative to this layer. FastDriver relocates TX to its own aligned slot.
    """
    pw = op["fused_pw"]
    key = pw["id"]
    ci, height, width = pw["input_shape"]
    co, h, w = op["output_shape"]
    stride = op["stride"][0]
    if not (pw["weight_shape"] == [co, ci, 1, 1] and pw["pads"] == [0]*4
            and pw["stride"] == [1, 1] and pw["output_shape"] == [co, height, width]
            and op["weight_shape"] == [co, 1, 3, 3] and op["groups"] == co
            and op["pads"] == [1]*4 and stride in (1, 2) and op["stride"] == [stride]*2
            and (h * stride, w * stride) == (height, width)
            and min(co, ci, height, width) > 0 and co % 4 == ci % 4 == width % 4 == 0
            and all(x.get("activation") in ("relu6", "none", None) for x in (pw, op))):
        raise ValueError("Unsupported PW/DW geometry: " + key)
    batches = engine.batches[key]
    groups_max = max(g for _, g, _ in batches)
    max_rows = min(131072 // ci, 32768 // groups_max) // width
    parts, plan, tiles = [], [], []
    tx = rx = 0
    for y, z, begin, end, top, bottom in _windows(height, h, stride, max_rows):
        rows = end - begin
        tag = 1 + (int(key[2:]) << 16) + y
        n = ci * rows * width // 4
        flags = ((stride - 1) | (top << 1) | (bottom << 2)
                 | (int(op.get("activation") == "relu6") << 3))
        next_channel = 0
        for first, groups, (weights, tail) in batches:
            reuse = first != 0
            cout = 4 * groups
            if not (first == next_channel and 1 <= groups <= 8 and first + cout <= co
                    and 0 < n <= 32768 and rows * width * groups <= 32768
                    and len(weights) == ci * groups <= 8192 and len(tail) == 3 * cout):
                raise ValueError("Invalid fused PW batch: " + key)
            next_channel += cout
            head = np.array([0x50414331, 12, n, len(weights), ci, cout, rows, width,
                             rows, width, 1, 1, int(pw.get("activation") == "relu6"),
                             flags, int(reuse), tag], dtype="<u4")
            parts.append(head)
            if not reuse:
                tiles.append((tx + 16, n, (ci, rows, width), begin, end, width))
                parts.append(np.zeros(n, dtype="<u4"))
            parts.extend((weights, tail))
            for c in range(first, first + cout, 4):
                kernel, coeff = engine.fixed[op["id"], c]
                if len(kernel) != 9 or len(coeff) != 12:
                    raise ValueError("Invalid DW parameters: " + op["id"])
                parts.extend((kernel, coeff))
            size = 16 + (0 if reuse else n) + len(weights) + len(tail) + 21 * groups
            pixels = (z - y) * w
            nout = pixels * groups
            offset = (first * h + y) * w
            if not (0 < size <= 65536 and 0 < nout <= 32768
                    and offset + (cout - 1) * h * w + pixels <= co * h * w):
                raise ValueError("Invalid fused DMA dimensions: " + key)
            plan.append([tx, rx, size, nout, groups, offset, pixels, h * w])
            tx += size
            rx += nout
        if next_channel != co:
            raise ValueError("Missing output channels: " + key)
    fixed = np.concatenate(parts)
    if fixed.dtype != np.dtype("<u4") or fixed.size != tx or 4 * rx != co * h * w:
        raise ValueError("Invalid fused layer template: " + key)
    return np.asarray(plan, dtype="<u4"), fixed, tiles


def iter_packets(root, sample, dw_id=None):
    """Yield (DW id, index within layer, TX words, expected RX words).

    Offline only. Use the same parameters and descriptor compiler as hardware,
    but source feature maps from an independent golden_reference NPZ. Replay
    packets in order starting with reuse=0, including before a new tile.
    """
    from grouped import GroupedPointwise
    from optimized_graph import OptimizedGraph

    class OfflineGraph(GroupedPointwise, OptimizedGraph):
        pass

    root = Path(root)
    plan = json.loads((root / "configs/graph_plan.json").read_text(encoding="utf-8"))
    with np.load(root / "weights/int8_parameters.npz", allow_pickle=False) as p:
        engine = OfflineGraph(plan, dict(p), None)
    sources = {op["output"]: op["id"] + "_output" for op in plan["ops"]}
    sources[plan["input"]] = "quantized_input"
    selected = [op for op in execution_plan(plan)["ops"]
                if "fused_pw" in op and dw_id in (None, op["id"])]
    if not selected:
        raise ValueError("No matching fused layer: " + str(dw_id))
    with np.load(sample, allow_pickle=False) as ref:
        for op in selected:
            a = ref[sources[op["inputs"][0]]]
            out = ref[op["id"] + "_output"].reshape(op["output_shape"][0], -1)
            table, buf, tiles = compile_fused(op, engine)
            for i, n, shape, begin, end, iw in tiles:
                buf[i:i+n].view("i1").reshape(shape)[:] = a[:, begin:end, :iw]
            for index, row in enumerate(table):
                tx, _, size, nout, groups, off, pixels, pitch = map(int, row)
                channel, start = divmod(off, pitch)
                expected = out[channel:channel+4*groups, start:start+pixels]
                expected = expected.reshape(groups, 4, pixels).transpose(0, 2, 1)
                rx = np.ascontiguousarray(expected).view("<u4").reshape(nout)
                yield op["id"], index, buf[tx:tx+size], rx
