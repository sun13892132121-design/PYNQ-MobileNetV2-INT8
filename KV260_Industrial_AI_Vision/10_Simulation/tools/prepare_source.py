"""在跑 Vivado 前建立只用于功能仿真的对应频率快照。

频率变化只修改只读 ID 字段，MMCM 仍由 Vivado 独立搭建和验证。最终必须用离线准入卡
把这份仿真快照与 Vivado 构建时拷入的 14 份计算与控制 RTL 逐个字节摘要核对。
"""
from hashlib import sha256
from pathlib import Path
import argparse
import json

ROOT=Path(__file__).resolve().parents[2]
RTL=ROOT/'08_V21_RTL'
PLANS=ROOT/'09_Vivado_Project/profiles.json'


def source(snapshot):
    if snapshot.startswith('b'):
        return RTL/'banks'/snapshot/'rtl'
    if snapshot.startswith('u'):
        return RTL/'uram'/snapshot/'rtl'
    if snapshot.startswith(('r','p','m','k','a','d','f','s','w','t')):
        return RTL/'tuned'/snapshot/'rtl'
    if snapshot=='h100':
        return RTL/'rtl'
    raise ValueError('No source snapshot for this profile')


def make(profile,dst):
    plans=json.loads(PLANS.read_bytes())['planned']
    if dst.exists() or profile not in plans:
        raise ValueError('Select a known target and a new destination')
    target=plans[profile]
    if target['diag'] or target['dma_guard']!='hardened':
        raise ValueError('For historical or diagnostic profiles use the archived project')
    parent=profile.split('_')[0] if not profile.startswith('h') else 'h100'
    src=source(parent)
    inputs=sorted(src.glob('*.v'))
    if len(inputs)!=15:
        raise ValueError('Missing sources')
    def code(name):
        return ("32'h0021_%04X"%(plans[name]['id'] & 0xffff)).encode('ascii')
    dst.mkdir(parents=True)
    hashes={}
    for path in inputs:
        value=path.read_bytes()
        if path.name=='v18_control.v':
            if value.count(code(parent))!=1:
                raise ValueError('Unexpected register ID')
            value=value.replace(code(parent),code(profile))
        (dst/path.name).write_bytes(value)
        hashes[path.name]=sha256(value).hexdigest()
    print('PASS simulation sources',profile,target['register_id'],hashes['v18_control.v'])


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--profile',required=True)
    p.add_argument('--out',type=Path,required=True)
    a=p.parse_args()
    make(a.profile,a.out)
