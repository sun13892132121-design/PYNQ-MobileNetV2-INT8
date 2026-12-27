"""Answer where the schedule and activations reside, using routed hierarchy and archived RTL."""
from argparse import ArgumentParser
from collections import Counter
from hashlib import sha256
from pathlib import Path
from zipfile import ZipFile
import csv
import json
import re

from dsp_map import HERE, require

SIM = HERE.parent / '10_Simulation' / 'results'
FIELDS = ('lut','logic','lutram','srl','ff','r36','r18','uram','dsp')


def digest(raw):
    return sha256(raw).hexdigest()


def parse_report(path):
    raw=path.read_bytes()
    records={}
    parents={}
    for i,line in enumerate(raw.decode('utf-8-sig').splitlines(),1):
        c=line.strip('|').split('|')
        if len(c)!=11 or not c[-1].strip().isdigit():
            continue
        instance,mod,*nums=map(str.strip,c)
        level=len(c[0])-len(c[0].lstrip())
        parent=parents[level-2] if level>1 else ''
        full=(parent+'/'+instance).lstrip('/')
        require(full not in records,full+' ambiguous path')
        parents[level]=full
        records[full]=dict(line=i,module=mod,**dict(zip(FIELDS,map(int,nums))))
    return digest(raw),records


def read_build(r):
    tag=r['name']
    build=HERE/'builds'/tag
    path=build/'reports/implemented_hierarchy.rpt'
    digest_report,records=parse_report(path)
    top='kv260_mobilenet_v21_top'
    prefix=top+'/u_platform/v21_cnn/inst/u_seq/'
    require(records[top]['r36']*2+records[top]['r18']==int(float(r['bram'])*2),tag+' BRAM')
    require(records[top]['uram']==int(r['uram']),tag+' URAM')
    ver=json.loads((SIM/(tag+'_system')/'result.json').read_bytes())
    require(ver['passed'] and ver.get('profile',tag if tag in ('c100','diag100','h100','hdiag100') else '')==tag,tag+' simulation')
    project=build/'KV260_MobileNetV2_INT8_V21.zip'
    require(digest(project.read_bytes())==r['sha256_project'],tag+' project digest')
    def source(z,name):
        raw=z.read('src/'+name)
        require(digest(raw)==ver['source_sha256'][name],tag+' RTL '+name)
        return raw.decode('utf-8-sig')
    with ZipFile(project) as z:
        rom=source(z,'v18_plan.v')
        core=source(z,'cnn_axis_wrapper.v')
        sram=source(z,'v18_scratch.v')
    seq=re.findall(r"9'd(\d+)\s*:\s*row\s*<=\s*224'h([0-9a-fA-F]{56})\s*\;",rom)
    require([int(a) for a,b in seq]==list(range(387)),tag+' ROM words')
    plan=records[prefix+'program_rom']
    require(plan['module']=='v18_plan' and plan['logic']==plan['lut'] and
            plan['logic'] and not any(plan[k] for k in ('lutram','r36','r18','uram','srl')),tag+' schedule mapping')
    desc=re.findall(r'v6_store\s*#\(\.AW\((\d+)\)\)\s*(filters|pixels[0-9])\(',core)
    instances={instance:1<<int(bits) for bits,instance in desc}
    require(len(instances)==len(desc) and len(desc) in (3,5),tag+' bank layout')
    n=int(re.search(r'begin\s*:\s*bank(4|8|16)\b',core).group(1))
    steps=sorted(s for s in instances if s.startswith('pixels'))
    data_kib=n*sum(instances[s] for s in steps)//256
    weight_kib=n*instances['filters']//256
    require((data_kib,weight_kib)==(128,32),tag+' bank capacity')
    buckets={key:[] for key in ('pixel','filter','input','kernel','scatter','scratch')}
    for j in range(n):
        for name in instances:
            k=f'u_engine/bank{n}[{j}].{name}'
            buckets['filter' if name=='filters' else 'pixel'].append(k)
    buckets['input'].append('u_engine/inputs_ram')
    buckets['kernel'].append('u_engine/kernel_ram')
    buckets['scatter'].append('u_scatter')
    buckets['scratch'].append('u_sram')
    mem={}
    verified=Counter()
    for key,names in buckets.items():
        group=Counter()
        lines=[]
        for name in names:
            entry=records[prefix+name]
            group.update({k:entry[k] for k in ('r36','r18','uram')})
            lines.append(entry['line'])
        verified.update(group)
        mem[key]=dict(**group,bram=group['r36']+group['r18']/2,lines=lines)
    for k in ('r36','r18','uram'):
        require(verified[k]==records[top][k],tag+' '+k+' attribution')
    if mem['scratch']['uram']:
        kib=int(re.search(r'BITS\s*=\s*(\d+)\*8192',sram).group(1))
        require(kib==32*mem['scratch']['uram'],tag+' scratch URAM size')
    else:
        require(sram.count('_mem [0:16383]')==2,tag+' scratch depth')
        kib=128
    return dict(report=path.relative_to(HERE).as_posix(),sha256=digest_report,plan=plan,
                banks=n,bank_depth_words=instances,bank_pixel_kib=data_kib,bank_weight_kib=weight_kib,
                scratch_kib=kib,allocation=mem,bram=float(r['bram']),uram=int(r['uram']))


def explain(records):
    lines=['# 片上存储的实际落点','',
           '[所有实例及报告行号](MEMORY_MAP.json) · [点积阵列 DSP](DSP_MAP.md) · [上板使用的时钟](CLOCK_AUDIT.md)','',
           '## 一、调度 ROM 最后用了什么','',
           '在下表收录的每个 KV260 布线结果中，分层报告把 program_rom 计入逻辑 LUT 和触发器。'
           '它的 RAMB36、RAMB18、URAM、LUTRAM 和 SRL 均为 0。'
           '这些结果来自各版实际工程。不能直接据此判断另一块板的 V20 网表。','',
           '| 工程和原始行 | 调度逻辑 LUT | 调度 FF | 分区 | 每区像素存储 | 每区权重存储 | 跨层缓存逻辑容量 |',
           '|---|---:|---:|---:|---:|---:|---:|']
    for tag,v in records.items():
        r=v['plan']
        d=v['bank_depth_words']
        require(len(set(value for name,value in d.items() if name.startswith('pixels')))==1,'pixel depths')
        lines += [f"| [{tag}]({v['report']}#L{r['line']}) | {r['logic']} | {r['ff']} | {v['banks']} | "
                  f"{len(d)-1} × {d['pixels0']} 字 | {d['filters']} 字 | {v['scratch_kib']:,} KiB |"]
    lines += ['', '以 [W16 调度表](../08_V21_RTL/tuned/w16/rtl/v18_plan.v#L4) 为例。'
              '9 位序号可以表示 512 个地址，实际明确列出 387 个 224 位条目，合计 86,688 位，即 10,836 字节。'
              '地址和形状有大量重复，常数字段、未使用字段和等价逻辑可以被优化。'
              '不能拿 86,688 直接除以单个 LUT 的存储位数去预测 Vivado 的实际逻辑面积。'
              '这里存放调度描述。完整的量化权重由 AXI 主口读取。','',
              '## 二、哪些模块消耗了 BRAM','',
              '下表按 RAMB36 等效块计数。1 个 RAMB18 算 0.5 块。URAM 单独列出。'
              '点击版本查找 u_engine，然后在它的子项里看 pixels、filters、inputs_ram 和 kernel_ram。'
              'u_scatter 和 u_sram 位于 u_engine 同一层。','',
              '| 工程 | 点积像素 | 点积权重 | 输入区 | 卷积核区 | 重排 | 跨层 BRAM | BRAM 合计 | 跨层 URAM |',
              '|---|---:|---:|---:|---:|---:|---:|---:|---:|']
    for tag,v in records.items():
        mem=v['allocation']
        row=[mem[k]['bram'] for k in ['pixel','filter','input','kernel','scatter','scratch']]
        require(sum(row)==v['bram'] and mem['scratch']['uram']==v['uram'],tag+' memory totals')
        line=mem['input']['lines'][0]
        lines += [f"| [{tag}]({v['report']}#L{line}) | "+' | '.join(f'{d:g}' for d in row+[v['bram'],v['uram']])+' |']
    lines += ['', '## 三、为什么并行度提高后容量可以不变','',
              '分区内的一个字为 32 位。每区包含独立像素存储和权重存储。'
              '所有收录的分区合起来保留 128 KiB 点积像素与 32 KiB 点积权重。此处不含输入区、卷积核区和跨层缓存。','',
              '1. B8 有 8 个分区，每区两块像素存储，每块深度 2,048 字。容量为 8 × 2 × 2,048 × 4 = 131,072 字节。'
              'B16 变为 16 × 2 × 1,024 × 4，总容量保持不变。多出来的是可以一起读的分区数。',
              '2. [W16 的像素区](../08_V21_RTL/tuned/w16/rtl/cnn_axis_wrapper.v#L564)改成 16 × 4 × 512 × 4。'
              '装载时四个字可同时进入独立存储体。点积仍然取一对像素，分组选择必须与同步读延迟对齐。'
              '同一分区的权重深度仍为 512 字。更宽的片上通路不会改变外部 HP 端口的位宽。',
              '3. [W16 跨层缓存](../08_V21_RTL/tuned/w16/rtl/v18_scratch.v#L15)每块 URAM 计 4,096 × 64 个有效位。'
              '42 块可容纳 1,344 KiB 有效数据。这里以 RTL 可寻址的数据容量计，未把未使用位和校验位算作有效载荷。','',
              '表中块数由最终实现计数。声明的字数由配套工程压缩包中的源文件读取。'
              '以 H100 为例，两块 16,384 × 32 位数组给出 128 KiB 逻辑地址空间，实际 BRAM 块数另见表。'
              '不能从等效块数直接反推对外可写空间。','',
              '## 四、自己核验','',
              '进入 09_Vivado_Project，执行下列命令。程序核对压缩包和仿真 RTL 摘要、调度行数、分区参数、每个实例的报告位置及顶层总量。'
              '增加工程后先刷新 RELEASES.csv，去掉 --check 可重新生成本页和 JSON。','',
              '~~~powershell','python -B scripts\\memory_map.py --check','~~~','']
    return '\n'.join(lines)


def main():
    p=ArgumentParser(description=__doc__)
    p.add_argument('--check',action='store_true')
    a=p.parse_args()
    with (HERE/'RELEASES.csv').open(encoding='utf-8-sig') as f:
        rows=list(csv.DictReader(f))
    records={r['name']:read_build(r) for r in rows}
    require(records and len(records)==len(rows),'missing or duplicate build')
    for name,txt in [('MEMORY_MAP.json',json.dumps(records,ensure_ascii=False,indent=2)+'\n'),
                     ('MEMORY_MAP.md',explain(records))]:
        path=HERE/name
        if a.check:
            require(path.read_bytes()==txt.encode('utf8'),'stale '+name)
        else:
            path.write_bytes(txt.encode('utf8'))
    print('PASS MEMORY_MAP',len(records),'routed designs')


if __name__=='__main__':
    main()
