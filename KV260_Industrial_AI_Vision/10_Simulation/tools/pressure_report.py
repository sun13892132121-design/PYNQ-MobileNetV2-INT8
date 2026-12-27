"""比较同一份 RTL 在不同 AXI 从设备服务序列下的仿真结果。
只比较有配套标准整帧试验的版本。总线服务概率不等同于板上的 DDR 带宽。
"""
import csv
from hashlib import sha256
import json
from pathlib import Path
import re

HERE = Path(__file__).resolve().parents[1] / 'results'


def require(ok, explanation):
    if not ok:
        raise ValueError(explanation)


def sha(path):
    return sha256(path.read_bytes()).hexdigest()


def selected(data):
    # 比较实际 RTL 和向量。非标准服务故意修改了 tb_system.sv，故不要求测试台本身相同。
    return {name: digest for name, digest in data['source_sha256'].items()
            if name.endswith(('.hex', '.v'))}


def integers(line):
    return {key: int(value) for key, value in re.findall(r'(\w+)=(\d+)', line)}


def load(folder, key):
    result = json.loads((folder / 'result.json').read_bytes())
    require(result['passed'], str(folder))
    item = result['tests'][key]
    require(sha(folder / (key + '.log')) == item['log_sha256'], f'{folder} log digest')
    return result, item


def read_frame(folder, service):
    result, frame = load(folder, 'frame')
    require(result.get('service', 'standard') == service, f'{folder} service')
    path = folder / 'node_deltas.csv'
    require(frame['matched_score_and_index_words'] == 20, f'{folder} output')
    require(sha(path) == frame['node_deltas_sha256'], f'{folder} deltas')
    with path.open(encoding='utf-8') as fp:
        rows = [{k: int(v) for k, v in row.items()} for row in csv.DictReader(fp)]
    require([r['index'] for r in rows] == list(range(48)), f'{folder} nodes')
    total = {k: sum(r[k] for r in rows) for k in rows[0] if k != 'index'}
    total['cycles'] += 1
    for k, val in {**frame['counters'], **frame['traffic']}.items():
        require(total[k] == val, f'{folder} counter {k}')
    return result, rows, total, frame['reference_summary_sha256']


def trace(folder):
    """独立读取 256 拍控制轨迹。采样时刻为上升沿寄存器更新前。"""
    values = [integers(line) for line in (folder / 'tb_stream.log').read_text('utf-8', errors='ignore').splitlines()
              if line.startswith('TRACE ')]
    require(len(values) == 256 and values[0]['dw'] >= 36, 'trace extent')
    for old, new in zip(values, values[1:]):
        require(new['cycle'] == old['cycle']+1 and old['packet'] == new['packet'], 'trace continuity')
        for name in ('pw', 'dw'):
            depth = old[name] + old[name+'_push'] - old[name+'_pop']
            require(depth == new[name] and 0 <= depth < 64, 'queue accounting')
        require(old['dw_pop'] == old['valid']*old['ready'], 'output handshake')
        require(old['dw'] < 36 or (not old['step'] and not old['pw_pop']), 'DW reserve')
        require(old['pw'] < 28 or not old['rd9'], 'PW reserve')
    out = HERE / (folder.name + '_trace.csv')
    with out.open('w', encoding='utf-8', newline='') as fp:
        w = csv.DictWriter(fp, fieldnames=list(values[0]))
        w.writeheader()
        w.writerows(values)
    return out.name


def main():
    sweeps, streams, rolled, refs = [], [], [], {}
    for folder in sorted(HERE.glob('*')):
        if not (folder / 'result.json').is_file():
            continue
        if folder.name.endswith(('_stream','_duplex')):
            # 直接计算核试验有意跳过 DDR、URAM 和帧调度器。约束必须同时覆盖上下游停顿。
            s, test = load(folder, 'tb_stream')
            duplex = folder.name.endswith('_duplex')
            require(s['suite'] == ('duplex' if duplex else 'stream'), 'unexpected test class')
            x = integers(test['verdict'])
            expected = (45,144584,156692)
            if duplex:
                # 保持 tx/rx 按 32 位字计数。遇到成对有效拍，分开检查低字、高字和 TLAST。
                log=(folder/'tb_stream.log').read_text('utf-8', errors='ignore').splitlines()
                totals=[integers(line) for line in log if line.startswith('V21_DUPLEX ')]
                require(len(totals)==1,'duplex marker')
                x.update(totals[0])
                first = s['profile'].startswith(('s16','w16','t16'))
                expected=(351,1731052,958996) if first else (343,1595556,827924)
                require((x['double_pkts'],x['double_beats'])==((306,401152) if first else (298,335616)), 'dual counts')
                require(0<x['double_stalls']<=x['stalled'],'dual hold coverage')
            require((x['packets'], x['tx'], x['rx']) == expected, 'stream count')
            require(x['tx'] == 2*x['pair']+x['single'], 'source handshake count')
            require(all(x[k] for k in ('pair','single','stalled','source_hold','bubbles','pw_pause','dw_pause')),
                    'stream coverage')
            require(28 <= x['pw_peak'] < 64 and 36 <= x['dw_peak'] < 64, 'FIFO capacity')
            standard = HERE / (s['profile'] + '_system')
            match = standard.is_dir()
            if match:
                base, frame = load(standard, 'frame')
                require(selected(s) == selected(base), 'stream and frame have different inputs')
                if duplex:
                    require(frame['dual_packets']==x['double_pkts'] and frame['dual_beats']==x['double_beats'],
                            'dual packet count differs from frame')
            (rolled if duplex else streams).append(dict(profile=s['profile'], match=match, folder=folder.name, trace=trace(folder), **x))
            continue
        if not folder.name.endswith(('_open','_busy')):
            continue
        profile, service = folder.name.rsplit('_', 1)
        normal = HERE / (profile + '_system')
        base, before, a, ref0 = read_frame(normal, 'standard')
        trial, after, b, ref1 = read_frame(folder, service)
        require(trial.get('profile') == profile, f'{folder} mismatched tag')
        require(selected(trial) == selected(base), f'{folder} RTL or vectors changed')
        for label, digest in (('standard', ref0), (service, ref1)):
            require(refs.setdefault(label, digest) == digest, f'{folder} reference conflict')
        for i, (x, y) in enumerate(zip(before, after)):
            for k in ('index','packets','tx','rx','read_words','write_words','AR','AW','read_beats','write_beats'):
                require(x[k] == y[k], f'{folder} event {i} changed {k}')
        sweeps.append(dict(profile=profile, service=service, folder=folder.name,
                           normal_cycles=a['cycles'], test_cycles=b['cycles'],
                           normal_stall=a['stall'], test_stall=b['stall'],
                           normal_ar_wait=a['ar_wait'], test_ar_wait=b['ar_wait'],
                           normal_w_wait=a['w_wait'], test_w_wait=b['w_wait']))
    require(sweeps or streams or rolled, 'No completed pressure tests')
    md = ['# 反压测试结果', '',
          '工作目录为工程根目录。执行 `python -B 10_Simulation/tools/pressure_report.py` 可复核每个结果、日志和已归档的对应整帧。这里记录的是 RTL 仿真。', '']
    if sweeps:
        md.extend(['## AXI 主口服务变化', '',
                   '标准序列每通道用三位伪随机数非零时尝试提供服务。busy 序列每 128 拍固定阻塞前 16 拍，其余时间单独使用一个随机位。open 序列只保留协议和队列限制。已经有效但未握手的响应在所有序列中都必须保持。换序列不改变 RTL 和测试向量。', '',
                   '| 配置 | 模式 | 标准 → 试验周期 | 周期变化 | 计算核输出阻塞 | AR 等待 | W 等待 |',
                   '|---|---|---:|---:|---:|---:|---:|'])
        for s in sweeps:
            rel = s['test_cycles']/s['normal_cycles'] - 1
            md.append(f"| [{s['profile']}]({s['folder']}/frame.log) | {s['service']} | "
                      f"{s['normal_cycles']:,} → {s['test_cycles']:,} | {rel:+.2%} | "
                      f"{s['normal_stall']:,} → {s['test_stall']:,} | "
                      f"{s['normal_ar_wait']:,} → {s['test_ar_wait']:,} | "
                      f"{s['normal_w_wait']:,} → {s['test_w_wait']:,} |")
        md.extend(['', '表中三类等待会互相重叠。地址和写数据计数只覆盖相应握手通道，不能据此计算完整的总线带宽。48 个节点的包数、输入输出字数和总线拍数逐项相等，最终 20 个输出字逐项一致。', ''])
    if streams:
        md.extend(['## 在计算核的出口主动暂停', '',
                   '将 44 个双像素分块以及分类尾包直接送入计算核，输入随机插入空拍和单双字切换。每 256 拍的前 96 拍强制暂停输出，其余时间随机接收。计算核看到阻塞时，每拍校验数据、字节使能和包尾标志保持。合计输入 144,584 字，输出 156,692 字，逐字对照 V20 冻结参考。', '',
                   '| 配置 | 总周期 | 双字 / 单字握手 | 源端等待 | 出口阻塞 | 两级 FIFO 峰值 | 限流周期 PW / DW | 同版整帧已复核 |',
                   '|---|---:|---:|---:|---:|---:|---:|---|'])
        for s in streams:
            md.append(f"| [{s['profile']}]({s['folder']}/tb_stream.log) | {s['cycles']:,} | "
                      f"{s['pair']:,} / {s['single']:,} | {s['source_hold']:,} | {s['stalled']:,} | "
                      f"{s['pw_peak']} / {s['dw_peak']} | {s['pw_pause']:,} / {s['dw_pause']:,} | "
                      f"{'是' if s['match'] else '待复核'} |")
        for s in streams:
            md.append(f"\n[{s['profile']} 逐拍轨迹]({s['trace']}) 从 DW 首次达到限流阈值开始记录 256 拍。"
                      "每行均为寄存器更新前的状态。下一行深度应等于本行深度加 push 减 pop。"
                      "出口仅在 valid 与 ready 同时有效时出队。达到限流阈值后，流水线中已有的数据仍可能继续到达。")
        md.extend(['', '两级 FIFO 深度各 64。达到 28 和 36 项时需要给流水线中尚未到达的数据预留位置。报告要求两级都出现限流，同时保证最大占用低于容量。此试验只验证计算核接口，不能代替整帧 AXI 或板测。'])
    if rolled:
        md.extend(['','## 双字出口的反压与保持','',
                   '在同样的随机停顿下检查 32 位低字、32 位高字、单双字标志、包尾和字节使能。'
                   '每次双字握手都顺序比对两个冻结参考字。'
                   'D16 和 F16 组合独立 PW、融合 PW→DW 和分类器。S16 和 W16 额外执行 8 个已填充边框的独立 DW 包。'
                   '表中的“受阻拍”统计双字有效但下游暂停的时钟周期数，不能当作被丢弃的数据拍。','',
                   '| 工程 | 包数 | 总输入字 / 输出字 | 双字包 | 双字成功握手 | 双字受阻拍 | PW / DW 峰值 | 逐拍轨迹 |',
                   '|---|---:|---:|---:|---:|---:|---:|---|'])
        for r in rolled:
            md.append(f"| [{r['profile']}]({r['folder']}/tb_stream.log) | {r['packets']} | "
                      f"{r['tx']:,} / {r['rx']:,} | {r['double_pkts']} | {r['double_beats']:,} | "
                      f"{r['double_stalls']:,} | {r['pw_peak']} / {r['dw_peak']} | [CSV]({r['trace']}) |")
        md.extend(['','对双字试验额外复核了双字包数与握手次数。'
                   '同版整帧存在时，两项必须和经过帧调度器的仿真相等。'
                   '最终 80 字节输出仍需逐项复核，不能仅根据握手次数判定数学正确性。'])
    (HERE / 'PRESSURE.md').write_text('\n'.join(md)+'\n', 'utf-8')
    (HERE / 'pressure.json').write_text(json.dumps(dict(axi=sweeps, core=streams, duplex=rolled), indent=2)+'\n', 'utf-8')
    print('PASS V21_PRESSURE', len(sweeps), 'AXI', len(streams), 'stream', len(rolled),'duplex')


if __name__ == '__main__':
    main()
