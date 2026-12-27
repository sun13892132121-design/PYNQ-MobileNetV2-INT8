"""从编译图生成离线的 64 节点浏览页。纯 HTML 与 CSS，不含网络请求及模型参数。"""
from pathlib import Path
import argparse,json,html
base=Path(__file__).resolve().parents[1]
types={'pointwise':('逐点卷积','#155e75'),'depthwise':('深度卷积','#a34118'),
       'stem':('首层卷积','#514297'),'residual_add':('残差相加','#22704a'),
       'average_pool':('均值池化','#854c75'),'classifier':('分类头','#454853')}
style="""
*{box-sizing:border-box}
body{background:#f4f6f8;color:#182731;font:15px/1.65 "Microsoft YaHei",system-ui,sans-serif;margin:0}
main{max-width:1100px;margin:auto;padding:38px 26px}
header{display:flex;justify-content:space-between;gap:10px;align-items:center;flex-wrap:wrap}
h1{font-size:30px;line-height:1.45;letter-spacing:.02em;margin:8px 0}
h2{font-size:20px;margin:30px 0 8px}
.lead{font-size:13px;color:#4b6573;letter-spacing:.05em;font-weight:600}
strong{font-weight:650}
small,.text{color:#4b6171;font-size:14px}
.stats{display:grid;grid-template-columns:repeat(auto-fit,minmax(170px,1fr));gap:1px;background:#d4dde2;border:1px solid #d4dde2;border-radius:11px;overflow:hidden;margin:20px 0}
.stat{background:white;padding:15px 19px}.stat b{display:block;font-size:24px;color:#153f49}
.stats b,.mono,.num{font-variant-numeric:tabular-nums}
.mono{font-family:Consolas,monospace;overflow-wrap:anywhere;font-size:13px}
.distribution{display:flex;height:18px;overflow:hidden;border-radius:4px;background:#e3e8ec;margin:14px 0 10px}
.legend{display:flex;flex-wrap:wrap;gap:5px 18px}
.legend i{display:inline-block;height:11px;width:11px;border-radius:2px;margin-right:5px}
section{background:#fff;border:1px solid #d4dde2;border-radius:11px;padding:18px 22px}
#filtertitle{margin:0 0 8px}
input[type=radio]{position:absolute;opacity:0;width:1px}
input+label{display:inline-block;margin:5px 6px 5px 0;border:1px solid #becfd8;border-radius:6px;padding:4px 11px;cursor:pointer;color:#344e5d}
input:checked+label{background:#143e4c;color:#fff;border-color:#143e4c}
input:focus-visible+label{outline:3px solid #3575ad;outline-offset:2px}
.rows{border-top:1px solid #d4dde2;margin-top:15px}
details{border-bottom:1px solid #e1e7ea}
summary,.titles{display:grid;grid-template-columns:55px 120px 1fr 105px 25%;gap:15px;align-items:center;cursor:pointer}
.titles{font-size:13px;font-weight:600;color:#415964;background:#f5f8fa;cursor:default}
summary,.titles{padding:10px 7px}summary::-webkit-details-marker{display:none}
summary:hover{background:#f4f9fa}details[open] summary{background:#e9f4f5}
summary span:first-child:before{content:"＋";color:#166777;font-weight:650}
details[open] summary span:first-child:before{content:"－"}
summary .op{font-weight:600;color:var(--tone)}
.num{text-align:right;display:block}
.bar{display:block;height:5px;background:#e9edef;margin-top:4px;border-radius:2px;overflow:hidden}
.bar i{display:block;background:var(--tone);height:100%}
.explain{margin:0;padding:13px 25px 18px 62px;font-size:14px;background:#f4fafb;color:#2b4754}
footer{margin:22px 3px;color:#506876}
@media(max-width:740px){
main{padding:22px 11px}h1{font-size:23px}
section{padding:13px}summary,.titles{grid-template-columns:46px 1fr minmax(90px,.9fr);gap:5px}
summary span:nth-child(3),summary span:nth-child(4),.titles span:nth-child(3),.titles span:nth-child(4){display:none}
.explain{padding:12px}.stats{grid-template-columns:1fr 1fr}.stat{padding:11px}.stat b{font-size:20px}
}
@media print {body{background:white}main{padding:0}input+label{display:none}details{break-inside:avoid}}
"""
def op_description(r):
    kind=r['kind']
    h,w,oc,ic=r['output_height'],r['output_width'],r['output_channels'],r['input_channels']
    if kind in ('pointwise','stem','depthwise','classifier'):
        kernel=int(r['kernel'].split('x')[0])
        grp=ic if kind=='depthwise' else 1
        computation=f'{h} × {w} × {oc} × {kernel} × {kernel} × ({ic} ÷ {grp}) = {r["convolution_mac"]:,} MAC'
        if kind=='classifier':computation+='。由 1280→19 的线性层编译得到'
    elif kind=='residual_add':
        computation=f'按元素相加 {h*w*oc:,} 对数据。此表只统计卷积与分类头的乘加'
    else:
        computation=f'每个通道对 8×8 窗口求均值，保留 {oc} 路输出。未计入卷积 MAC'
    f=r['output_fix']
    rng=f'输出定点位置 {f}，有符号 8 位对应的数值范围为 {(-128/2**f):g} 至 {(127/2**f):g}'
    extra=''
    if r['activation']=='RELU' and 127/2**f<6:
        extra='。原图的 ReLU6 上限高于本层可表示范围，量化饱和先发生'
    return (f'输入 {ic} 通道，输出 {h}×{w}×{oc}，激活属性 {r["activation"]}。<br>'+
            computation+'。<br>'+rng+extra+'。')
def render(folder):
    rows=json.loads((folder/'layers.json').read_text())
    summary=json.loads((folder/'architecture.json').read_text())
    nodes=json.loads((folder/'compiled_graph.json').read_text())
    dpu=next(n for n in nodes['subgraphs'] if n['device']=='DPU')
    if len(rows)!=64 or summary['compiled_sha256']!=nodes['sha256']:raise ValueError('report mismatch')
    assert set(r['kind'] for r in rows)==set(types)
    maxmac=max(r['convolution_mac'] for r in rows)
    total=sum(r['convolution_mac'] for r in rows)
    buttons=[];rules=[];bar=[];legend=[]
    for key,(title,color) in [('all',('全部','#143e4c'))]+list(types.items()):
        num=sum(1 for r in rows if key in ('all',r['kind']))
        checked=' checked' if key=='all' else ''
        buttons.append(f'<input id="filter_{key}" type="radio" name="filter"{checked}><label for="filter_{key}">{title} · {num}</label>')
        if key=='all':continue
        rules.append(f'#filter_{key}:checked ~ .rows details:not(.{key})'+'{display:none}')
        amount=sum(r['convolution_mac'] for r in rows if r['kind']==key)
        if amount:
            pct=100*amount/total
            bar.append(f'<span style="width:{pct:.6f}%;background:{color}"></span>')
            legend.append(f'<span><i style="background:{color}"></i>{title} {pct:.3f}%</span>')
    body=[]
    for row in rows:
        kind=row['kind'];title,color=types[kind]
        geom=f'{row["output_height"]} × {row["output_width"]} × {row["output_channels"]}'
        mac=row['convolution_mac'];util=100*mac/maxmac
        value=f'{mac:,}' if mac else '未计入'
        body.append(f"""<details class="{kind}" style="--tone:{color}">
<summary><span>{row['sequence']:02d}</span><span class="op">{title}</span><span>{geom}</span>
<span>{row['input_fix']} → {row['output_fix']}</span>
<span class="num">{value}<span class="bar"><i style="width:{util:.4f}%"></i></span></span></summary>
<p class="explain">{op_description(row)}</p></details>""")
    page=f"""<!DOCTYPE html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'">
<title>KV260 · MobileNetV2 逐层计算量</title><style>{style}{''.join(rules)}</style></head>
<body><main><header><div><div class="lead">KV260　/　VITIS AI 3.0　/　{html.escape(folder.name)}</div>
<h1>一张卷材图的计算量分布</h1></div><div class="mono">{html.escape(dpu['target'])}</div></header>
<div class="text">由实际编译图提取。点击各行，查看计算公式、定点范围和激活函数。所有数值均描述网络结构。</div>
<div class="stats"><div class="stat"><small>每张图的乘加量</small><b>{total/1e6:.2f} M</b></div>
<div class="stat"><small>DPU 计算节点</small><b>{len(rows)}</b></div>
<div class="stat"><small>输入图像</small><b>256 × 256</b></div>
<div class="stat"><small>输出分类分数</small><b>19 × INT8</b></div></div>
<section><strong>乘加量主要集中在 34 个逐点卷积</strong>
<div class="distribution">{''.join(bar)}</div><div class="legend">{''.join(legend)}</div>
<p class="text">乘加总数为 {total:,}。残差相加和池化另计。各层的实际耗时还受访存、并行度及调度影响。</p></section>
<h2>逐层查看</h2><section><p class="text" id="filtertitle">按节点类型筛选。横条长度以整网最大单层乘加量为基准。</p>
{''.join(buttons)}
<div class="rows"><div class="titles"><span>序号</span><span>类型</span><span>输出高 × 宽 × 通道</span><span>定点位置</span><span class="num">MAC 数量</span></div>
{''.join(body)}</div></section>
<footer>部署模型 SHA-256<br><span class="mono">{nodes['sha256']}</span></footer>
</main></body></html>"""
    dest=folder/'architecture.html'
    dest.write_text(page,encoding='utf8')
    print('HTML',folder.name,len(rows),dest.stat().st_size)
if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('folder',type=Path)
    a=p.parse_args()
    if not a.folder.resolve().is_relative_to(base/'reports'):raise ValueError('outside reports')
    render(a.folder)

