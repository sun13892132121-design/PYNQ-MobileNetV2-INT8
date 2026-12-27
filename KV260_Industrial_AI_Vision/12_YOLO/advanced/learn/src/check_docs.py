"""审查 Markdown 及 local HTML 的关联文件。检查清单会保留离线阅读所需的文件。"""
from pathlib import Path
from urllib.parse import unquote
from html.parser import HTMLParser
import json,re,sys

ROOT=Path(__file__).resolve().parents[1]
PROJECT=ROOT.parents[1]
read=lambda p:json.loads(p.read_text(encoding='utf-8'))


# 〔原第 12 行〕从本地看板读取图片地址与链接，复核离线打开时的相对位置。
class References(HTMLParser):
    def __init__(self):
        super().__init__()
        self.urls=[]

    def handle_starttag(self,tag,attrs):
        for key,value in attrs:
            if key in ('href','src') and value:self.urls.append(value)


def audit():
    items=read(ROOT/'transfer_assets.json')
    kept=set((ROOT/'transfer_files.txt').read_text(encoding='utf-8').splitlines())
    # 〔原第 25 行〕比较交付清单和校验清单。交付清单与校验清单本身只占文件名，避免摘要循环依赖。
    plan={p['file'] for p in items['retain']}|{'12_YOLO/advanced/transfer_assets.json','12_YOLO/advanced/transfer_files.txt'}
    if kept!=plan:raise ValueError('manifest and list differ')
    docs=[ROOT/'README.md',ROOT/'LICENSE.md',ROOT/'learn/README.md',*(ROOT/'docs').glob('*.md')]
    srcs=list((ROOT/'src').glob('*.py'))+list((ROOT/'src').glob('*.c'))+list((ROOT/'src').glob('*.sh'))
    # 文档链中的模型与原始图片需要可直接打开，不依赖用户预先恢复重复副本。
    for p in [*docs,*srcs,ROOT/'src/lesson_map.json',ROOT/'src/dashboard.template.html']:
        if p.relative_to(PROJECT).as_posix() not in kept:raise FileNotFoundError(p.name+' absent from manifest')
    count=0
    related=set()
    def link(origin,url):
        nonlocal count
        if url.startswith(('https://','http://','#','data:')):return
        target,_,anchor=url.partition('#')
        # 〔原第 38 行〕还原带空格或中文的相对路径，解析后检查目标仍属本项目。
        p=(origin.parent/unquote(target)).resolve()
        if PROJECT not in p.parents or not p.exists():raise ValueError(origin.name+' invalid file '+url)
        key=p.relative_to(PROJECT).as_posix()
        if ROOT in p.parents:
            if p.is_file() and key not in kept:raise ValueError('not retained '+key)
        elif p.is_file():related.add(key)
        # 〔原第 44 行〕文档如果引用源码行，要求对应位置存在且非空，防止行号漂移到空行。
        if p.suffix in ('.py','.v','.c','.sh') and re.fullmatch(r'L[0-9]+',anchor):
            rows=p.read_text(encoding='utf-8').splitlines()
            pos=int(anchor[1:])-1
            if pos<0 or pos>=len(rows) or not rows[pos].strip():raise ValueError('missing line '+url)
        count+=1
    for guide in docs:
        for url in re.findall(r'\]\(([^)]+)\)',guide.read_text(encoding='utf-8')):link(guide,url)
    page=ROOT/'reports/检测推理看板.html'
    parser=References()
    parser.feed(page.read_text(encoding='utf-8'))
    for u in parser.urls:link(page,u)
    # 运行时拼出的链接在 build_dashboard 中受到记录白名单限制。这里再核对去重清单。
    # 〔原第 56 行〕从本地结果索引再查一次每项板测的原始证据，避免只有网页显示而缺文件。
    for record in read(ROOT/'reports/arm_dpu_metrics.json')['runs']:
        link(page,'../'+record['evidence'])
    for path in read(ROOT/'src/lesson_map.json'):
        f=ROOT/path
        if not (ROOT/'learn'/path).is_file() or not f.is_file():raise FileNotFoundError(path)
    print('DOCS',len(docs),'source files',len(srcs),'local links',count,'other modules',len(related))
    return sorted(related)


if __name__=='__main__':
    related=audit()
    if '--external' in sys.argv:
        print('\n'.join(related))
