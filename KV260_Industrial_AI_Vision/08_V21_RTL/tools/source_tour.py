"""从当前工程的 RTL 提取逐行导读。只读源码和课程，不读取原始模型、数据集或构建临时目录。
脚本对每个版本的每个定位规则要求恰好一行命中。更新源码后请先校验定位，再交付页面。
"""
from pathlib import Path
from hashlib import sha256
from argparse import ArgumentParser
import json
import re

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
PAGE = ROOT / 'docs' / 'V21_源码导读.html'
FOLDERS = {'h100': 'rtl', 'u1344': 'uram/u1344/rtl', 'b8': 'banks/b8/rtl', 'b16': 'banks/b16/rtl'}
FOLDERS.update({tag:'tuned/'+tag+'/rtl' for tag in ['r16','p16','m16','k16','a16','d16','f16','s16','w16']})


def check(ok, why):
    if not ok:
        raise ValueError(why)


def section_data():
    entries = json.loads((HERE/'source_lessons.json').read_bytes())
    tags = list(FOLDERS)
    snippets, fingerprints, cache = {}, {}, {}
    for i,item in enumerate(entries):
        check(len(item['compare']) == 2 and set(item['compare']) <= set(tags), 'Invalid versions')
        check(re.fullmatch(r'[a-z0-9_]+',item['unit']), 'Bad RTL name')
        # 默认每一张卡横向比较两个对应的源码位置。早期版本缺少新模块时选确定的前身。
        item['samples'] = {}
        added = item.get('added')
        for idx,(version,directory) in enumerate(FOLDERS.items()):
            previous = bool(added) and idx < tags.index(added)
            anchor = item['previous'] if previous and 'previous' in item else item['anchor']
            name = directory+'/'+item['unit']+'.v'
            if name not in cache:
                raw = (ROOT/name).read_bytes()
                cache[name] = raw.decode('utf-8-sig').splitlines()
                fingerprints[name] = sha256(raw).hexdigest()
            code = cache[name]
            matches = [i for i,line in enumerate(code) if re.search(anchor,line)]
            check(len(matches)==1, f'{version} {item["title"]} {name} {matches}')
            at = matches[0]
            start=max(0,at-item['before'])
            stop=min(len(code),at+item['after']+1)
            fragment = '\n'.join(code[start:stop])
            number = snippets.setdefault(fragment,len(snippets))
            item['samples'][version] = dict(path=name,row=at+1,first=start+1,
                                            last=stop,text_id=number,previous=previous)
        for key in ('before','after','anchor','previous'):
            item.pop(key,None)
    return dict(lessons=entries,tags=tags,fingerprints=fingerprints,text=list(snippets))


def main():
    p = ArgumentParser(description=__doc__)
    p.add_argument('--check',action='store_true')
    a = p.parse_args()
    data=section_data()
    template=(HERE/'source_tour.html.in').read_text(encoding='utf-8')
    check(template.count('@@SOURCE_TOUR@@')==1,'Invalid tour template')
    # < 转义为 JSON Unicode，防止源文件中即使存在 HTML 结束标记也提前结束脚本块。
    content=json.dumps(data,ensure_ascii=False,separators=(',',':')).replace('<','\\u003c')
    page=template.replace('@@SOURCE_TOUR@@',content)
    if a.check:
        check(PAGE.read_text(encoding='utf-8')==page,'Regenerate the tour after changing the RTL')
    else:
        PAGE.write_bytes(page.encode('utf-8'))
    print('PASS V21_SOURCE_TOUR',len(data['tags']),'snapshots',len(data['lessons']),'lessons',
          len(data['fingerprints']),'sources',len(page.encode()),'bytes')


if __name__=='__main__':
    main()
