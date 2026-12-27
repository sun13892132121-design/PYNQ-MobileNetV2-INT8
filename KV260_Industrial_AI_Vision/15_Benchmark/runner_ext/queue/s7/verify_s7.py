"""只读复查 S7 的源码、板测记录及页面。无需板卡，不改动已归档结果。"""
import argparse
import hashlib
import json
import re
from pathlib import Path
import study as s
import audit_s7 as a
import episodes
import input_mix
import runner_breakdown
import telemetry_check
import order_study
import source_reader

HERE=s.HERE
ROOT=HERE.parents[3]
check=s.check


def digest(p):
    h=hashlib.sha256()
    with p.open('rb') as f:
        for piece in iter(lambda:f.read(1024*1024),b''):
            h.update(piece)
    return h.hexdigest()


def verify_files():
    index=HERE/'TRANSFER_FILES.txt'
    table=HERE/'TRANSFER_SHA256.txt'
    names=index.read_text(encoding='utf8').splitlines()
    manifest=table.read_text(encoding='utf8').splitlines()
    check(names==sorted(set(names)),'清单重复或乱序')
    expected={index.relative_to(ROOT).as_posix(),table.relative_to(ROOT).as_posix()}
    for entry in manifest:
        null=entry.split('  ',1)
        check(len(null)==2,'摘要表格式')
        hx,name=null
        check(re.fullmatch('[0-9a-f]{64}',hx) and name not in expected,'重复摘要或摘要格式')
        f=(ROOT/name).resolve()
        check(f.is_relative_to(ROOT) and f.relative_to(ROOT).as_posix()==name and f.is_file(),'清单文件 '+name)
        check(digest(f)==hx,'文件发生改变 '+name)
        expected.add(name)
    check(names==sorted(expected),'清单和摘要集不一致')
    return len(names)


def verify_report(tag,archive):
    old=s.read(HERE/'audit'/(tag+'.json'))
    check(old['run']==tag and old['local_zip_checked'] is True,'交付资料须有首次完整校验')
    data=a.verify(s.SOURCES/tag,archive)
    # 缺少公司原图的副本只核对之前已有的完整审计，不能由本次补出原图证据。
    if archive is None:
        check(data['local_zip_checked'] is False,'未提供原图')
        old['local_zip_checked']=False
    a.compare_immutable(old,data)
    return data['scores']


def page(filename,element):
    t=(HERE/filename).read_text(encoding='utf8')
    return json.loads(t.split('id="'+element+'"',1)[1].split('>',1)[1].split('</script>',1)[0])


def verify_pages(groups,archive):
    names=['s7_full'+str(g) for g in groups]
    meta,vals=s.summarize(names,*s.reference())
    main=s.read(HERE/'audit/study.json')
    a.compare_immutable({k:v for k,v in main.items() if k!='title'},meta)
    chart=page('paired.html','input')
    a.compare_immutable(chart,dict(**main,cases=vals))
    order=order_study.compute(meta,vals)
    a.compare_immutable(s.read(HERE/'audit/stability.json'),order)
    check(order_study.svg(order).strip()==(HERE/'nearby.svg').read_text(encoding='utf8').strip(),'位置图变化')
    size,points=input_mix.process(archive)
    a.compare_immutable(page('input_mix.html','input'),{**size,**points})
    ep,items,neighbours=episodes.collect()
    timeline=page('episodes.html','raw')
    a.compare_immutable(timeline,dict(header=episodes.title(ep),names=episodes.NAMES,
         fields=[k+'_us' for k in episodes.STAGES],items=items,around=neighbours,**ep))
    a.compare_immutable(s.read(HERE/'audit/episodes.json'),ep)
    calls,events=runner_breakdown.sources()
    a.compare_immutable(s.read(HERE/'audit/calls.json'),calls)
    rows=[]
    for version,tag in [('s6','s6_full1'),('s6','s6_rates1')]+[('s7',f) for f in names]:
        z=s.read(HERE.parent/version/'audit'/(tag+'.json'))
        raw=s.SOURCES/tag
        check(z['summary_sha256']==digest(raw/'summary.json') and z['local_zip_checked'],'功耗数据摘要')
        full=s.read(raw/'summary.json')['passes']
        check(len(full)==len(z['passes']),'功耗轮次')
        for record,stamp in zip(full,z['passes']):
            rows.append(telemetry_check.one(raw,version,record,stamp))
    a.compare_immutable(s.read(HERE/'audit/telemetry_check.json'),telemetry_check.pool(rows))
    print('S7_PAGES_OK',len(vals),'pairs',len(items),'clusters',len(events),'call flags',
          len(rows),'telemetry windows',len(size['routes'])*input_mix.N,'serial records')


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--zip',type=Path,help='原始测试 ZIP，提供时复核原图、CRC、条带及输入值')
    p.add_argument('--files-only',action='store_true',help='只作清单摘要核对')
    args=p.parse_args()
    check(not (args.zip and args.files_only),'二选一')
    files=verify_files()
    print('S7_FILES_OK',files,digest(HERE/'TRANSFER_SHA256.txt'))
    if args.files_only:return
    groups=s.read(HERE/'audit/study.json')['groups']
    check(groups==list(range(1,len(groups)+1)) and 1<=len(groups)<=3,'组号')
    smoke=verify_report('s7_sm',args.zip)
    full=sum(verify_report('s7_full'+str(g),args.zip) for g in groups)
    check(full==len(groups)*4*1760*19 and smoke==64*2*19,'核验数量')
    verify_pages(groups,args.zip)
    # 再次读取板上源码摘要，逐行核对 11 份批注副本和嵌入的离线页，无需浏览器。
    source_reader.generate(write=False)
    print('S7_RELEASE_OK',len(groups),'groups',smoke,'smoke scores',full,'full scores',
          'source ZIP rechecked' if args.zip else 'source ZIP not supplied for this pass')


if __name__=='__main__':
    main()
