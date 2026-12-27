"""Check the shipped Vivado power estimates against the actual routed reports.

No sampled input activity or rail telemetry is used. Do not use these rows
to claim energy per frame, temperature, supply margin or fan requirements.
"""
import argparse
import csv
from hashlib import sha256
import json
from pathlib import Path
import re

ROOT = Path(__file__).resolve().parent.parent
ORDER = 'c100 diag100 h100 hdiag100 h125 u1344 u1344_125 b8_125 b16_125 p16_125 m16_150 k16_150 a16_150 d16_150 f16_150 s16_150 w16_150 s16_166 w16_166'.split()


def require(truth, name):
    if not truth:
        raise ValueError(name)


def rows(text):
    return [[col.strip() for col in line.split('|')[1:-1]]
            for line in text.splitlines() if line.startswith('|') and line.endswith('|')]


def section(text, name):
    require(text.count('\n'+name+'\n---')==1, name)
    return text.split('\n'+name+'\n---')[1].split('\n\n\n')[0]


def lookup(table, key, n=1):
    choices = [row[n] for row in table if row[0]==key]
    require(len(choices)==1, (key,choices))
    return choices[0]


def power_mw(text):
    require(re.fullmatch(r'\d+\.\d\d\d', text), 'expected power estimate in W: '+text)
    return int(text.replace('.',''))


def parse(r):
    tag = r['name']
    p = ROOT / 'builds' / tag / 'reports'
    report = p / 'power_vectorless.rpt'
    text = report.read_text('utf-8')
    require('Vivado v.2024.2' in text and 'xck26-sfvc784-2LV-c' in text, tag)
    require(re.search(r'Design State\s*:\s*routed',text), tag+' implementation')
    summary = rows(section(text,'1. Summary'))
    confidence = rows(section(text,'1.3 Confidence Level'))
    env = rows(section(text,'2.1 Environment'))
    parts = rows(section(text,'1.1 On-Chip Components'))
    hier = rows(section(text,'3.1 By Hierarchy'))
    util = rows((p/'implemented_utilization.rpt').read_text('utf-8'))
    warnings = sorted(set(re.findall(r'WARNING: \[Power ([0-9-]+)\]',(p/'build.log').read_text('utf-8',errors='replace'))))
    device = int(lookup(util,'MMCM'))
    clock = int(r['accelerator_hz'])
    require((device==1)==(clock!=int(r['ps_input_hz'])),tag+' MMCM and input clock')
    require(lookup(summary,'Simulation Activity File')=='---', tag+' power activity')
    require(lookup(summary,'Confidence Level')==r['power_confidence']=='Medium', tag+' confidence')
    require(lookup(confidence,'Internal nodes activity',2)=='User specified less than 25% of internal nodes',tag+' node activity')
    require(lookup(env,'Ambient Temp (C)')=='25.0' and lookup(env,'Airflow (LFM)')=='250',tag+' environment')
    require(lookup(env,'Heat Sink').startswith('medium') and lookup(env,'Board Selection').startswith('medium'),tag+' board')
    for name, key in [('Block RAM','bram'),('URAM','uram'),('DSPs','dsp')]:
        if name=='URAM' and float(r[key])==0:
            continue
        require(float(lookup(parts,name,2))==float(r[key]),tag+' '+name)
    chip = power_mw(lookup(summary,'Total On-Chip Power (W)'))
    static = power_mw(lookup(summary,'Device Static (W)'))
    dyn = power_mw(lookup(summary,'Dynamic (W)'))
    require(chip==round(float(r['vectorless_w'])*1000)==power_mw(lookup(parts,'Total')),tag+' total')
    require(abs(dyn+static-chip)<=1,tag+' rounding')
    require(dyn==power_mw(lookup(hier,'kv260_mobilenet_v21_top')),tag+' top')
    keys = ['Clocks','CLB Logic','Signals','Block RAM','URAM','DSPs','MMCM','PS8']
    cells = {key:power_mw(lookup(parts,key)) for key in keys if any(row[0]==key for row in parts)}
    require(abs(sum(cells.values())-dyn)<=len(cells)//2+1,tag+' breakdown')
    blocks = {k:power_mw(lookup(hier,k)) for k in ('ps','accel_clk','ctrl_xbar','hp_xbar','v21_cnn')
              if any(x[0]==k for x in hier)}
    require(abs(sum(blocks.values())-dyn)<=len(blocks)//2+1,tag+' hierarchy')
    return {'profile':tag, 'id':r['id'],'hwh_hz':clock, 'power_report_sha256':sha256(report.read_bytes()).hexdigest(),
            'confidence':r['power_confidence'], 'activity_file':None, 'environment':dict(env),
            'internal_activity':lookup(confidence,'Internal nodes activity',2),'warnings':warnings,
            'chip_mw':chip, 'static_mw':static, 'dynamic_mw':dyn, 'pl_dynamic_approx_mw':dyn-cells['PS8'],
            'component_mw':cells,'hierarchy_mw':blocks, 'mmcm_instantiated':device}


def table(records):
    lines = ['# V21 各版布线后功耗估算','',
             '**仅用于设计排查。** 以下是 Vivado 2024.2 对 K26 芯片的无活动向量估算，未接入板卡电源测量或真实推理翻转率。'
             '不要据此宣称整板功耗、节能比例、每帧能耗或散热余量。','',
             '## 1. 从左到右读一行','',
             '下表统一用 mW。总计约等于静态加动态。PL 动态估算取动态减去 PS8 组件。'
             '计算核列取层次表中的 v21_cnn，已计入 PL，不能再次相加。'
             '各行数字从工具打印的三位小数直接换算，各部分相加可能有几个 mW 的舍入误差。','',
             '| 版号及原始功耗报告 | 总计 | 静态 | 动态 | PS8 | PL 动态估算 | 其中计算核 | 置信度 |',
             '|---|---:|---:|---:|---:|---:|---:|---|']
    for r in records:
        name = r['profile']
        link = f'[{name}](builds/{name}/reports/power_vectorless.rpt)'
        lines.append(f"| {link} | {r['chip_mw']} | {r['static_mw']} | {r['dynamic_mw']} | "
                     f"{r['component_mw']['PS8']} | {r['pl_dynamic_approx_mw']} | {r['hierarchy_mw']['v21_cnn']} | {r['confidence']} |")
    lines += ['', '## 2. PL 动态估算的组成','',
              '表中各组件取自报告第 1.1 节。空白项用「—」表示，表示报告未列该组件。最后一列取自实际布线后的资源表。','',
              '| 版号及布线后资源表 | 时钟 | CLB 逻辑 | 信号 | BRAM | URAM | DSP | MMCM | MMCM 实例数 |',
              '|---|---:|---:|---:|---:|---:|---:|---:|---:|']
    for r in records:
        name = r['profile']
        link = f'[{name}](builds/{name}/reports/implemented_utilization.rpt)'
        fields = ' | '.join(str(r['component_mw'].get(k,'—')) for k in
                            ('Clocks','CLB Logic','Signals','Block RAM','URAM','DSPs','MMCM'))
        lines.append(f"| {link} | {fields} | {r['mmcm_instantiated']} |")
    uncounted = [r['profile'] for r in records if r['mmcm_instantiated'] and r['component_mw'].get('MMCM',0)==0]
    if uncounted:
        lines += ['', '在 '+ '、'.join(uncounted)+' 中，资源表明确列出 1 个 MMCM，但功耗表该行仅为 0.000 W。'
                  '因此不能用这几行推断提高时钟就能省掉时钟电路功耗。'
                  '确认实际时钟结构和倍分频参数请查看[时钟证据](CLOCK_AUDIT.md)。']
    lines += ['', '## 3. 估算条件和不确定性','',
              '- 所有报告均在布线后生成。工具环境假定气温 25 ℃、风速 250 LFM、中型散热器、中型板卡。未在现场核定这些参数。',
              '- 所有报告都未导入 SAIF 等活动文件。内部网络活动的用户指定比例低于 25%，工具给出的整份报告置信度为 Medium。']
    reset_warnings = [r['profile'] for r in records if '33-332' in r['warnings']]
    if reset_warnings:
        ex = reset_warnings[0]
        lines.append(f'- {len(reset_warnings)} 个版本的[构建日志示例](builds/{ex}/reports/build.log)出现 Power 33-332。'
                     '工具认为高扇出复位信号可能长时间有效，导致翻转率与实际运行差异较大。每版告警号见 [JSON](POWER_AUDIT.json)。')
    lines += ['- 下一步可用稳定推理区间的活动文件复查翻转率，排除上电和复位阶段。'
              '板级能耗实测需在同一供电测点记录空闲与连续推理功率、温度、采样间隔、持续时长及成功帧数，再按时间积分。','',
              '在 09_Vivado_Project 目录执行以下命令复核。脚本按原始报告、资源表和[放行清单](RELEASES.csv)交叉检查，输出每版报告的 SHA-256。'
              '新增放行记录后，去掉 --check 重建两份汇总表。','',
              '~~~powershell','python -B scripts\\power_audit.py --check','~~~','']
    return '\n'.join(lines)


def main():
    opt = argparse.ArgumentParser(description=__doc__)
    opt.add_argument('--check',action='store_true')
    args = opt.parse_args()
    with (ROOT/'RELEASES.csv').open(encoding='utf-8-sig', newline='') as f:
        rows = list(csv.DictReader(f))
    require(len(rows)>0 and len({r['name'] for r in rows})==len(rows),'profile names')
    rows.sort(key=lambda r:(ORDER.index(r['name']) if r['name'] in ORDER else len(ORDER),r['name']))
    records=[parse(r) for r in rows]
    for dest,data in [('POWER_AUDIT.json',json.dumps(records,ensure_ascii=False,indent=2)+'\n'),
                      ('POWER_AUDIT.md',table(records))]:
        if args.check:
            require((ROOT/dest).read_bytes()==data.encode('utf-8'),dest+' stale')
        else:
            (ROOT/dest).write_bytes(data.encode('utf-8'))
    print('PASS POWER_AUDIT',len(records),'vectorless estimates, no telemetry')


if __name__=='__main__':
    main()
