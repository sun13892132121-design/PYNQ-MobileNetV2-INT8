"""直接解码 Verilog ROM 并独立重算主口的 AXI 命令数、传输长度和低地址范围。

不依赖模型图、权重、图像、Vivado、板卡或调度生成器。用于演示如何从 ROM 追踪
一个图像的传输，校验 64 字节与 128 字节对齐的区别，防止移植时误用高物理地址。
"""
from collections import Counter
from pathlib import Path
import csv
import hashlib
import json
import re

ROOT = Path(__file__).resolve().parents[1]
SIM = ROOT.parent / '10_Simulation' / 'results'
FIELDS = [('const',24),('tail',16),('src',32),('line',16),('lines',16),('step',32),
          ('dst',32),('words',16),('mode',2),('groups',4),('pixels',15),('pitch',15)]
TAG = 1 << 31
ARENA = 8 << 20
DDRCUT = 0x7ff00000
OUT = 0x41000
WEIGHTS = 0x42000
INPUT_LEN = 257*257*4
PARAM_LEN = 2631936


def require(ok, why):
    if not ok:
        raise ValueError(why)


def decode(path):
    # 同步 ROM 中的十进制编号必须依次为 0..386，默认项不能冒充合法描述符。
    expr = r"9'd(\d+):\s+row\s*<=\s*224'h([0-9a-fA-F]{56});\s*//\s*(op\d+)"
    rows = re.findall(expr, path.read_text(encoding='utf-8-sig'))
    require(len(rows)==387, 'ROM size')
    for index, (number, code, node) in enumerate(rows):
        require(index==int(number), 'non-contiguous packet index')
        bits = int(code,16)
        pkt = dict(number=index, node=node)
        for name, width in FIELDS:
            pkt[name] = bits & ((1<<width)-1)
            bits >>= width
        require(bits==0,'unknown reserved bits')
        yield pkt


def segments(p):
    # 与硬件一样，地址和步幅的单位是字节，长度转换为 32 位有效字。
    if p['lines']:
        yield 'header', p['const'], 16
        for i in range(p['lines']):
            yield 'input', (p['src'] + i*p['step']) & 0xffffffff, p['line']
        if p['tail']:
            yield 'params', p['const']+64, p['tail']
    else:
        yield 'header_params', p['const'], 16+p['tail']
    if p['mode']==0:
        yield 'write', p['dst'], p['words']
    elif p['mode']==1:
        # CHW 重排的每个平面包含 pixels 个字节。每次只写其中一个平面。
        require(p['pixels']%4==0 and p['words']==p['pixels']*p['groups'], 'bad CHW')
        # Scatter 两页轮换，单页最多容纳 1,024 个 HWC4 字。每页切为四个 CHW 写命令。
        for group in range(p['groups']):
            for offset in range(0,p['pixels'],1024):
                count = min(1024,p['pixels']-offset)
                for lane in range(4):
                    yield 'write', p['dst']+(4*group+lane)*p['pitch']+offset, count//4
    else:
        # 首层每行写 128 个 32 位字。每个区间之间保留两个 32 位零像素。
        require(p['mode']==2 and p['node']=='op000' and p['words']%128==0, 'bad stem')
        for row in range(p['words']//128):
            yield 'write', p['dst']+row*520, 128


def transfers(packet, base, cache, all_local):
    c = Counter()
    for role, address, words in segments(packet):
        write = role=='write'
        key = 'write' if write else 'read'
        require(address%4==0 and 1<=words<=65536, 'bad scalar command')
        end = address + 4*words
        if address & TAG:
            require(role in ('input','write') and TAG <= address < end <= TAG+cache,
                    ('SRAM range', packet['number'], role, address, end))
            c['local_'+key+'_words'] += words
            continue
        if role in ('header','params','header_params'):
            require(WEIGHTS <= address < end <= WEIGHTS+PARAM_LEN, 'parameter range')
        elif packet['node']=='op000' and not write:
            require(0 <= address < end <= INPUT_LEN, 'unexpected first layer input')
        elif packet['node']=='op064' and write:
            require(address==OUT and end==OUT+80, 'expected exactly 80 output bytes')
        else:
            require(not all_local and 0x300000<=address<end<=ARENA, 'activation in DDR')
        # 传输对齐到 64 位边界。掩码只影响有效字节，不影响每条 64 位总线拍的地址。
        start = (base + address) & ~7
        stop = (base + end + 7) & ~7
        require(base <= start < stop <= base+ARENA <= DDRCUT, 'outside DMA area or PMU alias')
        c[key+'_words'] += words
        c[key+'_beats'] += (stop-start)//8
        c[key+'_cmds'] += 1
        # 读写引擎按 128 字节边界切段，上限 16 拍。128 整除 4096，必不会跨 4 KiB。
        while start < stop:
            last = min(stop, (start | 127)+1)
            require(0 < last-start <= 128 and start>>12==(last-1)>>12, 'burst crosses page')
            c['AW' if write else 'AR'] += 1
            start = last
    return c


def main():
    # h100 的固定位宽为 128 KiB。另两种 ROM 重新布局到 768 或 1344 KiB。
    stats, rows = {}, []
    for tag, p, kib in (('h100','rtl',128),('u768','uram/u768/rtl',768),
                        ('u1344','uram/u1344/rtl',1344)):
        path = ROOT/p/'v18_plan.v'
        packets = list(decode(path))
        case = dict(sha256=hashlib.sha256(path.read_bytes()).hexdigest(), checks={})
        stats[tag] = case
        # 所有准许的物理基址都按 64 B 对齐，模 128 只有 0、64 两种值，
        # 因此三组测试覆盖最小值、最大值和最高地址附近的另一种突发余数。
        for base in [0x00100000, 0x7f6fffc0, 0x7f700000]:
            c = Counter()
            for pkt in packets:
                sub = transfers(pkt,base,kib*1024,tag=='u1344')
                if base==0x7f700000:
                    rows.append(dict(tag=tag, **pkt, **{k:sub[k] for k in (
                        'read_words','write_words','local_read_words','local_write_words',
                        'read_beats','write_beats','AR','AW','read_cmds','write_cmds')}))
                c.update(sub)
            require(c['read_words']+c['local_read_words']==1961051 and
                    c['write_words']+c['local_write_words']==1162004, 'stream length')
            case['checks'][f'0x{base:08X}'] = dict(c)
        require(case['checks']['0x7F700000']==case['checks']['0x00100000'],'base changed counters')
        # 台架使用最高合法物理基地址。对照独立 RTL 记分板，逐项复核命令与传输拍。
        ev = json.loads((SIM/(tag+'_system')/'result.json').read_text(encoding='utf-8'))
        require(ev['passed'] and ev['source_sha256']['v18_plan.v']==case['sha256'], 'wrong simulation')
        frame = ev['tests']['frame']
        rtl = {**frame['counters'],**frame['traffic']}
        for field in ('read_words','write_words','AR','AW','read_beats','write_beats','read_cmds','write_cmds'):
            require(c[field]==rtl[field], (tag,field,c[field],rtl[field]))
        print('PASS',tag,'ROM packets',len(packets),'AR/AW',c['AR'],c['AW'])
    out = ROOT/'analysis'
    (out/'rom_apertures.json').write_bytes((json.dumps(stats,indent=2)+'\n').encode())
    with (out/'rom_transactions.csv').open('w',encoding='utf-8',newline='') as f:
        writer=csv.DictWriter(f,fieldnames=list(rows[0]),lineterminator='\n')
        writer.writeheader()
        writer.writerows(rows)


if __name__=='__main__':
    main()
