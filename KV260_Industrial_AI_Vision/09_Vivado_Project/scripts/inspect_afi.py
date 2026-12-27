"""只读解析本轮 .xsa 与 .hwh。生成 AFI / PL0 的核对记录，不含任何寄存器写操作。

来源：本机 Vivado 2024.2/xsct-trim/data/system-device-tree-xlnx/device_tree/data/
  device_tree.tcl:692-761  gen_afi_node
  common_proc.tcl:6459-6512  get_afi_val、get_max_afi_val
  kernel_dtsi/2022.2/include/dt-bindings/{clock,reset}/xlnx-zynqmp-*.h
唯一使用的控制端口是 HPM0_FPD，DDR 端口为 HP0_FPD。生成器也会把未连接端口
的默认宽度放进 config-afi，因此要同时列出完整编码与实际生效位域。
"""
from pathlib import Path
from xml.etree import ElementTree as ET
from zipfile import ZipFile
from package_v21 import validate_handoff,require,digest
import json
import re
import argparse


def read_evidence(hand):
    result=validate_handoff(hand/'v21.hwh')
    with ZipFile(hand/'v21.xsa') as z:
        hwh=z.read('bd_kv260_mobilenet_v21.hwh')
        require(hwh==(hand/'v21.hwh').read_bytes(),'HWH not from this XSA')
        code=z.read('psu_init.c').decode()
        header=z.read('psu_init.h').decode()
    sys=ET.fromstring(hwh)
    ps=next(m for m in sys.iter('MODULE') if m.get('INSTANCE')=='ps')
    cfg={n.get('NAME'):n.get('VALUE') for n in ps.iter('PARAMETER')}
    resets=[p.attrib for p in ps.iter('PORT') if p.get('NAME','').startswith('pl_resetn')]
    require(len(resets)==1 and resets[0]['NAME']=='pl_resetn0' and resets[0]['POLARITY']=='ACTIVE_LOW',
            'Unexpected reset source')
    require([i for i in range(4) if cfg[f'C_PL_CLK{i}_BUF']=='TRUE']==[0],'More than PL0 enabled')
    port_fields={}
    for group,count,active in [('S',7,2),('M',3,0)]:
        flags=[int(cfg[f'PSU__USE__{group}_AXI_GP{i}']) for i in range(count)]
        require([i for i,v in enumerate(flags) if v]==[active],'Unreviewed PS port')
        port_fields[group]=[int(cfg[f'C_{group}AXIGP{i}_DATA_WIDTH']) for i in range(count)]
    # AFI slave 与 master 描述是从 PS 视角给出的。两者的宽度编码恰好相反。
    slave={128:0,64:1,32:2}
    master={128:2,64:1,32:0}
    values=[slave[w] for w in port_fields['S'] for unused in range(2)]
    w0,w1,w2=port_fields['M']
    values.extend([(master[w0]<<8)|(master[w1]<<10),master[w2]<<8])
    # XSA 含完整 PS 启动 C 文件。此处仅提取交叉证据，不运行它，也不生成 devmem 指令。
    def field(addr,mask):
        p=r'\(0X%08X,\s*(0x[0-9a-fA-F]+)U\s*,\s*(0x[0-9a-fA-F]+)U\)'%addr
        matches=[m for m in re.finditer(p,code) if int(m[1],16)&mask==mask]
        require(len(matches)==1,'Unexpected number of mask matches for '+hex(addr))
        m=matches[0]
        return dict(address='0x%08X'%addr,mask=hex(mask),value=hex(int(m[2],16)&mask),
                    source='psu_init.c:'+str(code.count('\n',0,m.start())+1))
    reset_mask=int(re.search(r'#define\s+CRF_APB_RST_FPD_TOP_AFI_FM2_RESET_MASK\s+(0x[0-9a-fA-F]+)U',header)[1],16)
    info=dict(hpm0_width=field(0xfd615000,0x300),hp0_read_width=field(0xfd380000,3),
              hp0_write_width=field(0xfd380014,3),hp0_reset=field(0xfd1a0100,reset_mask),
              pl0_boot_preset=field(0xff5e00c0,0x013f3f07))
    require(int(info['hpm0_width']['value'],16)==(values[14]&0x300)==0x200,'HPM0 field')
    require(int(info['hp0_read_width']['value'],16)==values[4]==0,'HP0 read field')
    require(int(info['hp0_write_width']['value'],16)==values[5]==0,'HP0 write field')
    require(info['hp0_reset']['value']=='0x0','HP0 reset held')
    manifest=json.loads((hand/'validated.json').read_text(encoding='utf-8'))
    legacy=int(manifest['register_id'],0) in (0x00210113,0x0021d113)
    result.update(scope='static XSA/HWH only, not live PS readback',xsa_sha256=digest(hand/'v21.xsa'),
                  resets=resets,ps_widths=port_fields,ps_afi_register_fields=info,
                  full_config_afi=', '.join('<%d %s>'%(i,str(v) if i<14 else '0x%03x'%v)
                                           for i,v in enumerate(values)),
                  kernel_2022_2={'ZYNQMP_RESET_PS_PL0':116,'ZYNQMP_RESET_AFI_FM2':8,'PL0_REF':71},
                  arena={'min_base':'0x00100000','max_base':'0x7F700000','rtl_max_base':'0x7F800000' if legacy else '0x7F700000',
                         'pmu_reserved':'0x7FF00000-0x7FFFFFFF', 'driver_guard_mandatory':True,'alignment_bytes':64,
                         'bytes':8388608,'allocation':'contiguous, verified low DMA address required'})
    return result


if __name__=='__main__':
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--build',type=Path,required=True)
    a=ap.parse_args()
    output=read_evidence(a.build/'handoff')
    (a.build/'reports/afi.json').write_text(json.dumps(output,indent=2)+'\n',encoding='ascii')
    print('PASS static AFI',output['full_config_afi'])
