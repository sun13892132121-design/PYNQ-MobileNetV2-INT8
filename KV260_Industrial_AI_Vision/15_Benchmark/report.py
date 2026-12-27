"""Windows 12 号工具。逐帧和硬件证据校验通过后才更新报告，无外部链接或在线服务。"""
import os, sys, json, html, hashlib, tempfile
from pathlib import Path
# 双击入口默认禁用用户全局环境，在项目内单独准备固定版本的图形依赖。
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'.tools_plot'))
from evidence import (ROOT, OUTPUT, VIS, KEYS, MANIFEST, LABELS, PALETTE, RES, csv_text,
                      dump, assemble, record, sha256, require)
from plots import redraw

def flat(item):
    r={k:item.get(k) for k in ('kind','label','method','engine','tag','run','measured','correct','accuracy',
        'precision_macro','recall_macro','macro_f1','top1_delta_pp','different_to_gpu','warmup','threads','init_ms',
        'read_ms','fps','wall_fps','speedup','stream','stream_response','cpu','rss','driver_pct','driver_rss',
        'max_ams','watts','efficiency','mhz','wns','whs','wpws','cycles','packets','stalls','serial_stream','raw')}
    r.update({k+'_ms':v for k,v in item['comparison'].items()})
    r.update({k+'_ms':v for k,v in item['stages'].items()})
    res={a['item']:a for a in item['resources']}
    for name in RES:
        for k in ['used','total','percent']:r[name+'_'+k]=res.get(name,{}).get(k)
    return r

def output(folder,name,rows):
    with (folder/(name+'.csv')).open('w',encoding='utf-8-sig',newline='') as w:
        w.write(csv_text(rows))

def report():
    VIS.mkdir(exist_ok=True); OUTPUT.mkdir(exist_ok=True)
    data,curves=assemble()
    from bus_study import publish as compare_bus
    # 两种流式窗口独立核对。只连接同一个 V21 版本的逐张记录。
    from stream_report import export as export_streams
    channels=export_streams()['modes']
    data['native_stream']=next(x for x in channels if x['source']=='s2neon_full' and x['key']=='h2a12')
    data['rtl_live']=next((x for suffix,mode in [('_lineall','lead5'),('_line','lead5'),('_live','paced')]
                           for x in channels if x['source']==data['chosen']+suffix and x['key']==mode),None)
    record(VIS/'stream_sources.csv')
    record(VIS/'stream_comparison.csv')
    for src in ['bus_study.py','evidence.py','plots.py','report.py','dashboard.html']:record(Path(__file__).resolve().parent/src)
    with tempfile.TemporaryDirectory(prefix='kvi_',dir=VIS) as name:
        t=Path(name)
        redraw(data,curves,t)
        compare_bus(data,t)
        output(t,'summary',[flat(m) for m in data['systems']])
        output(t,'ablation',data['experiments'])
        output(t,'class_metrics',data['per_class'])
        output(t,'v21_comparison',[flat(m) for m in data['series']])
        for item in data['systems']:
            name=item['kind']
            output(t,'confusion_'+name,[dict(actual=data['labels'][i],**dict(zip(data['labels'],row)))
                                        for i,row in enumerate(item['matrix'])])
        output(t,'source_manifest',[dict(file=k,sha256=h) for k,h in sorted(MANIFEST.items())])
        # 浏览器直接读取内联 JSON，离线双击可用。转义尖括号避免把类别名解释成脚本。
        data['evidence_id']=sha256(t/'source_manifest.csv')
        data['record_count']=len(MANIFEST)
        dump(t/'stats.json',data)
        text=(t/'stats.json').read_text(encoding='utf8').replace('<',r'\u003c').replace('>',r'\u003e').replace('&',r'\u0026')
        template=Path(__file__).with_name('dashboard.html').read_text(encoding='utf8')
        require(template.count('KV260_DATA_MARK')==1,'模板占位符')
        page=template.replace('KV260_DATA_MARK',text)
        require(len(list(t.glob('*.png')))>=12,'图表未齐')
        for k,h in MANIFEST.items():require(sha256(ROOT/k)==h,'生成期间出现变化，请稍后再试 '+k)
        # 图片和表格先就位，最后切换入口。仅重建指定的派生文件，不动实验记录。
        for file in sorted(t.iterdir()):os.replace(file,VIS/file.name)
        tmp=t/'index.html'
        tmp.write_text(page,encoding='utf8')
        os.replace(tmp,OUTPUT/'index.html')
    print('5 个平台 · 1,760 张同序图像 · 19 类 · 通过',len(MANIFEST),'项文件复核')
    for row in data['systems']:
        print(row['label'],row['correct'],'张正确，单请求 %.3f ms，等效 %.2f FPS'%(row['comparison']['mean'],row['fps']))
    print('已生成',OUTPUT/'index.html')
if __name__=='__main__':report()
