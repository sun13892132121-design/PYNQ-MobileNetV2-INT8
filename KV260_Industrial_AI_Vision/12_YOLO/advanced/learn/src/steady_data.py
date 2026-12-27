"""从验证过的长测原始记录提取绘图数据。每条记录必须回指相同 128 图的 AP 归档。"""
from review_steady import check_trials
from review_stream import PRIV,REPORT,read


# 〔原第 6 行〕从归档时间线重新计算持续流水，检查同一批模型的 AP 记录唯一，保证网页和报告相符。
def steady_rows():
    refs=read(REPORT/'arm_dpu_metrics.json')['runs']
    result={}
    for log in sorted((PRIV/'board_results').glob('steady_*/steady.json')):
        checks,segments=check_trials(log.parent,refs)
        key=checks[0]['reference_run']
        if key in result:raise ValueError('ambiguous repeat run')
        lines=[]
        # 〔原第 14 行〕对每个调度方案提取连续八个区间，时间线中出现缺口或重复时中止。
        for m in checks:
            partial=[s for s in segments if s['mode']==m['mode']]
            if [s['pass_no'] for s in partial]!=list(range(1,9)):raise ValueError('missing interval')
            group={k:m[k] for k in ['run','mode','response_ms','wall_fps','p95_ms','p99_ms','queue_ms',
                                        'model_ms','cpu_pct_one_core','wall_seconds','max_process_rss_mib']}
            # 曲线直接使用该区间已发布的 128 帧。输出保留原始浮点精度，前端最后再舍入。
            group['points']=[{k:p[k] for k in ['pass_no','wall_fps','p95_ms','response_ms']} for p in partial]
            lines.append(group)
        result[key]=lines
    return result
