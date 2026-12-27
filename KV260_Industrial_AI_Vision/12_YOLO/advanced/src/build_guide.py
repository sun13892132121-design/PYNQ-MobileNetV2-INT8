"""生成可检索的中文教学副本。正式运行始终从原始脚本或板端已校验包启动。

仅处理 lesson_map.json 明确列出的本地源码。逐文件校对原始 SHA256，Python 再做 AST
同构检查。任何标注位置变化都停止，不把旧注释放到错误的代码行。C 和 Shell 校验
去注释后原始字节。没有动态执行、包安装和硬件访问。
"""
from pathlib import Path
import ast, hashlib, json, unicodedata

ROOT=Path(__file__).resolve().parents[1]
MAP=ROOT/'src'/'lesson_map.json'
OUT=ROOT/'learn'
sha=lambda b:hashlib.sha256(b).hexdigest()


def write(path,raw):
    path.parent.mkdir(parents=True,exist_ok=True)
    path.write_bytes(raw.encode('utf-8'))


def wrap(sentence,limit=94):
    # 中文全角标点与汉字占用的显示宽度大约是英文字母的两倍。
    while sentence:
        width=0
        cut=0
        for pos,c in enumerate(sentence):
            width+=2 if unicodedata.east_asian_width(c) in 'WF' else 1
            if width>limit:break
            if c in '，。！？、 ；' and width>=limit//2:cut=pos+1
        else:
            yield sentence
            break
        if not cut:
            cut=pos
            while cut>0 and sentence[cut-1].isascii() and sentence[cut].isascii():
                cut-=1
            if cut<pos//2:cut=pos
        if cut<len(sentence) and sentence[cut] in '，。！？、）〕':cut+=1
        yield sentence[:cut].strip()
        sentence=sentence[cut:].strip()


def annotated(name,m):
    source=ROOT/name
    if (source.parent not in (ROOT,ROOT/'src') or source.is_symlink() or
            source.suffix not in ('.py','.c','.sh')):
        raise ValueError('unexpected source path '+name)
    plain=source.read_bytes()
    if sha(plain)!=m['sha256']:
        raise ValueError('请先校订被改动文件的中文标注 '+name)
    data=plain.decode('utf-8-sig')
    lines=data.splitlines(keepends=True)
    result=[]
    origin=[]
    points={int(k):str(v).strip() for k,v in m['notes'].items()}
    if not points or min(points)<1 or max(points)>len(lines):
        raise ValueError('标注位置无效 '+name)
    prefix='// ' if source.suffix=='.c' else '# '
    for n,raw in enumerate(lines,1):
        if n in points:
            pad=raw[:len(raw)-len(raw.lstrip())]
            if not raw.strip() or not points[n] or (n>1 and lines[n-2].rstrip().endswith(chr(92))):
                raise ValueError('不适合插入注释的行 %s:%d'%(name,n))
            # 中文标注独占完整的一行，严格复制该行缩进。避免截断标识符、长链接或数值。
            text='〔原第 %d 行〕'%n+points[n]
            for sent in text.split('|'):
                for part in wrap(sent):
                    result.append(pad+prefix+part+'\n')
        origin.append(len(result))
        result.append(raw)
    note=''.join(result)
    if ''.join(result[i] for i in origin)!=data:
        raise AssertionError('source text changed '+name)
    if source.suffix=='.py':
        a=ast.dump(ast.parse(data),include_attributes=False)
        b=ast.dump(ast.parse(note),include_attributes=False)
        if a!=b:raise AssertionError('AST mismatch '+name)
    write(OUT/name,note)
    return dict(file=name,source_sha256=sha(plain),annotated_sha256=sha(note.encode('utf-8')),
                points=len(points),source_lines=len(lines),teaching_lines=len(result),
                check='AST + original text' if source.suffix=='.py' else 'original text')


def main():
    cfg=json.loads(MAP.read_text(encoding='utf-8'))
    rows=[annotated(key,value) for key,value in sorted(cfg.items())]
    index=['# 读代码时如何使用教学副本','',
           '这里保留原始代码并在关键操作前增加中文讲解。每段标注标出正式源码行号，便于面试时回到工程查证。运行请使用上一级的原始脚本或经过硬件核验的板端包。不要将教学副本加入部署包，也不要重新签署修改过的 C 源码。','',
           '建议先看 graph.py 与 postprocess.py，手算一个候选框。然后看 prepare_job.py、quant_job.py、compile_plan.py，分清网络层、编译器子图与 VART 运行器。最后沿 verify_arm.py → research_runtime.py → dpu_runtime.py → sparse_int8.py 追一帧，再看 evaluate_board.py 如何用已保存的框复算 AP。','',
           '在 advanced 目录执行 python -B src/build_guide.py 可重建。说明映射绑定正式文件摘要。脚本验证 Python 的抽象语法树一致，验证所有文件的原始文本未变。行号变化会使摘要失效，此时必须先人工复核对应标注。','',
           '| 教学版 | 正式版 | 标注点 | 校验 |','|---|---|---:|---|']
    for r in rows:
        name=r['file']
        index.append('| [%s](%s) | [原文件](../%s) | %d | %s |'%(name,name,name,r['points'],r['check']))
    write(OUT/'README.md','\n'.join(index)+'\n')
    write(OUT/'inspection.json',json.dumps(rows,indent=2,ensure_ascii=False)+'\n')
    print('TEACHING_COPIES',len(rows),'ANNOTATED_SITES',sum(x['points'] for x in rows))


if __name__=='__main__':main()
