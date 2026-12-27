"""把已核验的 48 个汇总事件和逐帧元数据写进独立 HTML，不依赖 CDN 或本地服务器。"""
import csv
import json
from pathlib import Path
import re
from compare_variants import PROFILE, RESULT, ROOT, materialized, validate, require

SCRIPT = Path(__file__).resolve().parent


def data():
    # 仅取渲染需要的汇总数值和算子标签。禁止嵌入输入、权重、分数、日志或物理地址。
    plan = json.loads(PROFILE.read_bytes())['planned']
    reference = json.loads((RESULT/'h100_system/result.json').read_bytes())['tests']['frame']['reference_summary_sha256']
    graph = materialized()
    releases = ROOT/'09_Vivado_Project/RELEASES.csv'
    routed = {}
    with releases.open(encoding='utf-8-sig') as fp:
        for row in csv.DictReader(fp):
            require(float(row['wns_ns']) >= 0 and float(row['whs_ns']) >= 0, 'STA')
            routed[row['name']] = dict(wns=float(row['wns_ns']), dsp=int(row['dsp']), uram=int(row['uram']))
    groups = [dict(id=i, title=g['group'], nodes=g['logical'], mac=int(g['useful_mac'])) for i, g in enumerate(graph)]
    name = re.compile(r'[A-Za-z0-9_+]+')
    require(all(name.fullmatch(g['title']) and name.fullmatch(g['nodes']) for g in groups), 'unsafe labels')
    values = {}
    for tag, spec in plan.items():
        if not (RESULT/(tag+'_system')/'result.json').is_file():
            continue
        require(name.fullmatch(tag), 'unsafe tag')
        total, rows = validate(tag, spec, graph, reference)
        values[tag] = {
            'cycles':total['cycles'], 'ddr':total['useful_bytes'], 'stall':total['stall'],
            'route':routed.get(tag), 'nodes':[
                [r['cycles'], 4*(r['read_words']+r['write_words']), r['stall'], r['packets'],
                 r['run'], r['read_words'], r['write_words'], r['tx'], r['rx']] for r in rows
            ]}
    # 对照图只允许相同的逻辑工作量。更改包格式时应另起一组报告。
    for tag, item in values.items():
        require(all(r[3] == a[3] and r[7:] == a[7:] for r, a in
                    zip(item['nodes'],values['h100']['nodes'])), tag+' workload mismatch')
        require(sum(r[0] for r in item['nodes'])+1 == item['cycles'], tag+' finish pulse')
    trace = None
    # 只读取已完成试验的控制轨迹。固定为 P16 的第 36 号包，不把其他版本的状态混入。
    pressure = RESULT/'pressure.json'
    if pressure.is_file():
        summary = json.loads(pressure.read_bytes())
        for item in summary['core']:
            if item['profile'] == 'p16_125' and item['match']:
                filename = 'p16_125_stream_trace.csv'
                require(item['trace'] == filename, 'trace source')
                with (RESULT / filename).open(encoding='utf-8') as fp:
                    samples = [{k:int(v) for k,v in row.items()} for row in csv.DictReader(fp)]
                require(len(samples) == 256 and all(r['packet'] == 36 for r in samples), 'trace scope')
                require(all(r['cycle'] == samples[0]['cycle'] + i for i,r in enumerate(samples)), 'trace order')
                trace = dict(profile='p16_125', file=filename, rows=samples)
    return dict(groups=groups, values=values, trace=trace)


def main():
    template = (SCRIPT / 'explorer.html.in').read_text('utf-8')
    require(template.count('@@DATA@@') == 1, 'invalid template')
    payload = data()
    encoded = json.dumps(payload, ensure_ascii=True, separators=(',',':')).replace('<',r'\u003c')
    out = RESULT / 'RTL_COMPARE.html'
    out.write_bytes(template.replace('@@DATA@@',encoded).encode('utf-8'))
    print('PASS V21_EXPLORER',len(payload['values']),'profiles',len(payload['groups']),'nodes',out.stat().st_size,'bytes')


if __name__ == '__main__':
    main()
