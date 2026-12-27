"""用原始时间戳画完整观测曲线。温度和功率分图，所有方案共享坐标轴。"""
from html import escape
from math import ceil,floor
from xml.etree import ElementTree
from check_session import compile_report,REPORT,POWER,SENSORS

COLORS={POWER:'#00766C',SENSORS[0]:'#2861CE',SENSORS[1]:'#CA5017',SENSORS[2]:'#773EAE'}
NAME={'open_v5f32':'YOLOv5s','open_v8f32':'YOLOv8n'}


# 〔原第 11 行〕输入必须是已核验的观测条目。按照监测任务的数量自适应画布高度。
def plot(entries):
    width=1120
    height=188+304*len(entries)
    out=[f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}" width="{width}" height="{height}" role="img" aria-labelledby="heading info">',
         '<title id="heading">KV260 长测执行期间的 U14 功率与 AMS 三路温度</title>',
         '<desc id="info">左侧为功率，右侧为温度。横轴是每次独立采集开始后的秒数，各曲线不按处理模式拆分。</desc>',
         '<style>text{font-family:"Noto Sans CJK SC","Microsoft YaHei","PingFang SC",sans-serif;font-variant-numeric:tabular-nums}</style>']
    def rect(x,y,w,h,c,r=0):
        out.append(f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="{r}" fill="{c}"/>')
    # 〔原第 20 行〕使用文本转义和数字坐标，读取本地 SVG 时不加载网络资源。
    def label(x,y,value,sz=14,c='#41566A',weight=400,align='start'):
        out.append(f'<text x="{x}" y="{y}" font-size="{sz}" font-weight="{weight}" fill="{c}" text-anchor="{align}">{escape(str(value))}</text>')
    def line(x1,y1,x2,y2,c='#DFE8ED',s=1):
        out.append(f'<path d="M{x1} {y1}L{x2} {y2}" stroke="{c}" stroke-width="{s}" fill="none"/>')
    rect(0,0,width,height,'#F0F5F8')
    label(26,38,'KV260   /   连续检测期间的功率与温度',24,'#142D42',700)
    label(26,65,'横轴为各次监测开始后的秒数。每条曲线保留全部传感器样本，未平滑。',15)
    label(80,100,'U14 功率  (W)',16,'#00766C',700)
    label(618,100,'AMS 温度  (°C)',16,'#142D42',700)
    for i,key in enumerate(SENSORS):
        x=796+98*i
        line(x,95,x+20,95,COLORS[key],3)
        label(x+26,100,'temp'+str(i+1),14,COLORS[key],600)
    # 〔原第 33 行〕横轴统一到最长一次监测并向上对齐。较短记录在最后一个真实样本截止，不用末值填充。
    xmax=10*ceil(max(r['seconds'] for r,_,_ in entries)/10)
    xtick=max(1,10*ceil(xmax/100))
    stats={}
    # 〔原第 36 行〕每个物理量各用一个纵坐标区间，先收集全部实测值，再取相同的整数刻度。
    for names in [(POWER,),SENSORS]:
        all_vals=[p[k] for _,rows,_ in entries for p in rows for k in names]
        low=floor(min(all_vals))
        step=max(1,ceil((max(all_vals)-low)/4))
        stats[names]=(low,step)
    for i,(rec,rows,_) in enumerate(entries):
        y=114+i*304
        rect(22,y,1076,288,'white',12)
        name=NAME[rec['job']]
        label(42,y+33,name+'   /   '+rec['job'],18,'#142D42',700)
        label(1078,y+32,'完整监测 %.2f s    ·    %d 个样本    ·    U14 均值 %.3f W    ·    AMS 峰值 %.2f °C'%(
              rec['seconds'],rec['samples'],rec['u14_mean_W'],rec['peak_ams_C']),15,align='end')
        for x,names in [(80,(POWER,)),(618,SENSORS)]:
            lo,step=stats[names]
            span=4*step
            # 〔原第 51 行〕横轴用当前实际秒数来映射，保留采样抖动。温度与功率分开显示，
            # 不能对同一个刻度直接比值。
            x_val=lambda sec:x+450*sec/xmax
            y_val=lambda value:y+228-166*(value-lo)/span
            for v in range(5):
                a=lo+v*step
                b=y_val(a)
                line(x,b,x+450,b)
                label(x-11,b+5,a,13,align='end')
            for t in range(0,xmax+1,xtick):
                a=x_val(t)
                line(a,y+62,a,y+228,'#EDF3F6')
                label(a,y+250,t,13,align='middle')
            for key in names:
                # 〔原第 63 行〕每一条折线都保留全部采样时刻。两位小数是画布坐标，与原始数据精度无关。
                points=' '.join('%.2f,%.2f'%(x_val(p['elapsed_s']),y_val(p[key])) for p in rows)
                out.append(f'<polyline fill="none" stroke="{COLORS[key]}" stroke-width="1.45" points="{points}"/>')
            label(x+450,y+274,'时间 (s)',13,align='end')
    label(28,height-35,'监测包含加载、建基准、预热、三种调度和核对。U14 读数含静态负载，无法单独归因于 DPU。',14)
    label(28,height-13,'前后两次运行的传感器采样和温度初值独立。材料仅限开发板测量，未接入现场相机。' if len(entries)>1 else
          '材料仅限开发板测量，未接入现场相机。',14)
    out.append('</svg>')
    source='\n'.join(out)+'\n'
    # 〔原第 71 行〕画完后再把 SVG 作为 XML 回读，验证四条传感器曲线和每条曲线的实测点数。
    parsed=ElementTree.fromstring(source)
    traces=parsed.findall('{http://www.w3.org/2000/svg}polyline')
    if len(traces)!=4*len(entries):raise ValueError('missing chart')
    for idx,path in enumerate(traces):
        if len(path.attrib['points'].split())!=entries[idx//4][0]['samples']:
            raise ValueError('sample count mismatch')
    return source


# 〔原第 80 行〕重画前先校验源日志，不能从 Markdown 已舍入的均值反向生成变化过程。
if __name__=='__main__':
    content=plot(compile_report())
    (REPORT/'steady_scope.svg').write_bytes(content.encode('utf-8'))
