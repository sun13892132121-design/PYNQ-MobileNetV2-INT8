"""按版本复核 PS/PL 时基。只读已归档的 HWH、 XSA 与实现 STA，不依赖 Vivado。
在 09 下运行 python -B scripts/clock_audit.py。用 --preview 可预览未导出的 HWH。
若有板端时钟源的 Linux 读数，用 --pl0-hz 仅作换算，不修改硬件、约束或准入卡。
"""
from pathlib import Path
from argparse import ArgumentParser
from hashlib import sha256
from fractions import Fraction
from xml.etree import ElementTree as ET
from zipfile import ZipFile
import json
import re

ROOT = Path(__file__).resolve().parents[1]


def check(ok, msg):
    if not ok:
        raise ValueError(msg)


def only(elements, name):
    matches = list(elements)
    check(len(matches) == 1, f'Expected unique {name}, got {len(matches)}')
    return matches[0]


def parse_hwh(raw):
    """复核 HPM0、HP0、加速器、复位模块的时钟网及频率。"""
    tree = ET.fromstring(raw)
    modules = {m.get('INSTANCE'):m for m in tree.iter('MODULE')}

    def port(instance, name):
        p = only(modules[instance].findall(f"PORTS/PORT[@NAME='{name}']"), instance+' '+name)
        check(p.get('SIGIS') == 'clk', instance+' '+name)
        return p.get('SIGNAME'), int(p.get('CLKFREQUENCY'))

    source = port('ps','pl_clk0')
    output = port('v21_cnn','aclk')
    for mod, pin in [('ps','maxihpm0_fpd_aclk'), ('ps','saxihp0_fpd_aclk'), ('rst_pl','slowest_sync_clk')]:
        check(output == port(mod, pin), 'Different clock '+pin)
    check(source[1] == 99999001, 'Unexpected PS-PL root clock. Re-evaluate clock assumptions')
    mmcm = 'accel_clk' in modules
    params = {}
    if mmcm:
        check(port('accel_clk','clk_in1') == source,'MMCM input')
        check(port('accel_clk','clk_out1') == output,'MMCM output')
        m = modules['accel_clk']
        check(m.get('MODTYPE') == 'clk_wiz','Expected clock wizard')
        # M 与 O 都可能包含小数部分。用有理数避免手工截断影响最终频率。
        for key in ('DIVCLK_DIVIDE','CLKFBOUT_MULT_F','CLKOUT0_DIVIDE_F'):
            plain, generated = (only(m.findall(f"PARAMETERS/PARAMETER[@NAME='{prefix}MMCM_{key}']"),key).get('VALUE')
                                for prefix in ('','C_'))
            check(Fraction(plain) == Fraction(generated), key+' configuration mismatch')
            params[key] = plain
        ratio = Fraction(params['CLKFBOUT_MULT_F']) / Fraction(params['DIVCLK_DIVIDE']) / Fraction(params['CLKOUT0_DIVIDE_F'])
    else:
        check(output == source, 'Non-MMCM source')
        ratio = Fraction(1)
    # HWH 内部为 Hz 整数。IP 参数生成时可能按不同精度取整，按 5 Hz 范围另校核。
    # 这不是放行宽限。下游 card 与 bit 摘要按每个具体 HWH 数字做严格相等比较。
    check(abs(float(ratio)*source[1]-output[1]) < 5.0, 'Frequency/ratio disagreement')
    return dict(pl0_hwh_hz=source[1],accelerator_hwh_hz=output[1],clock_net=output[0],
                mmcm=mmcm,parameters=params,ratio_numerator=ratio.numerator,ratio_denominator=ratio.denominator)


def clocks(report):
    """只匹配实现后 Clock Summary 的波形表行，拒绝用 top 路径或请求频率代替。"""
    body = report.read_text(encoding='utf-8-sig',errors='strict')
    pattern=r'^\s*(clk_pl_0|clk_out1_\S+)\s+\{[\d.]+ +[\d.]+\}\s+([\d.]+)\s+([\d.]+)\s*$'
    lines = re.findall(pattern,body,flags=re.M)
    d={name:(float(period),float(mhz)) for name,period,mhz in lines}
    check(len(lines)==len(d)>0,'Unclear timing constraints')
    return d


def check_archive(build, measured):
    """HWH 必须与 XSA 携带的交接文件、电路标识及归档摘要一致。"""
    file = build/'handoff'/'v21.hwh'
    raw = file.read_bytes()
    item = parse_hwh(raw)
    c = json.loads((build/'offline_card.json').read_bytes())
    check(c['tag']==build.name and c['offline_verified'],'card '+build.name)
    check(c['sha256']['v21.hwh']==sha256(raw).hexdigest(), 'HWH digest')
    check(c['accelerator_hz']==item['accelerator_hwh_hz'] and c['pl0_hz']==item['pl0_hwh_hz'], 'clock card')
    check(c['mmcm']==item['mmcm'],'MMCM presence')
    with ZipFile(build/'handoff'/'v21.xsa') as z:
        internal = z.read(only((v for v in z.namelist() if v.endswith('.hwh')),'XSA hardware handoff'))
        check(parse_hwh(internal)==item,'XSA clock metadata')
    path = build/'reports'/'implemented_timing.rpt'
    timing = clocks(path)
    pl0,pl0_mhz = timing['clk_pl_0']
    check((pl0,pl0_mhz)==(10.0,100.0),'STA PS root clock')
    name = only((k for k in timing if k.startswith('clk_out1_')),'MMCM output') if item['mmcm'] else 'clk_pl_0'
    period, freq = timing[name]
    ratio = item['ratio_numerator']/item['ratio_denominator']
    # STA 以 1 ps 精度打印周期。率值亦可能根据已舍入的周期反算。
    check(abs(period-pl0/ratio) <= 0.001,'STA clock period discrepancy')
    check(abs(freq-1000/period)<0.03, 'STA frequency discrepancy')
    item.update(tag=build.name,register_id=c['register_id'],nominal_mhz=c['clock_mhz'],
                sta_name=name,sta_ns=period,sta_mhz=freq,
                pl0_supplied_hz=measured,derived_hz=None if measured is None else measured*ratio,
                fingerprint_hwh=sha256(raw).hexdigest(),fingerprint_sta=sha256(path.read_bytes()).hexdigest(),
                fingerprint_bin=c['sha256']['v21.bit.bin'])
    return item


def render(items):
    lines=[
        '# 每版时钟从哪里来',
        '',
        '板卡 Linux 提供 PS 侧 PL0。100 MHz 档直接使用该时钟，其他档在 PL 内使用 MMCM。'
        '输入时钟和输出时钟的标称值、交接文件记录、时序约束以及板端读数可能略有差别。'
        '下表最后一列按给定 PL0 值与分频系数换算，仅作参考。',
        '',
        '| 工程 | HWH 输出 Hz | MMCM ×M ÷D ÷O | STA 周期 ns | STA MHz | 按给定 PL0 推算 MHz |',
        '|---|---:|---|---:|---:|---:|',
    ]
    for a in items:
        tag=a['tag']
        factor='直连'
        if a['mmcm']:
            p=a['parameters']
            factor=f"×{p['CLKFBOUT_MULT_F']} ÷{p['DIVCLK_DIVIDE']} ÷{p['CLKOUT0_DIVIDE_F']}"
        rate='未提供' if not a['derived_hz'] else format(a['derived_hz']/1e6,'.6f')
        lines.append(f"| [{tag}](builds/{tag}/reports/implemented_timing.rpt) | "
                     f"{a['accelerator_hwh_hz']:,} | {factor} | {a['sta_ns']:.3f} | {a['sta_mhz']:.3f} | {rate} |")
    pl0=items[0]['pl0_supplied_hz']
    example = 'python -B scripts/clock_audit.py'+(f' --pl0-hz {pl0}' if pl0 else '')
    note=f"换算列使用板上 Linux 报告的 PL0 值 {pl0:,} Hz，未用频率计独立测量。" if pl0 else '本次未指定板端输入值。'
    lines += [
        '',
        'HWH 将源时钟写为 99,999,001 Hz。Vivado 实现后的 Clock Summary 将 clk_pl_0 列为 10.000 ns。'
        '每个频率都分别校验 MMCM 原始参数与生成参数、HWH 和 XSA、控制与内存接口的时钟网络。'+note,
        '',
        '计算关系为 f_out = f_PL0 × M ÷ D ÷ O。对应的计算时长为 cycle_count × 1,000 ÷ f_out，'
        '频率用 Hz，结果单位为毫秒。HWH 频率用于核对交接文件，STA 周期用于确认约束。'
        '实板计数换算时还要记录实际使用的分母。计时器直接测得的墙钟时长不受该换算影响。',
        '',
        '可从 09_Vivado_Project 重新检查所有交付卡。',
        '',
        '```powershell',
        example,
        '```',
        '',
        '[逐版 JSON 和 SHA-256](CLOCK_AUDIT.json) · [核对程序](scripts/clock_audit.py) · [布线及裕量](ROUTE_AUDIT.md)',
    ]
    return '\n'.join(lines)+'\n'


def main():
    p = ArgumentParser(description=__doc__)
    p.add_argument('--pl0-hz',type=int)
    p.add_argument('--preview',type=Path)
    args = p.parse_args()
    if args.preview:
        print(json.dumps(parse_hwh(args.preview.read_bytes())))
        return
    selected=[b for b in (ROOT/'builds').iterdir() if (b/'offline_card.json').is_file()]
    rows=[check_archive(b,args.pl0_hz) for b in sorted(selected)]
    check(rows,'No offline cards')
    (ROOT/'CLOCK_AUDIT.json').write_text(json.dumps(rows,indent=2)+'\n',encoding='utf-8')
    (ROOT/'CLOCK_AUDIT.md').write_text(render(rows),encoding='utf-8')
    print('PASS V21_CLOCK',len(rows),'archives, HWH, XSA, STA, MMCM')


if __name__ == '__main__':
    main()
