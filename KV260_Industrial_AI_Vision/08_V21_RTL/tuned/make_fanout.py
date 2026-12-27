"""在冻结的 D16 上独立保留 16 个分区的控制驱动寄存器，不改计算、握手和流水深度。"""
import argparse
from hashlib import sha256
from pathlib import Path
import json

SOURCE=Path(__file__).resolve().parent/'d16'
PARENT='93a7704d67f6e20cf3123e8448b9eb3d7c34023824038580a38c39ac2e683853'
BEFORE=b'  reg first_ram,first_in,valid_ram,valid_in;'
AFTER="""  // F16 防止等价寄存器被折成一根跨 16 个分区的控制长线。
  // 1 个共享 *_ram 驱动 16 个 *_in，每个 *_in 再驱动局部 4 个控制点。
  // 保持原先两拍时序，只限制物理共享。*_ram 本身仍可由实现工具优化。
  reg first_ram,valid_ram;
  (* DONT_TOUCH="true" *) reg first_in,valid_in;""".encode()


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--out',type=Path,required=True)
    args=p.parse_args()
    if args.out.exists():
        raise FileExistsError('Please use a new snapshot path')
    summary=(SOURCE/'stats.json').read_bytes()
    if sha256(summary).hexdigest()!=PARENT:
        raise ValueError('Unexpected D16 snapshot')
    files={}
    for name,digest in json.loads(summary)['rtl_sha256'].items():
        content=(SOURCE/'rtl'/name).read_bytes()
        if sha256(content).hexdigest()!=digest:
            raise ValueError('Changed source '+name)
        if name=='cnn_axis_wrapper.v':
            if content.count(BEFORE)!=1:
                raise ValueError('Missing PW controls')
            content=content.replace(BEFORE,AFTER)
        elif name=='v18_control.v':
            if content.count(b"32'h0021_0413")!=1:
                raise ValueError('Missing D16 ID')
            content=content.replace(b"32'h0021_0413",b"32'h0021_0513")
        files[name]=content
    hashes={name:sha256(data).hexdigest() for name,data in files.items()}
    prior=json.loads(summary)['rtl_sha256']
    if {k for k,v in hashes.items() if v!=prior[k]}!={'v18_control.v','cnn_axis_wrapper.v'}:
        raise ValueError('Unexpected changes')
    meta=dict(tag='f16',parent='d16',id='0x00210513',nominal_mhz=100,source_d16=PARENT,
              banks=16,parallel_add=True,dual_write=True,keep_first_valid=True,rtl_sha256=hashes)
    (args.out/'rtl').mkdir(parents=True)
    for name,content in files.items():
        (args.out/'rtl'/name).write_bytes(content)
    (args.out/'stats.json').write_bytes((json.dumps(meta,indent=2)+'\n').encode())
    print('PASS F16',meta['id'],hashes['cnn_axis_wrapper.v'])


if __name__=='__main__':
    main()
