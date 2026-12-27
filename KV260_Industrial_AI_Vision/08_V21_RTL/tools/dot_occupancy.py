"""Bounds for the DOT state and the preceding ACT and configuration transfers."""
from __future__ import annotations

from collections import Counter, defaultdict
from pathlib import Path
import argparse
import csv
import hashlib
import io
import json

from size_array import analyze, require, workload

RTL = Path(__file__).resolve().parents[1]
ROOT = RTL.parent
SIM = ROOT / '10_Simulation' / 'results'
EVIDENCE = RTL / 'analysis'
ARCH = {
    'h125': (4,0), 'u1344': (4,0), 'u1344_125':(4,0),
    'b8_125': (8,0), 'b16_125': (16,0), 'r16_125': (16,0),
    'p16_125': (16,1), 'p16_150': (16,1), 'm16_150': (16,1), 'k16_150': (16,1),
    'a16_150': (16,1), 'd16_150': (16,2), 'f16_150': (16,2),
    's16_125': (16,2), 's16_150': (16,2), 's16_166': (16,2),
    'w16_125': (16,2), 'w16_150': (16,2), 'w16_166': (16,2),
    't16_150': (16,2), 't16_166': (16,2),
}
SHAPES = EVIDENCE / 'dot_shapes.csv'


def read_rows(src):
    with src.open(encoding='utf-8-sig', newline='') as f:
        return list(csv.DictReader(f))


def dump_rows(rows):
    f = io.StringIO()
    out = csv.DictWriter(f, list(rows[0]), lineterminator='\n')
    out.writeheader()
    out.writerows(rows)
    return f.getvalue()


def shapes(v20):
    if v20:
        data = [dict(packet=k, cin=ci, cout=co, pixels=n, matrix_words=w, stride2=int(s))
                for k,ci,co,n,w,s in workload(v20)]
    else:
        data = [{k:int(v) for k,v in r.items()} for r in read_rows(SHAPES)]
    tasks = [(r['packet'],r['cin'],r['cout'],r['pixels'],r['matrix_words'],bool(r['stride2'])) for r in data]
    require(len(tasks)==342 and sum(r[-1] for r in tasks)==44, 'shape count')
    return tasks, data


def verified(tag):
    folder = SIM / (tag + '_system')
    if not folder.exists():
        return None
    obj = json.loads((folder/'result.json').read_bytes())
    require(obj['passed'] and obj['profile']==tag and obj.get('service','standard') == 'standard', tag)
    x = obj['tests']['frame']
    src = folder / 'node_deltas.csv'
    require(hashlib.sha256(src.read_bytes()).hexdigest()==x['node_deltas_sha256'], tag+' node trace')
    require(x['matched_score_and_index_words']==20, tag+' final output')
    rows = read_rows(src)
    require(len(rows)==48 and 1+sum(int(r['cycles']) for r in rows)==x['counters']['cycles'], tag+' total')
    return rows


def account(plan, tasks, banks, mode, act_width):
    by_node = defaultdict(Counter)
    for k,ci,co,n,w,s2 in tasks:
        p = plan[k]
        node = p['node']
        require(p['code'] in (10,12) and ci*co==4*w and co==4*p['groups'], node+' matrix')
        require(p['code']==12 or not s2, node+' stride')
        words = p['line']*p['lines']
        require(words in (0,ci*n//4) and w<=p['tail'], node+' activations')
        lanes = 8 if n%8==0 else 4
        columns = (n//lanes)*(co//4)
        issue = columns*((ci+banks-1)//banks)
        dual = mode==2 or (mode==1 and s2)
        emit = columns*lanes//(2 if dual else 1)
        matrix = (w+1)//2
        cfg = 16 + p['tail'] - w
        act = (words+act_width-1)//act_width
        by_node[node].update(dict(
            packets=1, resident_packets=int(not words), tx=words+16+p['tail'], double_pw_packets=int(dual),
            dot_mac=n*ci*co, cfg_floor=cfg, act_floor=act, issue_floor=issue,
            emit_extra=max(0,emit-issue), matrix_extra=max(0,matrix-max(emit,issue)),
            full_floor=cfg+act+max(issue,emit,matrix)))
    total = sum(by_node.values(), Counter())
    ref = analyze(tasks,banks,bool(mode),mode==2)
    require(len(by_node)==34 and total['packets']==342 and total['dot_mac']==ref['true_dot_macs'], 'pointwise shape')
    require(total['resident_packets']==289 and total['act_floor']*act_width==940544 and total['cfg_floor']==77112, 'transfer count')
    require(total['issue_floor']==ref['read_issue_floor'] and
            total['issue_floor']+total['emit_extra']==ref['including_output_floor'] and
            total['issue_floor']+total['emit_extra']+total['matrix_extra']==ref['including_matrix_floor'], 'DOT floor')
    return by_node


def collect(plan, tasks):
    materialized = list(dict.fromkeys(r['node'] for r in plan))
    require(len(materialized)==48 and len(plan)==387, 'unexpected plan')
    expect = [i for i,r in enumerate(plan) if r['code'] in (10,12)]
    require(expect==[t[0] for t in tasks], 'mismatched packet order')
    resources = json.loads((ROOT/'09_Vivado_Project'/'DSP_MAP.json').read_bytes())
    detail, table = [], []
    for tag,(banks,mode) in ARCH.items():
        trace = verified(tag)
        if not trace:
            continue
        width = 4 if tag.startswith(('w16','t16')) else 2
        if width==4:
            events = json.loads((SIM/(tag+'_system')/'result.json').read_bytes())['tests']['frame']
            require(events['quad_packets']==53 and events['quad_beats']==235136 and events['quad_words']==940544, 'ACT coverage')
        nodes = account(plan,tasks,banks,mode,width)
        if tag in resources:
            require(resources[tag]['bank_count']==banks, tag+' routed Bank count')
        facts = []
        for i, (label, t) in enumerate(zip(materialized,trace)):
            if label not in nodes:
                continue
            x = nodes[label]
            require(int(t['index'])==i and int(t['packets'])==x['packets'] and int(t['tx'])==x['tx'], label+' simulation')
            require(x['full_floor']<=int(t['cycles']), label+' floor')
            x.update(dict(cycles=int(t['cycles']), delta=int(t['cycles'])-x['full_floor']))
            facts.append(dict(tag=tag,node=label,banks=banks,output_mode=mode,act_width=width,**x))
        # Counter addition drops zeros. Restore zero-valued fields from the first row's schema.
        keys = next(iter(nodes.values())).keys()
        z = {k:sum(v[k] for v in nodes.values()) for k in keys}
        require(z['issue_floor']+z['emit_extra']+z['matrix_extra']+z['act_floor']+z['cfg_floor']==z['full_floor'], 'sum')
        table.append(dict(tag=tag,banks=banks,output_mode=mode,act_width=width,**z,
                          packed_product_ratio=round(z['dot_mac']/(banks*32*z['cycles']),8)))
        detail.extend(facts)
    return table, detail

def page(table, detail):
    z = {r['tag']:r for r in table}
    rows = [
        '# 点积阵列有多少拍在做有用工作',
        '',
        '[整帧节点对照](../../10_Simulation/results/RTL_COMPARE.html) · [点积形状](../analysis/dot_shapes.csv) · [版本汇总](../analysis/dot_summary.csv) · [逐节点拆分](../analysis/dot_nodes.csv) · [DSP 归属](../../09_Vivado_Project/DSP_MAP.md)',
        '',
        '## 统计边界',
        '',
        '只取 34 个包含逐点卷积的物化节点，共 342 包。融合节点包括相邻 DW 的耗时，但分子只数 PW 的乘加。'
        '单张固定输入的 RTL 仿真与板测使用不同的总线响应。本页数值只用于识别瓶颈。',
        '',
        '一个 Bank 有 16 个打包乘法器，每个产生两个单独的 INT8 乘积。'
        '表中“比例”按实际调度的点积 MAC 数 ÷（Bank 数 × 32 × 34 个节点累计周期）计算。'
        '分子含分块重叠区域的乘积，不算通道对齐补零。分母包括节点输入、配置、计算、写出与等待。'
        '因此这个比例衡量点积阵列在这些节点内的有效乘积密度，不能直接当作全板 DSP 忙碌率。',
        '',
        '| 仿真快照 | Bank 数 | 同拍输出 | ACT 宽度 | 发射下界 | 输出增加 | 矩阵增加 | ACT 和配置 | 合计下界 | XSim 周期 | 比例 |',
        '|---|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|',
    ]
    for r in table:
        mode = ('单字','仅步长 2 双字','所有 PW 双字')[r['output_mode']]
        rows.append(f"| [{r['tag']}](../../10_Simulation/results/{r['tag']}_system/node_deltas.csv) | {r['banks']} | {mode} | {r['act_width']} 字 "
                    f"| {r['issue_floor']:,} | {r['emit_extra']:,} | {r['matrix_extra']:,} | {r['act_floor']+r['cfg_floor']:,} "
                    f"| {r['full_floor']:,} | {r['cycles']:,} | {r['packed_product_ratio']:.2%} |")
    rows += [
        '',
        '## 拆一包',
        '',
        'S16 的[计算核第 212 至 243 行](../tuned/s16/rtl/cnn_axis_wrapper.v#L212)定义双字接收条件，'
        '[第 1003 至 1058 行](../tuned/s16/rtl/cnn_axis_wrapper.v#L1003)给出 DECODE、ACT、BIAS、MULT、SHIFT、FLOAD、PWLOAD、DOT 的先后关系。',
        '',
        '1. 每个包头有 16 个单字。BIAS、MULT、SHIFT 和融合元数据在进入 DOT 前单字接收。'
        '配置下界为 16 + tail − 矩阵字数。矩阵字数为输入通道数 × 输出通道数 ÷ 4。',
        '2. 已驻留激活通过标签和形状检查时跳过 ACT，其他包需先送入激活。'
        '每包至少用 ⌈line × lines ÷ ACT 宽度⌉ 拍。W16 在指定的 53 个分块上改为四字，详见[逐包检查](../analysis/quad_act.json)。342 包中有 289 包复用驻留激活。',
        '3. 每个发射位置并行处理 4 或 8 个像素和 4 个输出通道。'
        '发射位置数 = 像素数 ÷ 并行像素数 × 输出通道数 ÷ 4，'
        '发射拍数 I = 发射位置数 × ⌈输入通道数 ÷ Bank 数⌉。',
        '4. 输出下界 E = 像素数 × 输出通道数 ÷ 4 ÷ 每拍字数。'
        '矩阵传入下界 W = ⌈矩阵字数 ÷ 2⌉。这三部分可能重叠，因此逐包取 max(I, E, W)。'
        '表中“输出增加”为 max(E − I, 0)，“矩阵增加”为 max(W − max(I, E), 0)。'
        '二者是下界拆分，不能当作互斥的实测停顿拍数。',
        '5. 逐包相加得到下界。控制状态切换、分组依赖、卷积行边界、流水排空和总线空洞都可能使实际周期更长。'
        '下界与实测之差不代表能够全部省去的时间。',
        '',
        '## 下一处应先测哪里',
        '',
    ]
    if 's16_150' in z:
        r = z['s16_150']
        q = [v for v in detail if v['tag']=='s16_150']
        load = max(q,key=lambda v:v['act_floor'])
        emit = max(q,key=lambda v:v['emit_extra'])
        rows += [
            f"仅 S16 在这 34 个节点中，激活装载下界就有 {r['act_floor']:,} 拍，占这些节点总时长的 {r['act_floor']/r['cycles']:.1%}。"
            '这里统计到计算核入口。片上 URAM 中的数据仍需进入各个 Bank，不能把这部分当作 DDR 流量。', '',
            f"- **{load['node']}** 的 ACT 至少 {load['act_floor']:,} 拍，节点共 {load['cycles']:,} 拍。"
            '先量化上一包计算期间能否安全预取下一组激活，再考虑分区双缓冲。检查读写同址、缓存深度、权重传入争用和边界标签。',
            f"- **{emit['node']}** 的输出约束相对纯发射多出 {emit['emit_extra']:,} 拍。"
            '此处继续加宽 Bank 只能压低发射下界。要让收益落地，还需同时扩宽重量化、窗口推进、片上重排和写端口。', '',
        ]
    if 's16_150' in z and 'w16_150' in z:
        p,r = z['s16_150'],z['w16_150']
        nominal,actual = p['act_floor']-r['act_floor'], p['cycles']-r['cycles']
        rows += [
            '### W16 四字装载的结果', '',
            f"在同一批 {r['packets']} 个 PW 包上，ACT 下界降低 {nominal:,} 拍。"
            f"34 个物化节点的实际仿真周期减少 {actual:,} 拍，较下界变化相差 {actual-nominal:+,} 拍。"
            '其余控制、总线服务与行切换开销由仿真计入。该表只覆盖含 PW 的节点，整帧统计还包括 14 个其他节点和收尾。', '',
        ]
    rows += [
        '## 如何复核',
        '',
        '在 08_V21_RTL 下运行以下命令。第一条使用随附形状表和仿真记录，无需模型权重。第二条在有内部原工程时额外回查每条包头。更新仿真记录后去掉 --check 重建本页及关联表。',
        '',
        chr(96)*3+'powershell',
        'python -B tools\\dot_occupancy.py --check',
        'python -B tools\\dot_occupancy.py --check --v20 $old',
        chr(96)*3, '',
        '其中 $old 需先设为 V20 工程目录。形状表只保留包序号、矩阵维度、像素数与步长标记，原始系数始终留在内部工程。', '',
    ]
    return '\n'.join(rows)


def main():
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--check',action='store_true')
    ap.add_argument('--v20',type=Path)
    opt=ap.parse_args()
    tasks, raw = shapes(opt.v20)
    plan = json.loads((RTL/'uram'/'u1344'/'schedule.json').read_bytes())['packets']
    table, detail = collect(plan,tasks)
    require(table and len(detail)==34*len(table), 'missing tests')
    outputs = {SHAPES:dump_rows(raw), EVIDENCE/'dot_summary.csv':dump_rows(table),
               EVIDENCE/'dot_nodes.csv':dump_rows(detail), RTL/'docs'/'V21_点积瓶颈.md':page(table,detail)}
    for p, text in outputs.items():
        if opt.check:
            require(p.read_text('utf-8')==text, 'stale or inconsistent file '+p.name)
        else:
            p.write_bytes(text.encode('utf-8'))
    print('PASS DOT_ACCOUNT',len(table),'profiles',len(detail),'nodes',len(raw),'packet shapes')


if __name__=='__main__':
    main()
