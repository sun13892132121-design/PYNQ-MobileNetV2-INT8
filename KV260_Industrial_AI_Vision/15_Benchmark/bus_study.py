"""复核 S16 → W16 的改动。输入形状、量化、调度表和时钟保持一致。
只使用归档的 PC 侧数据，不访问板卡。完整对照见 report.py 和 evidence.py。
"""
from pathlib import Path
import sys, hashlib, json
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'.tools_plot'))
import numpy as np
from evidence import BASE,ROOT,parsed,table,record,require,sha256,dump,csv_text

def schedule():
    """1 个 word 固定为 4 字节。64 位路径两字一拍，128 位路径四字一拍。
    带宽除法只给出满握手时的最短传输拍数。这里不假定 AXI 等待和计算完全可相加。
    """
    rtl=ROOT/'08_V21_RTL'
    plan=parsed(rtl/'analysis/quad_act.json')
    for hw in ('s16','w16'):
        rom=record(rtl/'tuned'/hw/'rtl/v18_plan.v')
        require(sha256(rom)==plan['rom_sha256'],'两个版本调度 ROM 不同')
    j=plan['jobs']
    require(plan['schedule_packets']==387 and len(j)==plan['active_packets']==53,'适用包数')
    require(len({x['packet'] for x in j})==len(j) and plan['local_line_overlap_packets']==0,'包号与地址检查')
    for row in j:
        require(row['words']==2*row['old_pair_beats']==4*row['quad_beats'],'片上有效字数')
        require(row['words']==row['channels']*row['words_per_plane'],'位宽变换没有改变数据量')
    totals=plan['totals']
    require(totals=={k:sum(row[k] for row in j) for k in totals},'命令、数据量及拍数')
    require(totals['words']==940544 and totals['commands']==4697,'调度版本变动')
    return plan

def traces(run,item):
    """同一张图的路径、索引和命令计数均核实。校验 19 列 INT32，再处理延迟。"""
    folder=BASE/(run+'_full')
    stat=table(folder/'counters.csv')
    images=table(folder/'results.csv')
    scores=np.load(record(folder/'scores_int32.npy'),allow_pickle=False)
    require(len(images)==len(stat)==1760 and scores.shape==(1760,19) and scores.dtype==np.int32,'整批形状')
    require(run==item['run'] and 'neon' in item['engine'] and item['mhz']==150,'需要同频和相同 ARM 前端')
    require(item['tag']=={'w16n':'w16_150','s16n':'s16_150'}[run],'版本不匹配')
    key=int(item['id'],0)
    rows=[]
    for i,(a,b) in enumerate(zip(stat,images)):
        require(int(a['index'])==int(b['index'])==i and a['path']==b['path'],'样本身份')
        require(int(a['fault'])==0 and int(a['id'])==key and int(a['done'])==int(a['starts']),'计数器不完整')
        require([int(a[k]) for k in ('packets','read_words','write_words')]==[387,722235,20],'调度或 DDR 访问改变')
        require(int(a['argmax'])==int(b['prediction'])==int(np.argmax(scores[i])),'分类索引不一致')
        # 指标互有重叠。run_cycles 是计算核状态计数，其中包括 flow 或等数据的周期。
        # stall_cycles 仅数 m_valid && !m_ready，不能叠加到总周期中。
        n=int(a['cycles']); ms=float(b['e2e_ms'])
        require(abs(n/150000-float(b['pl_ms']))<.00001 and ms>=float(b['pl_ms']),'时钟或总时长')
        rows.append([n,int(a['run_cycles']),int(a['stall_cycles']),ms])
    x=np.array(rows,dtype=np.float64)
    require(abs(float(x[:,3].mean())-item['comparison']['mean'])<1e-6,'实测均值')
    return x,scores,[(r['path'],r['label']) for r in images]

def compare(a,b,planned):
    require(a.shape==b.shape==(1760,4) and np.isfinite(a).all() and np.isfinite(b).all(),'计时矩阵')
    require((a[:,0]>=a[:,1]).all() and (b[:,0]>=b[:,1]).all(),'运行周期不能超过整帧')
    change=a-b
    rows=[dict(index=i,s16_cycles=int(s[0]),w16_cycles=int(w[0]),cycles_saved=int(d[0]),
               s16_run=int(s[1]),w16_run=int(w[1]),s16_stall=int(s[2]),w16_stall=int(w[2]),
               s16_ms=round(s[3],6),w16_ms=round(w[3],6),ms_saved=round(d[3],6))
          for i,(s,w,d) in enumerate(zip(a,b,change))]
    av=a.mean(axis=0); bv=b.mean(axis=0); real=float(change[:,0].mean())
    stats=dict(old=av.tolist(),new=bv.tolist(),paired=len(rows),faster=int((change[:,3]>0).sum()),
               saved=real,drop=real/float(av[0]),ms=float(change[:,3].mean()),
               delta_ms_q05_q50_q95=np.percentile(change[:,3],[5,50,95]).tolist(),
               delta_cycles_q05_q50_q95=np.percentile(change[:,0],[5,50,95]).tolist(),
               planned=planned,residual=planned-real,matched=real/planned)
    return stats,rows

def publish(data,folder):
    versions={r['run']:r for r in data['series']}
    plan=schedule()
    a,q,labels=traces('s16n',versions['s16n'])
    b,v,order=traces('w16n',versions['w16n'])
    require(labels==order and np.array_equal(q,v),'输入标签或两版分数未对齐')
    delta=plan['totals']['old_pair_beats']-plan['totals']['quad_beats']
    stats,rows=compare(a,b,delta)
    info=dict(stats=stats,plan=plan)
    dump(folder/'bus_summary.json',info)
    (folder/'bus_pairs.csv').write_text(csv_text(rows),encoding='utf-8-sig')
    # 嵌入只读数值，双击 HTML 不会受 file:// 跨域限制，也不会暴露公司样本路径。
    payload=json.dumps(dict(**info,rows=rows),separators=(',',':'),allow_nan=False).replace('<',r'\u003c').replace('&',r'\u0026')
    src=record(Path(__file__).with_name('bus.html')).read_text(encoding='utf8')
    require(src.count('KV260_BUS_PAYLOAD')==1,'页面模板不匹配')
    (folder/'bus.html').write_text(src.replace('KV260_BUS_PAYLOAD',payload),encoding='utf8')
    print('BUS_PAIRED_OK',len(rows),int(q.size),'scores',round(stats['saved'],2),'cycles',stats['faster'],'faster')

if __name__=='__main__':
    import tempfile
    with tempfile.TemporaryDirectory() as name:
        publish(json.loads((ROOT/'14_Visualization/stats.json').read_text(encoding='utf8')),Path(name))
