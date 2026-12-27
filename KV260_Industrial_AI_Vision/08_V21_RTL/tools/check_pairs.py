"""验证 V21 K16 乘法打包的有符号数学，不调用仿真器或 FPGA。
对 256×256 个权重对同时广播，再枚举 256 个像素，保留计数和取值范围。
与 XSim 的寄存器级时序验证、整帧分数比对分开报告。
"""
import argparse
import json
from pathlib import Path

import numpy as np


def verify():
    values = np.arange(-128, 128, dtype=np.int64)
    low, high = values[:, None], values[None, :]
    upper = high - (low < 0)
    packed = (upper << 16) | (low & 65535)
    if not np.array_equal(packed, (high << 16) + low):
        raise ArithmeticError('Incorrect signed weight packing')
    if np.min(packed) < -(1 << 24) or np.max(packed) >= (1 << 24):
        raise ArithmeticError('Weight does not fit the signed 25-bit register')
    corrected = checked = 0
    pmin = pmax = 0
    for pixel in values:
        product = pixel * packed
        pmin = min(pmin, int(np.min(product)))
        pmax = max(pmax, int(np.max(product)))
        carry = (product >> 15) & 1
        actual_low = ((product & 0xffff) ^ 0x8000) - 0x8000
        actual_high = ((((product >> 16) + carry) & 0xffff) ^ 0x8000) - 0x8000
        if np.any(actual_low != pixel*low) or np.any(actual_high != pixel*high):
            raise ArithmeticError(f'Mismatched product at activation {pixel}')
        corrected += int(carry.sum())
        checked += int(product.size)
    if checked != 256 ** 3 or pmin < -(1 << 32) or pmax >= (1 << 32):
        raise ArithmeticError('Incomplete enumeration or signed product overflow')
    return dict(scope='exhaustive integer arithmetic, not RTL or on-board timing',
                implementation='K16 v21_kernel_pair', dtype='int8',
                weight_pairs=int(packed.size), activation_values=int(values.size),
                triples_checked=checked, products_checked=2*checked,
                packed_range=[int(np.min(packed)), int(np.max(packed))],
                product_range=[pmin,pmax], high_corrections=corrected,
                mismatches=0, passed=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--out', type=Path)
    args = parser.parse_args()
    summary = verify()
    if args.out:
        args.out.parent.mkdir(exist_ok=True,parents=True)
        args.out.write_bytes((json.dumps(summary, indent=2)+'\n').encode())
    print(json.dumps(summary))
