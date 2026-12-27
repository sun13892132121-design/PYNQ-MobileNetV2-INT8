"""生成和验证 KV260 移植的可搬移文件清单，完全使用工程根目录相对路径。

--make       用当前可信构建更新 DELIVERY.json 和 DELIVERY.sha256
--check      只读检查已复制的文件摘要与自包含源码，不写磁盘
--profile    只检查某个版本及公共文件，例 --check --profile h100
--files      打印指定版本的文件清单，便于在已授权的位置做增量同步

目录没有任何在线上传、下载、删除、硬件加载或固件修改逻辑。
"""
from pathlib import Path, PurePosixPath
from hashlib import sha256
import argparse
import json
from zipfile import ZipFile

ROOT=Path(__file__).resolve().parents[2]
PROJ=ROOT/'09_Vivado_Project'
TABLE=PROJ/'DELIVERY.json'
SHA=PROJ/'DELIVERY.sha256'
NAMES=('08_V21_RTL','09_Vivado_Project','10_Simulation')
NAME='KV260_MobileNetV2_INT8_V21'
ARCHIVE=NAME+'.zip'
ALLOWED={'.v','.sv','.in','.md','.json','.csv','.py','.log','.rpt','.txt','.tcl',
         '.zip','.sha256','.bif','.bit','.bin','.hwh','.xsa','.xdc'}


def require(ok,msg):
    if not ok:
        raise ValueError(msg)


def digest(file):
    h=sha256()
    with file.open('rb') as stream:
        for chunk in iter(lambda:stream.read(1<<20),b''):
            h.update(chunk)
    return h.hexdigest()


def checked_path(rel):
    # 清单内容只允许处于受控目录内。不通过 ../、UNC 路径或链接访问工程之外的文件。
    pos=PurePosixPath(rel)
    require(pos.parts and pos.parts[0] in NAMES and '..' not in pos.parts,'bad path '+rel)
    require(not pos.is_absolute() and not any(c in rel for c in ('\\',':','\n','\r')),
            'non-portable path '+rel)
    file=ROOT/rel
    require(file.is_file() and file.resolve().is_relative_to(ROOT/pos.parts[0]),'missing '+rel)
    return file


def release(tag):
    # 只接受带离线准入卡的版本。没有进行实现的实验按仿真证据单独归档。
    build=PROJ/'builds'/tag
    card=json.loads((build/'offline_card.json').read_bytes())
    meta=json.loads((build/'handoff/validated.json').read_bytes())
    require(card['tag']==tag and card['offline_verified'] and
            card['validated_sha256']==digest(build/'handoff/validated.json'),tag+' card mismatch')
    require(card['sha256']==meta['artifact_sha256'],tag+' inconsistent checksums')
    for filename,value in card['sha256'].items():
        require(digest(build/'handoff'/filename)==value,tag+' changed handoff '+filename)
    archive=build/ARCHIVE
    with ZipFile(archive) as z:
        # 归档只包含可移植工程、15 份 RTL 和一份布线 DCP。
        for rel in z.namelist():
            item=PurePosixPath(rel)
            require(not item.is_absolute() and '..' not in item.parts and
                    item.parts[0] in ('prj','src','routed'),tag+' ZIP path')
        require('prj/'+NAME+'.xpr' in z.namelist() and
                'routed/kv260_mobilenet_v21_top_routed.dcp' in z.namelist(),tag+' archive')
        require(len(meta['rtl_sha256'])==15 and all(
            sha256(z.read('src/'+n)).hexdigest()==h for n,h in meta['rtl_sha256'].items()),
            tag+' source snapshot')
        require(z.testzip() is None,tag+' ZIP integrity')
    # c100/diag100 保持早期快照。它们的原版 Tcl 未作重新执行要求，从归档恢复。
    # 仅 H 系列复用 base。未列出的新架构不得静默回退为基线构建。
    if card['diag']:
        variant='diag'
    elif tag in ('c100','h100','h125','h150','h166','h200'):
        variant='base'
    else:
        variant=tag.split('_',1)[0]
        require(variant in ('u768','u1344','b8','b16','r16','p16','m16','k16','a16','d16','f16','s16','w16','t16'),
                tag+' has no explicit Tcl variant')
    mhz=card['clock_mhz']
    flow=None if tag in ('c100','diag100') else [str(mhz),'build',variant]
    return dict(register_id=card['register_id'],nominal_mhz=mhz,accelerator_hz=card['accelerator_hz'],
                read_words=card['read_words'],write_words=card['write_words'],sha256_bin=card['sha256']['v21.bit.bin'],
                project_path=archive.relative_to(ROOT).as_posix(),tcl_arguments_after_workdir=flow,
                archive_instructions='Extract and open prj/'+NAME+'.xpr',
                verification='Offline implementation, STA, DRC, XML handoff, ROM ID and XSim')


def profile_for(parts,tags):
    # 逐版本收集构建、该版本测试和依赖的 RTL。没有获准的实验保留在公共证据中。
    if parts[:2]==('09_Vivado_Project','builds'):
        return [parts[2]]
    if parts[:2]==('10_Simulation','results') and len(parts)>3:
        for tag in sorted(tags,key=len,reverse=True):
            if parts[2].startswith(tag+'_'):
                return [tag]
    return []


def record(file,tags):
    rel=file.relative_to(ROOT)
    path=rel.as_posix()
    checked_path(path)
    allowed = file.suffix in ALLOWED or path in ('10_Simulation/results/RTL_COMPARE.html', '10_Simulation/results/PROTOCOL.html', '08_V21_RTL/docs/V21_源码导读.html',
                                                  '08_V21_RTL/docs/V21_缓存复用.html')
    require(allowed and not file.name.startswith('.'), 'excluded type '+path)
    require(file.suffix!='.bin' or (file.name=='v21.bit.bin' and 'handoff' in rel.parts),
            'unexpected binary '+path)
    return dict(path=path,bytes=file.stat().st_size,sha256=digest(file),profiles=profile_for(rel.parts,tags))


def data():
    tags=sorted(p.name for p in (PROJ/'builds').iterdir() if p.is_dir())
    builds={tag:release(tag) for tag in tags}
    files=[]
    for name in NAMES:
        for f in sorted((ROOT/name).rglob('*')):
            if f.is_file() and f not in (TABLE,SHA) and '__pycache__' not in f.parts:
                files.append(record(f,tags))
    return dict(schema=1,project=NAME,toolchain='Vivado 2024.2, xilinx.com:kv260_som:part0:1.4',
                scope='Relative to KV260_Industrial_AI_Vision. Empty profiles means shared files. Include DELIVERY.* in any copy.',
                builds=builds,count=len(files),total_bytes=sum(x['bytes'] for x in files),files=files)


def lines(records):
    return ''.join(r['sha256']+'  '+r['path']+'\n' for r in records)


def make():
    content=data()
    out=(json.dumps(content,ensure_ascii=False,indent=2)+'\n').encode()
    text=lines(content['files'])+sha256(out).hexdigest()+'  '+TABLE.relative_to(ROOT).as_posix()+'\n'
    TABLE.write_bytes(out)
    SHA.write_bytes(text.encode())


def check(profile,files_only):
    table=json.loads(TABLE.read_bytes())
    expect=lines(table['files'])+digest(TABLE)+'  '+TABLE.relative_to(ROOT).as_posix()+'\n'
    require(SHA.read_bytes()==expect.encode(),'manifest SHA mismatch')
    require(profile is None or profile in table['builds'],'unavailable profile')
    require(table['count']==len({r['path'] for r in table['files']})==len(table['files']),
            'duplicate or missing entries')
    require(table['total_bytes']==sum(r['bytes'] for r in table['files']),'manifest size')
    n=0
    for r in table['files']:
        if profile and r['profiles'] and profile not in r['profiles']:
            continue
        if files_only:
            print(r['path'])
        else:
            file=checked_path(r['path'])
            require(file.stat().st_size==r['bytes'] and digest(file)==r['sha256'],'changed '+r['path'])
        n+=1
    if files_only:
        for f in (TABLE,SHA):
            print(f.relative_to(ROOT).as_posix())
        return
    for tag,declared in table['builds'].items():
        if not profile or profile==tag:
            require(release(tag)==declared,'build spec changed '+tag)
    print('PASS V21_DELIVERY',profile or 'all',n,'files + two manifests')


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    choice=p.add_mutually_exclusive_group()
    choice.add_argument('--make',action='store_true')
    choice.add_argument('--check',action='store_true')
    choice.add_argument('--files',action='store_true')
    p.add_argument('--profile')
    a=p.parse_args()
    if a.make:
        require(a.profile is None,'--make covers all versions')
        make()
    check(a.profile,a.files)
