"""Attribute post-route DSP blocks to direct children of the selected CNN core."""
from pathlib import Path
import argparse
import collections
import csv
import hashlib
import json
import re

HERE = Path(__file__).resolve().parents[1]
ROL = HERE.parent / '08_V21_RTL'
DIRECT = {
    '(u_engine)': 'local',
    'rq[].u_rq': 'rq',
    'rq[].u_hi': 'rq_hi',
    'dw_rq[].u_rq': 'dw_rq',
    'dw_rq[].u_q_right': 'dw_rq_hi',
    'u_mac': 'mac',
    'spatial[].u_parallel': 'mac',
    'stem_shared[].lanes[].dual': 'stem_pair',
}


def require(condition, detail):
    if not condition:
        raise ValueError(detail)


def group(name, module):
    key = re.sub(r'\[\d+\]', '[]', name)
    if re.fullmatch(r'bank(?:4|8|16)\[\]\.dot\[\]\.u_pair', key):
        require(module.startswith('v17_mac2'), name)
        return 'bank'
    return DIRECT.get(key, 'other')


def inspect(row):
    name = row['name']
    src = HERE / 'builds' / name / 'reports' / 'implemented_hierarchy.rpt'
    table = []
    for line_no, raw in enumerate(src.read_text('utf-8').splitlines(), 1):
        if not raw.startswith('|'):
            continue
        # Preserve the report's leading whitespace for hierarchy depth.
        cols = raw[1:].rstrip('| ').split('|')
        if len(cols) != 11 or not cols[-1].strip().isdigit():
            continue
        indent = len(cols[0]) - len(cols[0].lstrip())
        table.append((line_no, indent, cols[0].strip(), cols[1].strip(), int(cols[-1])))
    engine = [i for i, t in enumerate(table) if t[2] == 'u_engine' and t[3] == 'cnn_axis_wrapper']
    require(len(engine) == 1, name + ' missing or ambiguous core')
    offset = engine[0]
    line_no, depth, _, _, total = table[offset]
    require(table[0][2] == 'kv260_mobilenet_v21_top', name + ' top')
    require(total == table[0][-1] == int(row['dsp']), name + ' DSP count outside core or mismatched')
    child_depth = table[offset + 1][1]
    require(child_depth > depth, name + ' missing component rows')
    parts, details = collections.Counter(), collections.defaultdict(list)
    for i, d, inst, mod, n in table[offset + 1:]:
        if d <= depth:
            break
        if d != child_depth:
            continue
        key = group(inst, mod)
        if not n and key == 'other':
            continue
        parts[key] += n
        details[key].append(dict(line=i, name=inst, module=mod, dsp=n))
    require(sum(parts.values()) == total, name + ' total does not reconcile')
    require(parts['bank'] in (64,128,256) and all(q['dsp'] == 1 for q in details['bank']), name + ' bank')
    for k in ('rq', 'dw_rq', 'mac'):
        require(len(details[k]) == 4, name + ' expected four instances of ' + k)
    ratio = 2 * parts['bank']
    return dict(report=src.relative_to(HERE).as_posix(), line=line_no,
                sha256=hashlib.sha256(src.read_bytes()).hexdigest(), total=total, dsp=dict(parts),
                bank_count=parts['bank']//16, bank_int8_products_per_active_cycle=ratio, instances=dict(details))


def link(tag, rec):
    return '[' + tag + '](' + rec['report'] + '#L' + str(rec['line']) + ')'


def tutorial(audit):
    lines = [
        '# 每版的 DSP 用到了哪里',
        '',
        '下表从布线后的层次报告截取。点击版本查看原报告，在其中搜索 ' + chr(96) + 'u_engine' + chr(96) + '。'
        '每一行只加总该层的直属子项及本层自有项，避免把同一 DSP 计入两次。复核脚本同时检查顶层、计算核和发布清单的 DSP 总数。',
        '',
        '| 工程 | 点积 Bank | 通用 MAC | 常规重量化 | DW 重量化 | 首层打包 | 核本层 | 其他 | 实际总数 |',
        '|---|---:|---:|---:|---:|---:|---:|---:|---:|',
    ]
    for tag, rec in audit.items():
        n = collections.Counter(rec['dsp'])
        row = [n['bank'], n['mac'], n['rq']+n['rq_hi'], n['dw_rq']+n['dw_rq_hi'],
               n['stem_pair'], n['local'], n['other'], rec['total']]
        require(sum(row[:-1]) == row[-1], tag + ' category total')
        lines.append('| ' + link(tag, rec) + ' | ' + ' | '.join(str(i) for i in row) + ' |')
    lines += [
        '',
        '“核本层”对应报告中带括号的 (u_engine)。工具将部分乘法直接推入这一层。'
        '表中的首层打包列只计保留为 v21_kernel_pair 子实例的 DSP。为零时仍可能有普通卷积乘法位于本层。'
        '通用 MAC 一栏只统计 mac_array 归属的 DSP。一个保留下来的实例也可能使用逻辑资源而没有 DSP。'
        '[完整映射](DSP_MAP.json) 逐项保存实例名、模块名、行号和报告摘要。',
        '',
        '## 为什么 256 个点积 DSP 能产生 512 个乘积',
        '',
        '在 [v17_mac2.v](../08_V21_RTL/tuned/m16/rtl/v17_mac2.v) 中，两个有符号输入共享同一权重。'
        '先构成 A = hi × 65536 + lo，然后计算 P = A × wt。'
        '高半字要补回低半乘积为负时借走的 1，之后才将两个乘积独立累加。'
        '每个 Bank 内有 16 个 u_pair。16 个 Bank 同时接受有效操作数时可形成 16 × 16 × 2 = 512 个 INT8 乘积。',
        '',
        '这个峰值只适用于该点积阵列的有效工作拍。卷积边界、输入供应、通道尾部、重量化和输出反压都会影响整帧吞吐。'
        '逐节点证据见[整帧仿真](../10_Simulation/results/RTL_COMPARE.html)。',
        '',
        '## 哪次改动增加或释放了资源',
        '',
    ]
    for a,b,label in [
        ('h125','u1344_125','中间激活移至 URAM'),
        ('u1344_125','b8_125','Bank 从 4 个增至 8 个'),
        ('b8_125','b16_125','Bank 从 8 个增至 16 个'),
        ('b16_125','p16_125','增加高半通道的重量化'),
        ('p16_125','m16_150','普通乘法操作数分级并提高目标时钟'),
        ('m16_150','k16_150','在首层后 18 个位置共享输入像素'),
        ('k16_150','a16_150','残差双路并读'),
        ('a16_150','d16_150','双窗口和 DW 双路重量化'),
        ('d16_150','s16_150','分发控制并利用首个 DW 的已有边框'),
        ('s16_150','s16_166','保持计算逻辑并改变目标时钟'),
        ('s16_150','w16_150','片上从每拍两字扩为四字装载'),
        ('w16_150','w16_166','保持四字读入并改变目标时钟'),
        ('w16_150','t16_150','首层与残差地址选择分离'),
        ('w16_166','t16_166','首层与残差地址选择分离'),
    ]:
        if not all(tag in audit for tag in (a,b)):
            continue
        x, y = audit[a], audit[b]
        delta = y['total'] - x['total']
        lines.append(f"- {a} → {b}。{label}，整机 DSP 从 {x['total']} 个变为 {y['total']} 个，变化 {delta:+d} 个。")
    if 'k16_150' in audit and 'm16_150' in audit:
        a, b = (collections.Counter(audit[k]['dsp']) for k in ('m16_150','k16_150'))
        lines += [
            '',
            'K16 的设计推导可见[打包乘法与残差并行](../08_V21_RTL/docs/V21_打包乘法与残差并行.md)。'
            '四个输出通道的首层共有 27 × 4 = 108 个逻辑乘积。前 9 个位置需要兼容逐通道独立输入，保留 36 个乘法器，'
            '其余 18 个位置用 36 个打包乘法器产生 72 个乘积。'
            f"布线后的首层打包子实例用了 {b['stem_pair']} 个 DSP，核本层由 {a['local']} 变为 {b['local']} 个。"
            f"通用 mac_array 组由 {a['mac']} 个变为 {b['mac']} 个。打包乘法器数量与全工程 DSP 的净变化要分开报告。",
        ]
    lines += ['', '在 09_Vivado_Project 中执行 ' + chr(96) + 'python -B scripts/dsp_map.py --check' + chr(96)
              + ' 可只读复核。新增放行版后先刷新 RELEASES.csv，再去掉 --check 重建此页和明细。', '']
    return '\n'.join(lines)


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--check', action='store_true')
    opt = ap.parse_args()
    with (HERE/'RELEASES.csv').open(encoding='utf-8-sig', newline='') as f:
        rows = list(csv.DictReader(f))
    records = {r['name']: inspect(r) for r in rows}
    require(records and len(records) == len(rows), 'duplicate or empty releases')
    outputs = {'DSP_MAP.json':json.dumps(records, ensure_ascii=False, indent=2)+'\n', 'DSP_MAP.md':tutorial(records)}
    for name, txt in outputs.items():
        out = HERE / name
        if opt.check:
            require(out.read_text('utf-8') == txt, 'stale ' + name)
        else:
            out.write_bytes(txt.encode('utf-8'))
    unassigned = {k:v['dsp']['other'] for k,v in records.items() if v['dsp'].get('other')}
    print('PASS V21_DSP_MAP', len(records), 'profiles, other', unassigned)


if __name__ == '__main__':
    main()
