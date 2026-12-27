"""从固定测试报告作图。圆心为每箱平均置信度、实测正确率，细线为校准偏差。"""
from pathlib import Path
import json
import math
import xml.etree.ElementTree as ET

HERE = Path(__file__).resolve().parents[1] / 'reports'
WIDTH, HEIGHT = 1080, 620
INK, MUTED = '#172E47', '#47617C'
GRID, LINE = '#DCE4EC', '#8396AC'
TEAL, BRICK = '#087765', '#B44222'


def chart(record):
    root = ET.Element('svg', dict(xmlns='http://www.w3.org/2000/svg',width=str(WIDTH),height=str(HEIGHT),
                                  viewBox=f'0 0 {WIDTH} {HEIGHT}',role='img'))
    ET.SubElement(root,'title').text = '温度缩放前后，分箱置信度与实测正确率的关系'
    ET.SubElement(root,'desc').text = '同一版 MobileNetV2 经过 1,760 张板端验证。两图数据均来自同一组 19 类输出。'
    def elem(tag,**attrs):
        return ET.SubElement(root,tag,{k.replace('_','-'):str(v) for k,v in attrs.items()})
    def text(x,y,s,size=15,anchor='start',fill=INK,weight=400):
        elem('text',x=x,y=y,font_size=size,text_anchor=anchor,fill=fill,font_weight=weight,
            font_family='Microsoft YaHei, PingFang SC, Noto Sans CJK SC, sans-serif').text = s
    def line(a,b,c,d,color=GRID,**attrs):
        elem('line',x1=a,y1=b,x2=c,y2=d,stroke=color,**attrs)
    elem('rect',x=0,y=0,width=WIDTH,height=HEIGHT,fill='#fff')
    text(45,43,'同一组 DPU 分数，置信度和正确率差多少？',25,weight=700)
    text(45,75,'MobileNetV2 · final128   /   1,760 张实板测试   /   分数经 ARM softmax，右图仅作离线复核',16,fill=MUTED)
    for left, key, color, heading in ((95,'raw',BRICK,'原始显示'),(624,'scaled',TEAL,'温度缩放后')):
        m = record[key]
        w,h,base = 377,315,470
        text(left,117,heading,20,fill=color,weight=700)
        text(left,140,f'T = {m["temperature"]:.4f}    ·    ECE = {100*m["ece_10"]:.2f} 个百分点',15,fill=MUTED)
        for k in range(6):
            x,y = left+w*k/5,base-h*k/5
            line(x,base-h,x,base)
            line(left,y,left+w,y)
            text(x,base+22,f'{20*k}%',13,'middle',MUTED)
            text(left-12,y+5,f'{20*k}%',13,'end',MUTED)
        line(left,base,left+w,base-h,LINE,stroke_width=1.4,stroke_dasharray='5 5')
        for b in m['reliability']:
            if b['n'] == 0:
                continue
            x = left+w*b['mean_confidence']
            y = base-h*b['accuracy']
            line(x,y,x,base-h*b['mean_confidence'],color,stroke_width=1.5,opacity=.75)
            # 小样本的偶然性大，因此少于 10 张的箱子使用空心圆。
            node = elem('circle',cx=x,cy=y,r=3+math.sqrt(b['n'])*.23,stroke=color,stroke_width=1.8,
                        fill=color if b['n']>=10 else '#fff',fill_opacity=.82,
                        data_tag=key,data_bin=b['bin_idx'],data_n=b['n'])
            ET.SubElement(node,'title').text = (f"{b['n']} 张，平均置信度 {100*b['mean_confidence']:.2f}%，"
                                               f"准确率 {100*b['accuracy']:.2f}%")
        text(left+w/2,518,'每箱平均置信度',15,'middle')
        text(left+12,182,'实测正确率',14,fill=MUTED)
    line(45,541,1035,541)
    text(45,569,'虚线代表置信度与正确率相等。落在虚线下方表示分数偏高，空心点所在区间少于 10 张。',15,fill=MUTED)
    text(45,595,'按 10 个等宽置信度区间分组，未画空箱。纵向短线表示该箱偏差，ECE 按样本数加权。',15,fill=MUTED)
    return ET.tostring(root,encoding='utf-8',xml_declaration=True)


def verify(svg,record):
    root = ET.fromstring(svg)
    for key,left in (('raw',95), ('scaled',624)):
        circles = root.findall('.//{*}circle[@data-tag="'+key+'"]')
        bins = [r for r in record[key]['reliability'] if r['n']]
        if len(circles)!=len(bins) or sum(int(p.get('data-n')) for p in circles)!=record[key]['n']:
            raise ValueError('分箱数或样本量不吻合')
        for point, ref in zip(circles,bins):
            if (int(point.get('data-bin'))!=ref['bin_idx'] or int(point.get('data-n'))!=ref['n'] or
                not math.isclose(float(point.get('cx')),left+377*ref['mean_confidence']) or
                not math.isclose(float(point.get('cy')),470-315*ref['accuracy'])):
                raise ValueError('分箱数据与绘图不符')


if __name__ == '__main__':
    record = json.loads((HERE/'confidence_test.json').read_text(encoding='utf8'))['evaluations']['final128']
    svg = chart(record)
    verify(svg,record)
    (HERE/'confidence.svg').write_bytes(svg)
    print('Verified confidence plot, histogram total 1760 x 2, all points and coordinates matched')
