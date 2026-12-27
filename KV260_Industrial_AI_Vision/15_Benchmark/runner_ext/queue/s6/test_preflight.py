"""Windows PC 上原样执行板端预检。条带调用标量夹具，拼接调用两种 zlib 方法。"""
from pathlib import Path
import sys
from types import SimpleNamespace
import argparse
import zipfile
import json
import random
from test_host import fixture
import run_s6 as r
import audit_s6 as a
sys.path.insert(0,str(r.HERE.parent/'s5'))
import test_parts as old


def main():
    p=argparse.ArgumentParser()
    p.add_argument('--zip',type=Path,required=True)
    op=p.parse_args()
    r.require(r.sha256(op.zip)==r.ZIP_SHA,'ZIP 不符')
    r.require(a.sha(r.HERE/'protocol.json')==a.PROTOCOL,'事先冻结的协议改变')
    driver=r.HERE/'run_s6.py'
    src=r.HERE/'build_s6.sh'
    for name in r.SOURCES:
        r.require((r.RUNNER/name).is_file(),'源码不存在 '+name)
    r.require(' '.join(r.SOURCES) in ' '.join(src.read_text(encoding='utf8').replace('"','').replace('$q/','queue/s6/').replace('\\\n  ',' ').split()),'构建清单顺序')
    print('Driver',r.sha256(driver),'Protocol',a.PROTOCOL)
    dll=old.setup()
    ref=a.direct_reference()
    geom=a.sizes(ref[1],ref[2])
    lut,_=old.luts()
    def frontend(*unused):
        data=r.np.empty(r.SHAPE,r.np.int8)
        return SimpleNamespace(fn=dll.kvi_dpu_bmp,lut=lut,data=data,
          cargs=(lut.ctypes.data,lut.nbytes,data.ctypes.data,data.nbytes))
    r.q.Frontend=frontend
    net,*_=fixture()
    with zipfile.ZipFile(op.zip) as z:
        rows=r.q.read_csv(r.REF/'results.csv')
        with_sm=random.Random(26021).sample(range(1760),64)
        for indices in [with_sm,list(range(1760))]:
            files=[rows[i] for i in indices]
            checks=r.stripe_check(dll,frontend(),z,files)
            tested=r.check_join(net.dll,z,files)
            a.verify_pairs(op.zip,indices,ref[2],geom,tested)
            bad=tested.copy()
            bad['vector_sha256']='0'*64
            try:
                a.verify_pairs(op.zip,indices,ref[2],geom,bad)
            except ValueError:
                pass
            else:
                raise AssertionError('故意更改拼接输入摘要应该失败')
            print(json.dumps(dict(stripes=checks,join=tested)))
    print('PASS')


if __name__=='__main__':
    main()
