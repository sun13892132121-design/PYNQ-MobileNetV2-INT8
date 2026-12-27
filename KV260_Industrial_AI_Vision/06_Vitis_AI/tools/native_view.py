"""仅将实板前后时间差和图片尺寸嵌入单文件图。无路径、无标签、无分数。"""
import json
import random
from check_native_stream import (BENCH, REPORT, sha, GEOMETRY, MODES, read, read_rows,
                                 require, ns, trace, GEOMETRY_SHA)


def make():
    data=read(REPORT/'native_stream_audit.json')['ns_full1']
    require(sha(GEOMETRY)==GEOMETRY_SHA,'输入尺寸表变化')
    sizes=read(GEOMETRY)['geometry']
    n=len(sizes)
    view=dict(geometry=sizes,order=[],runs=[],summary=[])
    for mode in MODES:
        stat=data['modes'][mode]
        view['summary'].append([stat['wall_fps'],stat['stages']['response_ms']['mean'],
                        stat['stages']['response_ms']['p95'],stat['interarrival_ms']['p95'],
                        stat['interarrival_ms']['maximum']])
    for trial in range(1,data['trials']+1):
        order=list(range(n))
        random.Random(data['seed']+trial).shuffle(order)
        view['order'].append(order)
        group=[]
        for mode in MODES:
            report,=[r for r in data['passes'] if (r['mode'],r['trial'])==(mode,trial)]
            file=BENCH/'ns_full1'/(mode+str(trial))/'frames.csv'
            require(sha(file)==report['csv_sha256'],'输入帧表变化')
            prev=report['start_ns']
            batch=[]
            for row in read_rows(file):
                marks,interval=trace(row,prev)
                # 第一个偏移允许为负。图上 0 为上次回调。第一张使用整个计时窗口的开始。
                batch.append([marks[0]-prev,*[v-u for u,v in zip(marks,marks[1:])],interval[-1]])
                prev=marks[-2]
            require(len(batch)==n and prev+report['clock']['after_last_ns']==report['end_ns'],'最后时标')
            group.append(batch)
        view['runs'].append(group)
    payload=json.dumps(view,separators=(',',':'),allow_nan=False)
    tpl=(REPORT.parent/'src/native_stream_template.html').read_text(encoding='utf8')
    require(tpl.count('%%EVENTS%%')==1 and '<' not in payload,'网页模板')
    page=tpl.replace('%%EVENTS%%',payload)
    (REPORT/'native_stream.html').write_bytes((page.rstrip()+'\n').encode('utf8'))
    print('s1 timing',len(view['runs']),'trials',len(MODES),'modes',n,'images')


if __name__=='__main__':
    make()
