"""在原 V20 P125 的固定 387 包基础上，独立生成 K26 大容量片上缓存试验版。

不使用图像或权重。输入 JSON 只含布局和统计。通过原 ROM 的全部 224 位反算核对后，
只改涉及特征图的 src、step、dst。模型计算、量化、包顺序、常量和 PS 的参数 ABI 不变。
"""
from pathlib import Path
import argparse
import copy
import hashlib
import json
import re
import shutil

ROOT=Path(__file__).resolve().parent
BASE=ROOT.parent/'rtl'
TAG=1<<31
SCHEDULE_SHA='6d29ed917fbb1bf075401abac3caa228119fe4dccda47b76d566fda100f0a542'
ROM_SHA='7a9930023189e1c81b35529799d750e88b65dc13fc39d6bc7307abc0d38b4b12'
FIELDS=[('const',24),('tail',16),('src',32),('line',16),('lines',16),('step',32),
        ('dst',32),('words',16),('mode',2),('groups',4),('pixels',15),('pitch',15)]
PROFILES={'u768':(768,'6113'), 'u1344':(1344,'7113')}


def require(ok,why):
    if not ok: raise ValueError(why)


def sha(f):
    return hashlib.sha256(f.read_bytes()).hexdigest()


def encode(p):
    """将字段从高位到低位拼接成 224 位常量。最高 4 位保留，必须为零。"""
    value=0
    for key,bits in reversed(FIELDS):
        require(0<=p[key]<1<<bits, ('overflow',key,p[key]))
        value=(value<<bits)|p[key]
    return format(value,'056x')


def allocate(buffers,kib):
    """按覆盖的节点序号求闭区间着色。写回和后续读取可重叠，所以端点相等仍算冲突。"""
    placed=[]
    for u in buffers:
        first,last=u['first'],u['last']
        if u['node']=='op000':
            # 首层的四周零边框跨帧有效，独占整片空间。
            last=48
        u['end_including_guard']=last
        u['new_addr']=u['addr']
        if u['node']=='op064':
            u['size']=80  # 19 个 INT32 + 硬件输出的最大值索引
    todo=sorted(buffers,key=lambda u:(u['node']!='op000',-u['size'],u['first']))
    for u in todo:
        if u['node']=='op064' or (kib==768 and u['node']=='op000'):
            continue
        first,last=u['first'],u['end_including_guard']
        # 先放大张量。遍历与它同时活跃的地址空间，将当前候选对齐至 64 B。
        pos=0
        for lo,hi,start,stop in sorted(placed):
            if stop<first or start>last: continue
            if pos+u['size']<=lo: break
            pos=max(pos,(hi+63)&~63)
        require(pos+u['size']<=kib*1024, ('no space',u['node']))
        u['new_addr']=TAG+pos
        placed.append((pos,pos+u['size'],first,last))
    high=max(e for _,e,_,_ in placed)
    peak=max(sum(e-b for b,e,s,t in placed if s<=i<=t) for i in range(49))
    require(high==peak,('fragmentation',high,peak))
    for i,(a,b,s,t) in enumerate(placed):
        for c,d,u,v in placed[:i]:
            require(t<u or s>v or b<=c or d<=a,'activation alias')
    return high


def write_ranges(p):
    """逐条重放 v18_scatter 的三种布局，精确检查首层留白、分通道步长和输出越界。"""
    if p['mode']==0:
        yield p['dst'],4*p['words']
    elif p['mode']==1:
        require(p['words']==p['groups']*p['pixels'],'CHW shape')
        for channel in range(4*p['groups']):
            yield p['dst']+channel*p['pitch'],p['pixels']
    else:
        require(p['mode']==2 and p['words']%128==0 and p['node']=='op000','stem shape')
        for row in range(p['words']//128):
            yield p['dst']+row*520,512


def remap(schedule,kib):
    old=schedule['packets']
    packets=copy.deepcopy(old)
    buffers=copy.deepcopy(schedule['buffers'])
    require(len(packets)==387 and len(buffers)==48,'unexpected graph')
    peak=allocate(buffers,kib)
    table={u['node']:u for u in buffers}
    # 每个字节用 0 或 1 记录。0 表示尚未写入的字节。边界区单独核对。
    written={u['node']:bytearray(u['size']) for u in buffers}
    counts=dict(ddr_read=0,ddr_write=0,local_read=0,local_write=0)
    for p in packets:
        key=p['node']
        u=table[key]
        counts['ddr_read']+=4*(16+p['tail'])
        # 每条命令的源地址由 src + j*step 表示；残差第二输入允许 32 位回绕。
        src=[]
        for j in range(p['lines']):
            a=(p['src']+j*p['step'])&0xffffffff
            nbytes=4*p['line']
            if key=='op000':
                require(0<=a and a+nbytes<=257*257*4,'input overrun')
                b=a
            else:
                owners=[v for v in buffers
                        if v['first']<u['first']<=v['last'] and v['addr']<=a and a+nbytes<=v['addr']+v['size']]
                require(len(owners)==1,('source lifetime',key,hex(a),owners))
                v=owners[0]
                off=a-v['addr']
                if v['node']!='op000':
                    require(0 not in written[v['node']][off:off+nbytes],('read before write',key))
                b=v['new_addr']+off
            require(b%4==0 and nbytes!=0,'read alignment')
            src.append(b)
            counts['local_read' if b>=TAG else 'ddr_read']+=nbytes
        if src:
            p['src']=src[0]
            if len(src)>1:
                p['step']=(src[1]-src[0])&0xffffffff
                require(all(((src[0]+j*p['step'])&0xffffffff)==a for j,a in enumerate(src)),'non-affine source')
        p['dst']=u['new_addr']+p['dst']-u['addr']
        for a,n in write_ranges(p):
            off=a-u['new_addr']
            require(a%4==0 and n%4==0 and 0<=off and off+n<=u['size'], ('write overrun',key))
            require(1 not in written[key][off:off+n],('overlapping writes',key))
            written[key][off:off+n]=b'\1'*n
            counts['local_write' if a>=TAG else 'ddr_write']+=n
    for u in buffers:
        k=u['node']
        if k=='op000':
            # 8 张 130×130 的四通道图，每行写中间 128 个像素。边框只能由预清零提供。
            row=bytes(4)+b'\1'*512+bytes(4)
            require(written[k]==(bytes(520)+row*128+bytes(520))*8,'stem padding overwritten')
        else:
            require(0 not in written[k], ('partially written output',k))
    require(sum(counts.values())==12492220,'logical traffic changed')
    require((counts['ddr_read'],counts['ddr_write'])==
            ((3429740,524368) if kib==768 else (2888940,80)),'external traffic mismatch')
    return packets,buffers,peak,counts


def generate(schedule_path,variant,output):
    require(sha(schedule_path)==SCHEDULE_SHA and sha(BASE/'v18_plan.v')==ROM_SHA,'unverified V20 inputs')
    require(not output.exists(),'use a new destination')
    original=json.loads(schedule_path.read_bytes())
    kib,code=PROFILES[variant]
    packets,buffers,peak,counts=remap(original,kib)
    changes=0
    def rewrite(m):
        nonlocal changes
        i=int(m[1])
        require(i==changes and m[2]==encode(original['packets'][i]), ('bad original encoding',i))
        changes+=1
        return "9'd%d: row <= 224'h%s;"%(i,encode(packets[i]))
    rom=(BASE/'v18_plan.v').read_text(encoding='utf-8')
    rom=re.sub(r"9'd([0-9]+): row <= 224'h([0-9a-f]{56});",rewrite,rom)
    require(changes==387,'not all descriptors regenerated')
    rom=rom.replace('tools/compile_graph.py','08_V21_RTL/uram/make_uram.py')
    ram=(ROOT/'v18_scratch.v.in').read_text(encoding='utf-8').replace('@SIZE@',str(kib))
    ram=ram.replace('@PIPE@','4').replace('@CLEAR@',str(int(kib==1344)))
    # 地址标签保留 bit31。19 位字序号覆盖到 2 MiB，真实可用范围按分配表进一步收紧。
    seq=(BASE/'v18_sequencer.v').read_text(encoding='utf-8')
    for src,dst in [
        ('wire ram_pair;','wire ram_pair,ram_initialized;'),
        ('v18_scratch u_sram(','v18_scratch u_sram(\n        .initialized(ram_initialized),'),
        ('.r_index(request[16:2])','.r_index(request[20:2])'),
        ('.w_index(sc_addr[16:2])','.w_index(sc_addr[20:2])'),
        ('end else state<=FETCH;', 'end else if(ram_initialized) state<=FETCH; // cold zero fill completes before the first request')
    ]:
        require(seq.count(src)==1,'unexpected sequencer fragment '+src)
        seq=seq.replace(src,dst)
    ctrl=(BASE/'v18_control.v').read_text(encoding='utf-8')
    require(ctrl.count("32'h0021_1113")==1,'unexpected control ID')
    ctrl=ctrl.replace("32'h0021_1113","32'h0021_"+code)
    dest=output/'rtl'
    dest.mkdir(parents=True)
    replacements={'v18_plan.v':rom,'v18_sequencer.v':seq,'v18_control.v':ctrl,'v18_scratch.v':ram}
    for f in sorted(BASE.glob('*.v')):
        if f.name in replacements:
            (dest/f.name).write_bytes(replacements[f.name].encode('utf-8'))
        else:
            shutil.copyfile(f,dest/f.name)
    manifest=dict(profile=variant,hardware_id='0x0021'+code,nominal_mhz=100,cache_bytes=kib*1024,
                  high_water_bytes=peak,cold_clear_cycles=67600 if kib==1344 else 0,
                  source_schedule_sha256=SCHEDULE_SHA,baseline_rom_sha256=ROM_SHA,
                  rtl_sha256={f.name:sha(f) for f in sorted(dest.glob('*.v'))},
                  n_packets=len(packets),n_buffers=len(buffers),traffic_bytes=counts,
                  arena_bytes=8388608,output_offset=0x41000,parameter_offset=0x42000,
                  buffers=buffers,packets=packets)
    (output/'schedule.json').write_bytes((json.dumps(manifest,indent=2)+'\n').encode())
    print(variant,'packed',peak,'bytes, port traffic',counts,'ID',manifest['hardware_id'])


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--v20',type=Path,required=True)
    parser.add_argument('--profile',required=True,choices=tuple(PROFILES))
    parser.add_argument('--out',type=Path,required=True)
    a=parser.parse_args()
    generate(a.v20/'experiments/b/out_b/results/schedule.json',a.profile,a.out)
