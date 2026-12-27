"""Refresh the evidence sections of V21 dual-write and first-DW notes from frozen artifacts."""
from pathlib import Path
from contextlib import redirect_stdout
from io import StringIO
import argparse
import csv
import hashlib
import json
import sys

rtl = Path(__file__).resolve().parents[1]
sim, vp = rtl.parent / '10_Simulation', rtl.parent / '09_Vivado_Project'
split = '<!-- V21 AUTO EVIDENCE -->'


def dual_write():
    counts = json.loads((rtl/'analysis'/'double_write.json').read_bytes())['totals']
    assert counts['double_commands'] == 10080 and counts['double_beats'] == 335616
    print('- [独立布局检查](../analysis/double_write.json) 已通过。逐条复核 10,080 个双字子命令，共 335,616 次双字握手。')
    print()
    for folder,tag in (('d16_150_scatter','tb_scatter'),('d16_150_duplex','tb_stream'),('d16_150_system','frame'),
                       ('d16_150_uram','tb_uram'),('d16_150_units','tb_inputs'),('d16_150_busy','frame')):
        r=sim/'results'/folder
        if not r.is_dir():continue
        q=json.loads((r/'result.json').read_bytes())
        t=q['tests'][tag]
        assert q['profile']=='d16_150' and q['passed'] and hashlib.sha256((r/(tag+'.log')).read_bytes()).hexdigest()==t['log_sha256']
        verdict=t['verdict']
        print('- ['+folder+'](../../10_Simulation/results/'+folder+'/'+tag+'.log) 已通过。')
        print()
        print('    '+chr(96)*3+'text')
        print('    '+verdict)
        print('    '+chr(96)*3)
        print()


def first_dw():
    audit=json.loads((vp/'ROUTE_AUDIT.json').read_bytes())
    releases={r['name']:r for r in csv.DictReader((vp/'RELEASES.csv').open(encoding='utf-8-sig'))}
    print("## 对照数据")
    print()
    print("### 1. 先看实际布线")
    print()
    print("从每版实现后的第一条建立时间路径提取。寄存器的增加、合并和布局会随工程变化，下表只比较报告中的事实。")
    print()
    print('| 工程 | WNS ns | 数据路径 ns | 逻辑 ns | 布线 ns | 布线占比 |')
    print('|---|---:|---:|---:|---:|---:|')
    pin=[]
    for tag in ('b16_125','p16_125','m16_150','k16_150','a16_150','d16_150','f16_150','s16_125','s16_150','s16_166'):
        if tag not in audit:continue
        p=audit[tag]['path'];q=releases[tag]
        assert abs(p['logic_ns']+p['route_ns']-p['path_ns'])<.002,tag
        print(f"| [{tag}](../../09_Vivado_Project/builds/{tag}/reports/top_paths.rpt) | {float(q['wns_ns']):+.3f} | {p['path_ns']:.3f} | {p['logic_ns']:.3f} | {p['route_ns']:.3f} | {p['route_ns']/p['path_ns']:.1%} |")
        z=chr(96)
        pin.append(f"- **{tag}**  {z}{p['src']}{z} → {z}{p['dst']}{z}")
    print()
    print('\n'.join(pin))
    print()
    print("首路径换了位置只能说明检查的最差路径已变化。不同频率档的周期预算不同，不能将 WNS 的差直接当作优化幅度。")
    print()
    print("### 2. 再比较同一单帧的逐节点计数")
    print()
    print('| 工程 | 首个 DW 周期 | 整帧周期 | 其中输出受阻 | 双字包 | 双字拍 |')
    print('|---|---:|---:|---:|---:|---:|')
    frames={}
    for tag in ['d16_150','f16_150','s16_125','s16_150','s16_166']:
        folder=sim/'results'/(tag+'_system')
        if not folder.is_dir():continue
        q=json.loads((folder/'result.json').read_bytes());frame=q['tests']['frame']
        assert q['passed'] and q['profile']==tag and frame['matched_score_and_index_words']==20
        for k,v in [('frame.log','log_sha256'),('node_deltas.csv','node_deltas_sha256')]:
            assert hashlib.sha256((folder/k).read_bytes()).hexdigest()==frame[v]
        n=list(csv.DictReader((folder/'node_deltas.csv').open(encoding='utf-8-sig')))
        assert n[1]['index']=='1' and n[1]['packets']=='8' and n[1]['rx']=='131072'
        u=frame['counters']; frames[tag]=(int(n[1]['cycles']),u['cycles'],frame['node_deltas_sha256'])
        print(f"| [{tag}](../../10_Simulation/results/{tag}_system/node_deltas.csv) | {int(n[1]['cycles']):,} | {u['cycles']:,} | {u['stall']:,} | {frame['dual_packets']:,} | {frame['dual_beats']:,} |")
    if 'f16_150' in frames:
        assert frames['d16_150']==frames['f16_150']
        print()
        print("D16 与 F16 这两个快照的 48 个节点统计文件 SHA-256 完全相同。加速首个 DW 前，两版的每个节点都以相同的节奏完成。")
    if 's16_150' in frames:
        for tag in ('s16_125','s16_166'):
            if tag in frames:
                assert frames[tag]==frames['s16_150'],tag
                print()
                print(f"{tag} 和 s16_150 的 48 个节点周期与流量统计完全一致。变更 PL 时钟不改变 XSim 的每帧拍数，实板所需时间仍由板端测量。")
        a,b=frames['d16_150'],frames['s16_150']
        print()
        print(f"S16 相对 D16 的独立 DW 节省了 {a[0]-b[0]:,} 拍，约 {(1-b[0]/a[0]):.2%}。整帧节省 {a[1]-b[1]:,} 拍，约 {(1-b[1]/a[1]):.2%}。其余节点合计变化 {b[1]-a[1]-b[0]+a[0]:+,} 拍，协议激励相同但总线握手时刻可能不同。")
    units=[]
    for suffix,bench in [('units','tb_inputs'),('units','tb_ports'),('residual','tb_residual'),('duplex','tb_stream'),('busy','frame'),('open','frame'),('faults','read_error'),('faults','write_error')]:
        folder=sim/'results'/('s16_150_'+suffix)
        if not folder.is_dir():continue
        q=json.loads((folder/'result.json').read_bytes());test=q['tests'][bench]
        assert q['passed'] and q['profile']=='s16_150' and hashlib.sha256((folder/(bench+'.log')).read_bytes()).hexdigest()==test['log_sha256']
        units.append((suffix,bench,test['verdict']))
    if units:
        print()
        print("### 3. 独立端口与反压测试")
        print()
        print("端口测试使用由逻辑字地址决定的合成输入，整帧和双字核压力测试则使用内部冻结向量。")
        print()
        for suffix,bench,label in units:
            print(f"- [{suffix} · {bench}](../../10_Simulation/results/s16_150_{suffix}/{bench}.log)  " + chr(96)+label+chr(96))
        print()
        if any(bench=='tb_ports' for _,bench,_ in units):
            print("[测试台](../../10_Simulation/tb/tb_ports.sv) 先写满 32,768 个物理位置，再用单字覆盖交错地址。相邻双读覆盖每一对位置，残差双读遍历第一地址的全部分区，并让第二地址的低三位与第一地址异或 4。读口切换会插入单字请求和空闲拍。")


def main():
    if not __debug__:
        raise RuntimeError('Run without -O so that all integrity checks remain enabled.')
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--check', action='store_true', help='Validate the evidence sections without writing.')
    opt = ap.parse_args()
    reports = {}
    for name, render in [('V21_从双像素到双写回.md', dual_write), ('V21_控制扇出与首个深度卷积.md', first_dw)]:
        p = rtl / 'docs' / name
        existing = p.read_text('utf-8')
        assert existing.count(split) == 1, str(p)
        section = StringIO()
        with redirect_stdout(section):
            render()
        reports[p] = existing.split(split)[0].rstrip()+'\n\n'+split+'\n\n'+section.getvalue().strip()+'\n'
        if opt.check and existing != reports[p]:
            raise ValueError('Outdated evidence ' + str(p))
    if not opt.check:
        for p, report in reports.items():
            p.write_bytes(report.encode('utf-8'))
    print('PASS V21_MECHANISM_NOTES', len(reports), 'notes')


if __name__ == '__main__':
    main()
