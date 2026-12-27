"""Produce the W16 architecture note from checked static geometry, XSim logs and release cards."""
import argparse
import csv
from hashlib import sha256
import json
from pathlib import Path

from check_quad import ROOT, STATS, audit
from audit_rom import require

HERE = Path(__file__).resolve().parent
SIM = ROOT.parent/'10_Simulation'/'results'
IMPL = ROOT.parent/'09_Vivado_Project'
OUTPUT = ROOT/'docs'/'V21_四字激活装载.md'
ORDER = ['w16_125','w16_150','w16_166']


def read(p):
    return json.loads(p.read_bytes())


def rows(p):
    with p.open(encoding='utf-8-sig', newline='') as f:
        return list(csv.DictReader(f))


def digest(p):
    return sha256(p.read_bytes()).hexdigest()


def validated(tag, suffix):
    p = SIM/(tag+'_'+suffix)
    if not p.exists():
        return None
    obj = read(p/'result.json')
    require(obj['passed'] and obj['profile']==tag, str(p)+' mismatch')
    for k,t in obj['tests'].items():
        require(t['log_sha256']==digest(p/(k+'.log')), str(p)+' log '+k)
    if 'frame' not in obj['tests']:
        return obj, []
    f = obj['tests']['frame']
    require(digest(p/'node_deltas.csv')==f['node_deltas_sha256'], 'node digest')
    require(f['matched_score_and_index_words']==20 and f['node_count']==48, 'score checks')
    if tag.startswith('w16'):
        require((f['quad_packets'],f['quad_beats'],f['quad_words'])==(53,235136,940544),'ACT width')
        require((f['dual_packets'],f['dual_beats'])==(306,401152),'dual writes')
    return obj,rows(p/'node_deltas.csv')


def note():
    require(audit()==read(STATS), 'ROM or shape check out of date')
    intro = (HERE/'wide.md.in').read_text('utf-8').rstrip()
    lines = [intro,'', '## 6. 实际执行记录', '']
    units=[]
    for tag in ORDER:
        for kind in ('uram','units','faults','duplex'):
            found=validated(tag,kind)
            if not found:
                continue
            for name,test in found[0]['tests'].items():
                link = f'../../10_Simulation/results/{tag}_{kind}/{name}.log'
                units.append(f"- [{tag} · {name}]({link})  "+chr(96)+test['verdict']+chr(96))
    if units:
        lines += ['### 模块与异常检查','', *units, '']
    reference = validated('s16_150','system')
    require(reference, 'S16_150 verification required')
    before = reference[0]['tests']['frame']['counters']['cycles']
    frames=[]
    paths=[]
    for tag in ORDER:
        for mode in ('system','open','busy'):
            found=validated(tag,mode)
            if not found:
                continue
            q, records = found
            frame = q['tests']['frame']
            counts = frame['counters']
            require(q['service']==('standard' if mode=='system' else mode), 'wrong service')
            for a,b in zip(reference[1],records):
                for k in ('index','packets','tx','rx','read_words','write_words'):
                    require(a[k]==b[k],tag+' '+k+' index '+a['index'])
            link = f'../../10_Simulation/results/{tag}_{mode}/frame.log'
            frames.append(f"| [{tag} · {q['service']}]({link}) | {counts['cycles']:,} | {counts['run']:,} | "
                          f"{counts['stall']:,} | {counts['read_words']:,} / {counts['write_words']:,} | "
                          f"{frame['quad_beats']:,} |")
            if mode!='system':
                continue
            require(reference[0]['tests']['frame']['reference_summary_sha256']==frame['reference_summary_sha256'], 'wrong reference')
            a = int(reference[1][6]['cycles'])
            b = int(records[6]['cycles'])
            delta = before-counts['cycles']
            paths.append(f"**{tag}** 相对 s16_150，标准激励的整帧周期由 {before:,} 变成 {counts['cycles']:,}，"
                         f"节省 {delta:,} 拍，即 {delta/before:.2%}。"
                         f"第 6 号节点 op008 从 {a:,} 拍变为 {b:,} 拍，节省 {a-b:,} 拍。"
                         f"整帧周期差与纯 ACT 下界变化相差 {delta-235136:+,} 拍。")
    if frames:
        lines += ['### 单张冻结向量的完整推理','',
                  '| XSim 快照与服务条件 | 整帧拍数 | 核运行 | 阻塞 | DDR 读 / 写字数 | 四字握手次数 |',
                  '|---|---:|---:|---:|---:|---:|',*frames,'',
                  '以上每个快照逐项检查 1,961,051 个核输入字、1,162,004 个核输出字、387 个包边界和最终 80 字节。'
                  '每行与 s16_150 的 48 个节点逐个核对输入量、输出量、DDR 有效读写字数及包数。'
                  '不同 AXI 响应节奏可能改变耗时。表内数字没有按目标频率换算成实板速度。','']
        for paragraph in paths:
            lines += [paragraph,'']
    if not units and not frames:
        lines += ['当前有 ROM 布局和分区地址检查。此处只计入与快照一致、已保存日志的仿真。','']
    approved={r['name']:r for r in rows(IMPL/'RELEASES.csv')}
    released=[]
    for tag in ORDER:
        if tag not in approved:
            continue
        r=approved[tag]
        c=read(IMPL/'builds'/tag/'offline_card.json')
        frame=validated(tag,'system')[0]['tests']['frame']
        require(c['sha256']['v21.bit.bin']==r['sha256_bin'],'handoff digest')
        require(int(r['simulation_cycles'])==frame['counters']['cycles'],'release counter')
        released.append(f"| [{tag}](../../09_Vivado_Project/builds/{tag}/reports/implemented_timing.rpt) | "
                        f"{r['id']} | {float(r['wns_ns']):+.3f} / {float(r['whs_ns']):+.3f} | "
                        f"{int(r['lut']):,} / {int(r['ff']):,} | {r['bram']} / {r['uram']} / {r['dsp']} |")
    lines += ['### 硬件交付','']
    if released:
        lines += ['| 发布表记录 | 标识 | WNS / WHS ns | LUT / FF | BRAM / URAM / DSP |',
                  '|---|---:|---:|---:|---:|',*released,'',
                  '本表对应静态检查、物理实现及仿真的交集。全量板测见[优化复核](V21_优化逐项复核.md)。','']
    else:
        lines += ['当前没有 W16 工程进入离线放行表。请勿把 RTL 快照当作已经验证的固件。','']
    lines += ['在交付根目录执行 '+chr(96)+'python -B .\\08_V21_RTL\\tools\\explain_wide.py --check'+chr(96)
              +' 可核对本页。新增记录后去掉 --check 重建。','']
    return '\n'.join(lines)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--check',action='store_true')
    args=parser.parse_args()
    report=note()
    if args.check:
        require(OUTPUT.read_text('utf-8')==report, 'stale W16 evidence')
    else:
        OUTPUT.write_bytes(report.encode('utf-8'))
    print('PASS W16_EVIDENCE',len(report),'characters')


if __name__=='__main__':
    main()
