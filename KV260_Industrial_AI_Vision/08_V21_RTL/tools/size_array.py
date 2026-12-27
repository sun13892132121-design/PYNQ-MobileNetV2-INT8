"""依照 V20 的冻结包头分析逐点阵列宽度，并报告形状和供数约束。
本工具只算下界，不估计 FPS。未生成 32/64 分区 RTL，也不能靠截短寻址来适配超容量的包。
"""
import argparse
import csv
from hashlib import sha256
import json
from pathlib import Path
import struct

ROOT = Path(__file__).resolve().parents[1]
PACK_SHA = '350b3a9394a91904ea1c9d94e3d57d7563148123334bff83c8384bddb8542f65'


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def workload(v20):
    data = (v20 / 'deployment/p125/parameters.bin').read_bytes()
    require(sha256(data).hexdigest() == PACK_SHA, 'unexpected parameter set')
    plan = json.loads((ROOT / 'uram/u1344/schedule.json').read_bytes())
    tasks = []
    for k, p in enumerate(plan['packets']):
        if p['code'] not in (10, 12):
            continue
        h = struct.unpack_from('<16I', data, p['const'] - plan['parameter_offset'])
        _, op, activations, weights, cin, cout, ih, iw = h[:8]
        require(op == p['code'] and cin % 8 == 0 and cout % 4 == 0, 'channel packing')
        require(ih * iw % 4 == 0 and activations == cin * ih * iw // 4, 'image layout')
        require(weights == cin * cout // 4, 'matrix layout')
        tasks.append((k, cin, cout, ih * iw, weights, bool(op == 12 and (h[13] & 1))))
    require(len(tasks) == 342 and sum(t[-1] for t in tasks) == 44, 'unexpected geometry')
    return tasks


def analyze(tasks, banks, twin, twin_all=False):
    """以一个包为单位取下界。输入通道向上取整，尾部参与调度但不算有效 MAC。"""
    capacity_a = 32768 // banks
    capacity_w = 8192 // banks
    max_a = max_w = issue = with_output = with_matrix = active = padded = 0
    bad = []
    for k, cin, cout, pixels, weights, stride2 in tasks:
        rows = (cin + banks - 1) // banks
        area, groups = pixels // 4, cout // 4
        max_a = max(max_a, rows * area)
        max_w = max(max_w, rows * groups)
        if rows * area > capacity_a or rows * groups > capacity_w:
            bad.append(k)
        # 每个发射位置同时处理 4 或 8 个像素。每个输出组包含 4 个输出通道。
        lanes = 4 if area % 2 else 8
        slots = pixels // lanes * groups
        dual = twin_all or (twin and stride2)
        matrix_cycles = (weights + 1) // 2
        # 分区读、逐点结果排空和权重传入能够重叠，下界应取最大值，不能累加。
        # 只计 DOT 与对应的矩阵输入，未计激活加载、包头、行边界、排空流水、下游停顿。
        floor = slots * max(rows, lanes // (2 if dual else 1))
        issue += slots * rows
        with_output += floor
        with_matrix += max(floor, matrix_cycles)
        active += pixels * cin * cout
        padded += pixels * rows * banks * cout
    require(active == 350748672, 'dot count mismatch')
    return dict(banks=banks, twin_stride2=int(twin), max_input_words=max_a,
                bank_input_words=capacity_a, max_filter_words=max_w,
                bank_filter_words=capacity_w, over_capacity_packets=len(bad),
                first_over_capacity_packet=bad[0] if bad else '',
                eligible_at_current_capacity=int(not bad), true_dot_macs=active,
                padded_dot_macs=padded, valid_mac_fraction=round(active / padded, 6),
                read_issue_floor=issue, including_output_floor=with_output,
                including_matrix_floor=with_matrix)


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--v20', type=Path, required=True)
    ap.add_argument('--csv', type=Path, help='另存 CSV，省略则仅报告和核查')
    ap.add_argument('--all-pw', action='store_true', help='假设所有逐点层都采用 D16 的双结果流水')
    args = ap.parse_args()
    tasks = workload(args.v20)
    if args.all_pw:
        # D16 在独立 PW 和所有融合块上都接收逐点双字，保持旧 CSV 的默认格式。
        rows=[dict(analyze(tasks,n,True,True),twin_all=1) for n in (4,8,16,32,64)]
        require(rows[2]['including_output_floor']==982528, 'D16 emission floor')
    else:
        rows = [analyze(tasks, n, t) for n in (4, 8, 16, 32, 64) for t in (False, True)]
    for row in rows:
        n = row['banks']
        if n in (8,16) and not row['twin_stride2']:
            reference = json.loads((ROOT / f'banks/b{n}/stats.json').read_bytes())['statistics']
            require(row['including_output_floor'] == reference['issue_floor_cycles'], 'DOT floor')
            require(row['max_input_words'] == reference['max_bank_input_words'], 'input depth')
            require(row['max_filter_words'] == reference['max_bank_filter_words'], 'filter depth')
        print(f"{n:2d} banks twin_stride2={row['twin_stride2']} twin_all={int(args.all_pw)} fit={row['eligible_at_current_capacity']} "
              f"max_depth={row['max_input_words']}/{row['bank_input_words']} "
              f"dot_and_matrix_floor={row['including_matrix_floor']}")
    if args.csv:
        with args.csv.open('w', encoding='utf-8', newline='') as f:
            writer = csv.DictWriter(f, fieldnames=list(rows[0]))
            writer.writeheader()
            writer.writerows(rows)


if __name__ == '__main__':
    main()
