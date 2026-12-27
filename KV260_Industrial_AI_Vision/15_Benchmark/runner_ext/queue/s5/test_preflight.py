"""PC 端严格复现板端 run_s5.stripe_check 调用，含前后哨兵以及跨条带检查。"""
from types import ModuleType, SimpleNamespace
import sys
import hashlib
import difflib
import json
import zipfile
import argparse
from pathlib import Path
if sys.platform == 'win32':
    sys.modules.setdefault('fcntl',ModuleType('fcntl'))
import run_s5 as r
import test_parts as parts

def main():
    p=argparse.ArgumentParser()
    p.add_argument('--zip',type=Path)
    args=p.parse_args()
    dll=parts.setup()
    lut,_=parts.luts()
    def frontend(*ignored):
        a=r.np.empty(r.SHAPE,dtype=r.np.int8)
        return SimpleNamespace(lut=lut,fn=dll.kvi_dpu_bmp,data=a,
           cargs=(lut.ctypes.data,lut.nbytes,a.ctypes.data,a.nbytes))
    r.q.Frontend=frontend
    pre=frontend()
    print('run_s5.py sha256',r.sha256(Path(r.__file__)))
    # 保留最早一次的失败证据。只反向生成已知的两行差异，不执行历史代码。
    src=Path(r.__file__).read_text(encoding='utf-8')
    old=src.replace('for section_begin,n in sorted(segments):','for offset,n in sorted(segments):').replace('require(section_begin==cursor,','require(offset==cursor,')
    r.require(src!=old,'未找到所需的两行修复')
    proof=dict(original=hashlib.sha256(old.encode()).hexdigest(),corrected=hashlib.sha256(src.encode()).hexdigest(),
       diff=''.join(difflib.unified_diff(old.splitlines(True),src.splitlines(True),fromfile='s5/run_s5.py',tofile='s5_b/run_s5.py')))
    raw=r.artificial(1,15,False,31)
    # 第一张人工图的首个三条带合并。旧测试把原始 BMP 的字节偏移用于 NHWC 输出。
    total=3; off=17+(-1)%31; guard=r.np.full(r.INPUT_SIZE+96,0xb3,dtype=r.np.uint8)
    target=guard[off:off+r.INPUT_SIZE]
    pieces=[]
    for i in (2,1,0):
        receipt=r.np.zeros(3,r.np.uint64)
        r.require(dll.ks5_part(raw,len(raw),lut.ctypes.data,lut.nbytes,target.ctypes.data,
            target.size,i,total,1,receipt.ctypes.data)==1,'测试分片')
        pieces.append((int(receipt[0]),int(receipt[1])))
    bad=sorted(pieces)[-1][0]
    def valid(x):return bool(r.np.all(guard[:x]==0xb3) and r.np.all(guard[x+r.INPUT_SIZE:]==0xb3))
    r.require(valid(off) and not valid(bad),'旧测试应当复现误判')
    proof.update(original_bmp_offsets=sorted(pieces),sensor_offset=off,stale_bmp_offset=bad,
        actual_border_preserved=valid(off),stale_check_passed=valid(bad))
    for j in [off-1,off+r.INPUT_SIZE]:
        guard[j]^=1
        r.require(not valid(off),'边界破坏必需检出')
        guard[j]^=1
    proof.update(deliberate_violations_detected=2)
    print(json.dumps(proof))
    if args.zip:
        r.require(r.sha256(args.zip)==r.ZIP_SHA,'归档摘要')
        with zipfile.ZipFile(args.zip) as archive:
            rows=r.q.read_csv(r.REF/'results.csv')
            print(json.dumps(r.stripe_check(dll,pre,archive,rows)))
    else:
        print(json.dumps(r.stripe_check(dll,pre,None,[])))
if __name__=='__main__':
    main()
