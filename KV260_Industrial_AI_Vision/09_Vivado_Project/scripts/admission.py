"""提供固件与驱动的离线对照信息。未实现的候选只列计划，不产生通过卡片。

软件必须独立校验固件摘要、板上 ID、启动时钟、内存范围及 DMA 所有权。
这里的离线检查不能证明当前板卡允许重配置，也不能替代上板验证。
"""
from pathlib import Path
import argparse
import json
from package_v21 import require,digest,validate_handoff,check_impl

PROJECT=Path(__file__).resolve().parents[1]
SIM=PROJECT.parent/'10_Simulation/results'
IDS={
 'c100':(0x00210113,100), 'diag100':(0x0021D113,100),
 'h100':(0x00211113,100), 'hdiag100':(0x0021E113,100), 'h125':(0x00212113,125),
 'h150':(0x00213113,150), 'h166':(0x00214113,166.667),'h200':(0x00215113,200),
 'u768':(0x00216113,100), 'u1344':(0x00217113,100),
 'u1344_125':(0x00218113,125), 'u1344_150':(0x00219113,150),
 'b8':(0x00210813,100), 'b8_125':(0x00211813,125), 'b8_150':(0x00212813,150),
 'b16':(0x00210A13,100), 'b16_125':(0x00211A13,125), 'b16_150':(0x00212A13,150),
 'r16':(0x00210B13,100),
 'r16_125':(0x00211B13,125),
 'r16_150':(0x00212B13,150),
 'r16_166':(0x00213B13,166.667),
 'p16':(0x00210C13,100),
 'p16_125':(0x00211C13,125),
 'p16_150':(0x00212C13,150),
 'p16_166':(0x00213C13,166.667),
 'm16':(0x00210D13,100),
 'm16_125':(0x00211D13,125),
 'm16_150':(0x00212D13,150),
 'm16_166':(0x00213D13,166.667),
 'k16':(0x00210E13,100),
 'k16_125':(0x00211E13,125),
 'k16_150':(0x00212E13,150),
 'k16_166':(0x00213E13,166.667),
 'a16':(0x00210F13,100),
 'a16_125':(0x00211F13,125),
 'a16_150':(0x00212F13,150),
 'a16_166':(0x00213F13,166.667),
 'd16':(0x00210413,100),
 'd16_125':(0x00211413,125),
 'd16_150':(0x00212413,150),
 'd16_166':(0x00213413,166.667),
 'f16':(0x00210513,100),
 'f16_125':(0x00211513,125),
 'f16_150':(0x00212513,150),
 'f16_166':(0x00213513,166.667),
 's16':(0x00210613,100),
 's16_125':(0x00211613,125),
 's16_150':(0x00212613,150),
 's16_166':(0x00213613,166.667),
 'w16':(0x00210713,100),
 't16':(0x00210913,100),
 'w16_125':(0x00211713,125),
 't16_125':(0x00211913,125),
 'w16_150':(0x00212713,150),
 't16_150':(0x00212913,150),
 'w16_166':(0x00213713,166.667),
 't16_166':(0x00213913,166.667),
}


def template(tag):
    register_id,mhz=IDS[tag]
    if tag.startswith(('u1344','b8','b16','r16','p16','m16','k16','a16','d16','f16','s16','w16','t16')):
        read,write=722235,20
    elif tag=='u768':
        read,write=857435,131092
    else:
        read,write=1584475,856084
    return dict(tag=tag,id=register_id,register_id=f'0x{register_id:08X}',clock_mhz=mhz,
                pl0_nominal_mhz=100,mmcm=mhz!=100,diag='diag' in tag,packets=387,
                read_words=read,write_words=write,arena_bytes=8388608,base_min=0x100000,base_max=0x7f700000,
                alignment=64,control_phys=0xa0000000,control_size=4096,input_bytes=264196,output_offset=0x41000,
                output_bytes=80,parameters_offset=0x42000,parameters_bytes=2631936,
                parameter_sha256='350b3a9394a91904ea1c9d94e3d57d7563148123334bff83c8384bddb8542f65',
                dma_guard='legacy' if tag in ('c100','diag100') else 'hardened')


def card(tag):
    """匹配工程、RTL 与仿真后发出离线卡片。任何未通过的检查均抛出异常。"""
    root=PROJECT/'builds'/tag
    hand=root/'handoff'
    meta=json.loads((hand/'validated.json').read_bytes())
    spec=template(tag)
    require(meta['register_id']==spec['register_id'],'wrong hardware ID')
    require(meta['pl_binary_bytes']==(hand/'v21.bit.bin').stat().st_size==7797692,'wrong PL length')
    clocks=validate_handoff(hand/'v21.hwh')
    require(abs(clocks['accelerator_hz']*1e-6-spec['clock_mhz'])<0.1,'incorrect clock')
    require((clocks['clock_source']!='ps/pl_clk0')==spec['mmcm'],'wrong clock path')
    if spec['dma_guard']=='hardened':
        require(meta['frame_transfer_words']==dict(read=spec['read_words'],write=spec['write_words']),'wrong DDR counts')
        require(meta['dma_guard']=='hardened','guard missing')
    for name,value in meta['artifact_sha256'].items():
        require(digest(hand/name)==value,'hash changed '+name)
    afi=root/'reports/afi.json'
    require(json.loads(afi.read_bytes())['xsa_sha256']==digest(hand/'v21.xsa'),'AFI verification missing')
    timing=check_impl(root)
    for test in ['system']+(['layers'] if spec['diag'] else []):
        folder=SIM/(tag+'_'+test)
        replay=json.loads((folder/'result.json').read_bytes())
        require(replay['passed'],'XSim did not pass')
        keys=[name for name in meta['rtl_sha256'] if name!='kv260_mobilenet_v21_top.v']
        require(len(keys)==14 and all(replay['source_sha256'][name]==meta['rtl_sha256'][name] for name in keys),
                'RTL bytes differ from implementation')
        for name,record in replay['tests'].items():
            require(digest(folder/(name+'.log'))==record['log_sha256'],'XSim evidence changed')
        if test=='system':
            event=replay['tests']['frame']
            r=event['counters']
            if tag.startswith(('w16','t16')):
                require(event.get('quad_words')==940544 and event.get('quad_packets')==53,'invalid W16 rollout')
            require(event['node_count']==48 and event['matched_score_and_index_words']==20,'incomplete frame')
            require(r['read_words']==spec['read_words'] and r['write_words']==spec['write_words'],'frame counts')
        else:
            require('diagnostic' in replay['tests'],'missing diagnostic test')
    spec.update(offline_verified=True,scope='file, STA, HWH, AFI and RTL verification only',
                pl0_hz=clocks['pl0_hz'],accelerator_hz=clocks['accelerator_hz'],
                sha256=meta['artifact_sha256'],validated_sha256=digest(hand/'validated.json'),
                pl_binary_bytes=meta['pl_binary_bytes'],**timing)
    return spec


def dump(where,data):
    where.write_bytes((json.dumps(data,indent=2)+'\n').encode('utf-8'))


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--profile',choices=tuple(IDS))
    p.add_argument('--list',action='store_true')
    args=p.parse_args()
    if args.list:
        dump(PROJECT/'profiles.json',dict(scope='planned profiles only, loading requires separate approval',
                                        planned={tag:template(tag) for tag in IDS}))
    if args.profile:
        item=card(args.profile)
        dump(PROJECT/'builds'/args.profile/'offline_card.json',item)
        print('PASS offline',item['tag'],item['register_id'],item['clock_mhz'],item['read_words'],item['write_words'])
