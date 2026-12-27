"""生成仅包含汇总统计的离线曲线页，不嵌入输入图、权重或单图检测框。"""
from pathlib import Path
import json, csv, io, re

BASE=Path(__file__).resolve().parents[1]
DEST=BASE/'reports/public_detectors'


def read(p):
    return json.loads(p.read_text(encoding='utf8'))


def validate(value,msg):
    if not value:raise ValueError(msg)


def title(task):
    desc=task['task']
    name='YOLO'+desc.split('_')[0]
    mode='SiLU' if '_native' in desc else 'HardSwish'
    if 'hsfit' in desc:mode+=' + BN 蒸馏'
    return f"{name} · {mode} · {task['calibration']} 图校准 · {task['devices']['DPU']} DPU 分区"


def summary():
    data=[]
    manifests=set()
    csv_rows=[]
    for file in sorted(DEST.glob('open_*_threshold_*.json')):
        proof=read(file)
        job=proof['job']
        validate(re.fullmatch(r'open_[a-z0-9_]+',job),'任务名')
        model=read(DEST/(job+'.json'))
        validate(model['compiled_sha256']==proof['compiled_sha256'],'部署模型不符')
        manifests.add(proof['subset']['sha256_manifest'])
        previous=None
        for row in proof['rows']:
            a=row['true_positive']
            b=row['false_positive']
            miss=row['missed']
            validate(a+miss==proof['subset']['instances']-proof['subset']['crowd'],'真实目标数')
            validate(a+b+row['ignored']+row['excluded_by_max_det']==row['boxes'],'框数量')
            if previous is not None:
                validate(row['score']>previous['score'] and row['boxes']<=previous['boxes']
                    and a<=previous['true_positive'] and b<=previous['false_positive'],'阈值顺序异常')
            previous=row
            csv_rows.append(dict(job=job,run=proof['run'],**row))
        data.append(dict(job=job,source=file.name,title=title(model),run=proof['run'][-8:],
            ap=proof['source_ap'],rows=proof['rows']))
    validate(bool(data) and len(manifests)==1,'需要同一子集的原始板上结果')
    thresholds=[r['score'] for r in data[0]['rows']]
    validate(all([r['score'] for r in d['rows']]==thresholds for d in data),'分档不一致')
    validate(.25 in thresholds and len(thresholds)>5,'阈值不全')
    template=(BASE/'src/thresholds.html').read_text(encoding='utf8')
    embedded=json.dumps(data,separators=(',',':'),allow_nan=False,ensure_ascii=False).replace('<','\\u003c')
    validate(template.count('@@SWEEP@@')==1,'页面模板')
    (DEST/'thresholds.html').write_text(template.replace('@@SWEEP@@',embedded),encoding='utf8')
    f=io.StringIO(newline='')
    writer=csv.DictWriter(f,fieldnames=list(csv_rows[0]),lineterminator='\n')
    writer.writeheader()
    writer.writerows(csv_rows)
    (DEST/'thresholds.csv').write_text(f.getvalue(),encoding='utf-8-sig')
    print('runs',len(data),'rows',len(csv_rows),'charts and CSV ready')


if __name__=='__main__':summary()
