"""读取 AMD 3.0 项目镜像中的两个 include 树并核对头文件，不复制 SDK。"""
from pathlib import Path
import os,tarfile,hashlib,json

BASE=Path(__file__).resolve().parents[1]
PREFIX=('usr/include/','opt/vitis_ai/conda/envs/vitis-ai-pytorch/include/')
FILES={
    'vart/runner.hpp':('b9896be1851c197b9ab5fce4bd85aa7712e0b7f07db7c855b20cc803d3dc4657',
        {'create_runner_with_attrs':95,'execute_async':127,'wait':146}),
    'vart/runner_ext.hpp':('1fc031705d2d3b041f17430172320b0831363146709a64387b3c0d6ee8003dae',
        {'create_runner':38,'get_inputs':46,'get_outputs':51}),
    'vart/tensor_buffer.hpp':('e5f6ff38156e1531599b17b1ff06598f30ef9297b214755c0a475f20faf71e9a',
        {'data':95,'get_location':101,'sync_for_read':121,'sync_for_write':128,
         'copy_from_host':136,'copy_to_host':145,'get_tensor':153}),
    'xir/attrs/attrs.hpp':('f3ec2b152ef5306c8e9a5267e309e7f0d12ba5c5292c44e9a2631371c442096d',
        {'create':45,'set_attr':82}),
    'xir/tensor/tensor.hpp':('fac6707e23591e6fb2d41016ada120c3c1383936c7c3b4e3451fc0a38a20c37f',
        {'get_shape':124,'get_data_type':176,'get_data_size':195})}


def check():
    store=Path(os.environ['VAI_CACHE'])/'vm/root.tar'
    expected={folder+key:key for key in FILES for folder in PREFIX}
    found=set()
    with tarfile.open(store,'r:') as archive:
        while True:
            item=archive.next()
            if item is None:break
            archive.members.clear()
            name=expected.get(item.name)
            if name is None:continue
            if not item.isfile() or item.size>16384 or item.name in found:
                raise ValueError('SDK header type or size: '+item.name)
            payload=archive.extractfile(item).read()
            digest=hashlib.sha256(payload).hexdigest()
            known,methods=FILES[name]
            if digest!=known:raise ValueError('SDK revision: '+item.name)
            lines=payload.decode('utf-8').splitlines()
            for method,i in methods.items():
                if method+'(' not in lines[i-1]:raise ValueError(method)
            found.add(item.name)
            if len(found)==len(expected):break
    if found!=set(expected):raise ValueError('SDK archive incomplete')
    output=dict(note='Host x86-64 Vitis AI 3.0 CPU SDK headers, not a board ABI or execution test.',
                prefixes=PREFIX,headers={k:dict(sha256=digest,lines=lines) for k,(digest,lines) in FILES.items()})
    dest=BASE/'reports/vart_headers.json'
    text=json.dumps(output,indent=2)+'\n'
    if dest.exists() and dest.read_text(encoding='utf8')!=text:raise ValueError('existing SDK proof differs')
    dest.write_text(text,encoding='utf8')
    print('Two SDK include trees,',len(FILES),'identical header pairs,',
          sum(len(lines) for _,lines in FILES.values()),'line references per tree')


if __name__=='__main__':check()
