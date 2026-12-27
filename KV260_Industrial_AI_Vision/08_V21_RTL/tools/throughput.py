"""Separate measured throughput, MAC accounting, memory traffic and schedule lower bounds."""
from argparse import ArgumentParser
from decimal import Decimal
from io import StringIO
from math import isclose
from pathlib import Path
import csv
import json

from dot_occupancy import ROOT,RTL,SIM,read_rows
from size_array import require

ANALYSIS=RTL/'analysis'
IMPL=ROOT/'09_Vivado_Project'


def load(f):
    return json.loads(f.read_bytes())


def collect():
    facts=load(ANALYSIS/'workload.json')
    nominal=sum(int(r['mac']) for r in read_rows(ANALYSIS/'layers.csv'))
    pw=facts['sections']['PW']['mac']
    matrix=facts['pw_matrix_mac_with_tile_overlap']
    require(nominal==facts['nominal_mac']==391200512 and matrix==pw+facts['pw_extra_mac'],'graph MAC count')
    release={r['name']:r for r in read_rows(IMPL/'RELEASES.csv')}
    dots={r['tag']:r for r in read_rows(ANALYSIS/'dot_summary.csv')}
    mapped=load(IMPL/'DSP_MAP.json')
    measured=read_rows(ANALYSIS/'optimization_board.csv')
    trials=read_rows(ANALYSIS/'optimization_line.csv')
    out=[]
    for r in measured:
        tag,run=r['tag'],r['run']
        p=release[tag]
        require(r['bit_sha256']==p['sha256_bin'],tag+' configuration')
        require((int(r['checked_scores']),int(r['correct']),int(r['images']))==(33440,1583,1760),tag+' validation')
        l=next((s for s in trials if s['tag']==tag and s['run']==run and s['mode']=='lead5'),None)
        if l:
            require(int(l['frames'])*19==int(l['exact']) and float(l['lead_ms'])==5,tag+' line validation')
        pl=float(r['pl_ms'])
        full=float(r['e2e_ms'])
        rate=float(r['double_fps'])
        board=float(r['mean_board_cycles'])
        mhz=float(r['mhz'])
        require(isclose(board,pl*mhz*1000,rel_tol=1e-5) and pl<full and rate>0,tag+' timing')
        b=load(SIM/(tag+'_system')/'result.json')['tests']['frame']['counters']
        nbytes=(b['read_words']+b['write_words'])*4
        require(nbytes==int(p['effective_ddr_bytes']) and b['cycles']==int(p['simulation_cycles']),tag+' traffic')
        d=dots[tag]
        issue=int(d['issue_floor'])
        lower=sum(int(d[k]) for k in ['issue_floor','cfg_floor','act_floor','emit_extra','matrix_extra'])
        require(lower==int(d['full_floor']) and lower<=int(d['cycles'])<=b['cycles'],tag+' floor')
        require(int(d['dot_mac'])==matrix and int(d['banks'])==mapped[tag]['bank_count'],tag+' dot shape')
        lanes=mapped[tag]['bank_int8_products_per_active_cycle']
        require(lanes==32*int(d['banks']) and matrix<=lanes*issue,tag+' issue rate')
        # GMAC/s 按每秒十亿次架构无关的有效乘加计数。单次 PL 周期均值与双槽墙钟分别计算。
        row=dict(tag=tag,run=run,nominal_mhz=mhz,mean_board_cycles=board,pl_ms=pl,single_ms=full,
                 nominal_mac_per_cycle=nominal/board,pl_gmac_s=nominal/(pl*1e6),
                 batch_fps=rate,batch_gmac_s=nominal*rate/1e9,ddr_B=nbytes,batch_logical_MB_s=nbytes*rate/1e6,
                 line_frames=(int(l['frames']) if l else ''),line_fps=(float(l['wall_fps']) if l else ''),
                 line_ms=(float(l['response_ms']) if l else ''),pw_lanes=lanes,pw_issue_floor=issue,
                 pw_total_floor=lower,pw_measured_xsim_cycles=int(d['cycles']),
                 pw_issue_fill=matrix/(lanes*issue),pw_effective_fill=matrix/(lanes*int(d['cycles'])))
        require(isclose(row['pw_effective_fill'],float(d['packed_product_ratio']),abs_tol=1e-7),tag+' efficiency')
        out.append(row)
    require(out and len({r['tag'] for r in out})==len(out),'missing or duplicated measured builds')
    return out,nominal,matrix


def document(rows,mac,matrix):
    r=max(rows,key=lambda row:row['batch_fps'])
    top=r['tag']
    mhz=r['nominal_mhz']
    lanes=r['pw_lanes']
    measured_bytes=r['ddr_B']
    # 以下仅对已测工程中的固定分块和单计算核时序进行推导。
    lines=['# V21 的吞吐、乘加和频率预算','',
           '[逐版本数据](../analysis/throughput.csv) · [全量板测核验](V21_优化逐项复核.md) · [点积下界](V21_点积瓶颈.md) · [片上存储](../../09_Vivado_Project/MEMORY_MAP.md)','',
           '## 1. 先看实板','',
           f"下表收录的同机双槽整批返回试验中，{top} 的吞吐最高，取值 {r['batch_fps']:.2f} 张/秒。"
           f"该版 1,760 张单请求计时的 PL 均值 {r['pl_ms']:.4f} ms，单请求耗时均值 {r['single_ms']:.4f} ms。"
           '这些口径分开报告，不能从整批输出速率直接得到一张图片的响应时间。'
           '全部 33,440 个整数分类分数均匹配参考，分类正确 1,583 张。','',
           '| 位流 | PL 均值 ms | 单请求均值 ms | 双槽整批 张/秒 | 逐帧 lead5 张/秒 | 逐帧响应均值 ms |',
           '|---|---:|---:|---:|---:|---:|']
    for x in rows:
        a=f"{x['line_fps']:.2f}" if x['line_frames'] else '—'
        t=f"{x['line_ms']:.2f}" if x['line_frames'] else '—'
        lines += [f"| [{x['tag']}](../../09_Vivado_Project/builds/{x['tag']}/offline_card.json) | "
                  f"{x['pl_ms']:.4f} | {x['single_ms']:.4f} | {x['batch_fps']:.2f} | {a} | {t} |"]
    lines += ['', '单请求按全测试集测量。双槽整批和逐帧为各自独立的连续输入试验。'
              '逐帧只选同一个板测批号中提前 5 ms 准备下一张的策略，具体张数见 CSV。缺测标为横线。'
              '以上范围不含摄像头采集、网络往返或浏览器刷新。','',
              '## 2. 跨硬件比较前统一乘加口径','',
              '用各层输出像素数、输出通道、卷积核尺寸和每组输入通道数计算卷积 MAC。'
              'Gemm 单独计入。残差、池化、重量化、拷贝和等待会耗时，但没有折算成卷积 MAC。'
              '规则见[层表](../analysis/layers.csv)和[工作量汇总](../analysis/workload.json)。','',
              '~~~text','14,155,776 (首层) + 27,058,176 (DW) + 349,962,240 (PW) + 24,320 (Gemm)',
              f"= {mac:,} MAC/帧",'~~~','',
              '| 位流 | 名义 MAC / PL 拍 | PL GMAC/s | 双槽整批 GMAC/s | 每帧 DDR 有效 B | 双槽有效 MB/s |',
              '|---|---:|---:|---:|---:|---:|']
    for x in rows:
        lines += [f"| {x['tag']} | {x['nominal_mac_per_cycle']:.2f} | {x['pl_gmac_s']:.2f} | "
                  f"{x['batch_gmac_s']:.2f} | {x['ddr_B']:,} | {x['batch_logical_MB_s']:.2f} |"]
    lines += ['', f"以 {top} 为例。PL 列按 {mac:,} ÷ {r['pl_ms']:.6f} ms ÷ 10⁶ 计算。双槽列直接乘实测吞吐后除以 10⁹。"
              f"DDR 列将固定计划的 {measured_bytes:,} B 乘双槽张数/秒并除以 10⁶。"
              '输出和输入、常数只统计有效字节，没有计入突发拍中未请求的邻字、刷新开销或其他主设备。此值不能用作 DRAM 物理带宽测量。','',
              '若按 1 MAC 算一次乘和一次加，将 GMAC/s 数值乘 2 才是同口径 GOP/s。'
              '不同拓扑、输入尺寸、稀疏度和运行范围的数字不能直接比较。','',
              '## 3. Bank 使用率为何有两种结果','',
              f"计算包包含的实际 PW 矩阵工作量为 {matrix:,} MAC，比分层公式多出 786,432 次分块交叠乘加。"
              '每个分区每拍最多产生 32 个点积乘积。下表的发射利用率只衡量输入通道能否填满分区。'
              '节点利用率另计激活装载、权重等待、窗口推进、输出限流和排空。分母来自包含 PW 的 34 个节点的 XSim 实际周期。','',
              '| 配置 | 理想点积乘积 / 拍 | 发射下界 | 发射利用率 | 包执行下界 | 节点仿真周期 | 节点利用率 |',
              '|---|---:|---:|---:|---:|---:|---:|']
    for x in rows:
        lines += [f"| {x['tag']} | {x['pw_lanes']} | {x['pw_issue_floor']:,} | {x['pw_issue_fill']:.2%} | "
                  f"{x['pw_total_floor']:,} | {x['pw_measured_xsim_cycles']:,} | {x['pw_effective_fill']:.2%} |"]
    lines += ['', f"{top} 的发射利用率为 {matrix:,} ÷ ({lanes} × {r['pw_issue_floor']:,})。"
              f"节点利用率则为 {matrix:,} ÷ ({lanes} × {r['pw_measured_xsim_cycles']:,})。"
              '这两个比例只适用于点积阵列。全设计 DSP 还承担首层、深度卷积和重量化等工作。','',
              '## 4. 检查目标帧率是否落在现有调度预算内','',
              f"选 {top} 的名义 {mhz:g} MHz 档。单个计算核一次只运行一帧，双槽用于重叠 ARM 准备和 PL 计算。"
              '下表为目标反推。预算取整到可用整拍，余量按全量单请求的 PL 平均拍数计算。'
              '余量为正仍要满足输入准备、缓冲、调用、服务抖动和逐帧响应要求。','',
              '| 假定目标 张/秒 | 单帧可用 PL 拍数 | 对比实板平均 PL 拍数的余量 | 目标名义 GMAC/s |',
              '|---:|---:|---:|---:|']
    for goal in (30,60,75,90,120,1160):
        budget=int(Decimal(str(mhz))*1000000/goal)
        lines += [f"| {goal:,} | {budget:,} | {budget-r['mean_board_cycles']:+,.0f} | {mac*goal/1e9:.2f} |"]
    lines += ['', f"在这个固定计划中，单看 PW 发射就需要至少 {r['pw_issue_floor']:,} 拍。"
              f"在 {mhz:g} MHz 下，1,160 张/秒只有 {int(mhz*1e6/1160):,} 拍。"
              '即使完全隐藏装载和其他层的开销，这一版仍无法达到该目标。'
              '这个判断只针对本项目固定网络、分块方式和单核实现，不适用于其他网络或多核系统。','',
              '在 08_V21_RTL 目录执行 python -B tools/throughput.py --check 可用随附的发布摘要和仿真结果复算。'
              '加入新板测后，先更新逐项复核和点积表，再运行不带 --check 的命令。','']
    return '\n'.join(lines)


def main():
    ap=ArgumentParser(description=__doc__)
    ap.add_argument('--check',action='store_true')
    args=ap.parse_args()
    values,mac,matrix=collect()
    s=StringIO(newline='')
    writer=csv.DictWriter(s,fieldnames=list(values[0]),lineterminator='\n')
    writer.writeheader()
    writer.writerows(values)
    for path,body in [(ANALYSIS/'throughput.csv',s.getvalue()),(RTL/'docs'/'V21_吞吐与计算上限.md',document(values,mac,matrix))]:
        if args.check:
            require(path.read_bytes()==body.encode('utf-8'),'stale '+path.name)
        else:
            path.write_bytes(body.encode('utf-8'))
    print('PASS V21_THROUGHPUT',len(values),'profiles',mac,'nominal MAC')


if __name__=='__main__':
    main()
