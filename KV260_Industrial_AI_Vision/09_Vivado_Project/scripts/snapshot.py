"""在短路径构建目录中导出可移植 Vivado 源工程与独立布线检查点。

保留 Vivado 写出的 XPR 和相对目录布局，不改工程 XML，不打包 .cache、临时数据库、
运行进程标记、私有权重、图片、驱动或用户设置。布线检查点单独放置，避免过期的
.runs 状态让打开工程的使用者误以为新一次编译已经完成。
"""
from pathlib import Path
from zipfile import ZipFile,ZIP_DEFLATED
from package_v21 import require,digest
import argparse
import json
import hashlib

NAME='KV260_MobileNetV2_INT8_V21'
TOP='kv260_mobilenet_v21_top'


def make(root,out,checkpoint=True):
    manifest=json.loads((root/'handoff/validated.json').read_text(encoding='utf-8'))
    entries={}
    for name,want in manifest['rtl_sha256'].items():
        p=root/'src'/name
        require(digest(p)==want,'Modified build input '+name)
        entries['src/'+name]=p
    prj=root/'prj'
    source=prj/(NAME+'.srcs')
    project=prj/(NAME+'.xpr')
    require('$PPRDIR/../src/' in project.read_text(encoding='utf-8'),'Non-portable .xpr source paths')
    entries['prj/'+project.name]=project
    for f in sorted(source.rglob('*')):
        if f.is_file() and f.suffix.lower() in ('.xci','.bd','.bda','.xdc'):
            entries[f.relative_to(root).as_posix()]=f
    require(any(name.endswith('.bd') for name in entries),'Missing block design')
    if checkpoint:
        f=prj/(NAME+'.runs')/'impl_1'/(TOP+'_routed.dcp')
        # 物理优化发生在打开已布线网表之后。保留原工程的 DCP，将最终 DCP 放进归档。
        refined=root/'refined_routed.dcp'
        physical=root/'reports/physical_opt.txt'
        require(physical.is_file()==refined.is_file(),'Refined DCP and physical optimization report must match')
        entries['routed/'+f.name]=refined if physical.is_file() else f
    out.parent.mkdir(parents=True,exist_ok=True)
    with ZipFile(out,'x',ZIP_DEFLATED,compresslevel=3) as z:
        for name,f in sorted(entries.items()):
            z.write(f,name)
    with ZipFile(out) as z:
        require(set(entries)==set(z.namelist()),'Missing archived files')
        for name,f in entries.items():
            require(hashlib.sha256(z.read(name)).hexdigest()==digest(f),'Archive check failed '+name)
    print('PASS',out.name,len(entries),'files',out.stat().st_size,'bytes',digest(out))


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--build',type=Path,required=True)
    p.add_argument('--out',type=Path,required=True)
    p.add_argument('--source-only',action='store_true')
    args=p.parse_args()
    make(args.build.resolve(),args.out.resolve(),not args.source_only)
