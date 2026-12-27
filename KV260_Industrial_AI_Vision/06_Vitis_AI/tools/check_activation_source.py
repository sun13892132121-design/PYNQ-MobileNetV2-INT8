"""只读检查官方工具链根文件系统中的 PyTorch HSwish 执行与图导出版本，不导入或运行 SDK。"""
from pathlib import Path
import os, tarfile, hashlib, json

BASE=Path(__file__).resolve().parents[1]
EXPECTED={
    'pytorch_nndct/nn/modules/hardswish.py':('c08a3c47586f71fa293a22e65b31dc5016d6668325b05c32252794134c33b8b7',
        {'forward':'def forward(self, input)','explicit_rounding':'output = fake_quantize_per_tensor(output, scale_inv=128'}),
    'nndct_shared/compile/xop_creator.py':('7d39d413958e15bef96b0d82808f013b4b5857fa52fa375d0b95fb6499a4f62b',
        {'converter':'def hswish(', 'conditional':'if quant_config and node.name in quant_config[', 'gate_fixed':'mul_fixed_op = xgraph.create_normal_op'})
}


def audit():
    root=Path(os.environ['VAI_CACHE'])/'vm/root.tar'
    found={}
    with tarfile.open(root,'r:') as archive:
        while True:
            item=archive.next()
            if item is None:break
            archive.members.clear()
            if not item.isfile() or 'envs/vitis-ai-pytorch/lib/python3.7/site-packages/' not in item.name:continue
            name=item.name.split('python3.7/site-packages/')[-1]
            if name not in EXPECTED:continue
            if item.size>128*1024: raise ValueError('Unexpected SDK file size')
            body=archive.extractfile(item).read()
            actual=hashlib.sha256(body).hexdigest()
            digest,parts=EXPECTED[name]
            if actual!=digest:raise ValueError('Different SDK content '+item.name+' '+actual)
            lines=body.decode('utf8').splitlines()
            start=0
            hits={}
            for key,token in parts.items():
                start=next(i for i in range(start,len(lines)) if token in lines[i])
                hits[key]=start+1
            evidence=dict(path=item.name,sha256=actual,line_numbers=hits)
            if name in found and found[name]!=evidence:
                raise ValueError('Multiple SDK source versions')
            found[name]=evidence
    if set(found)!=set(EXPECTED):
        raise ValueError('Incomplete SDK evidence '+str(list(found)))
    target=BASE/'reports/public_detectors/activation_sources.json'
    text=json.dumps(found,indent=2)+'\n'
    if target.exists() and target.read_text(encoding='utf8')!=text:raise ValueError('existing evidence mismatch')
    target.write_text(text,encoding='utf8')
    print(text)


if __name__=='__main__':audit()
