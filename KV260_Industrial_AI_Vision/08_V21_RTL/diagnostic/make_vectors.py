"""生成内部 KV260 诊断向量。默认只写摘要，只有指定 --bundle 才导出内部 257² 输入。

硬件没有公共 AXI DMA IP。命令 4 由同一对主端读写引擎拷贝固定区域；
命令 5、6、7 分别运行第一层普通卷积、深度卷积与 32→16 逐点卷积。
V20 冻结流和 NumPy 独立整数卷积必须同时一致，才能导出预期哈希。
此文件只在 PC 生成数据，绝不打开 MMIO 或访问物理地址。
"""
import argparse
import hashlib
import json
from pathlib import Path
import struct
import numpy as np

ROOT_DIGEST = {
    'sim/boot.bin':'e7d8655c7def386f83537fffa8012a921860bb56cc72bc337a1bfe8a1fb80d3f',
    'sim/rx.bin':'c8dd472cd9622512f0c4fda1f9dacaaf17b80ddd1438fd7135bfd92e2930ad12',
    'sim/scores.bin':'c2b8a19eeef446d4b9cb0f63402f0df335a7acf2e32a6361b3ea96e1e9353c24',
    'results/schedule.json':'6d29ed917fbb1bf075401abac3caa228119fe4dccda47b76d566fda100f0a542',
}
LAYERS = [(5,'op000',0,24,0x300000,0x84080),(6,'op001',24,32,0x384080,0x80000),
          (7,'op002',32,36,0x404080,0x40000)]


def digest(s):
    return hashlib.sha256(s).hexdigest()


def require(ok,message):
    if not ok:
        raise ValueError(message)


def quant(acc,coef,floor):
    """以右移量逐通道取整。负值对幅度取整后恢复符号，即 ±0.5 均远离 0。"""
    bias,mult,shift=coef.astype(np.int64)
    prod=(acc.astype(np.int64)+bias)*mult
    require(np.all((shift>0)&(shift<63)), 'Unexpected shift')
    mag=(np.abs(prod)+(1<<(shift-1)))>>shift
    return np.clip(np.where(prod<0,-mag,mag), floor,127).astype(np.int8)


def stem_or_dw(x,params,packets,stem):
    """对照 3×3 整数卷积，完全绕开 RTL 的分块窗口、Bank 及缓存复用。

    stem 输入为 257×257×4，第四个分量填充。每 4 个输出通道共用一组
    27×4 权重及 3×4 的系数。DW 从带零边的 130×130×4 分组中读取。
    """
    rows=[]
    for g in range(8):
        p=packets[g if stem else g+24]
        pos=p['const']+64
        k=27 if stem else 9
        weight=np.frombuffer(params,np.int8,k*4,pos).reshape(k,4).astype(np.int64)
        coef=np.frombuffer(params,'<i4',12,pos+4*k).reshape(3,4)
        acc=np.zeros((128,128,4),np.int64)
        for tap,w in enumerate(weight):
            ch,kk=divmod(tap,9)
            h,v=divmod(kk,3)
            view=x[h:h+256:2,v:v+256:2,ch:ch+1] if stem else x[g,h:h+128,v:v+128,:]
            acc+=view.astype(np.int64)*w
        rows.append(quant(acc,coef,0))
    out=np.stack(rows)
    if stem:
        return np.pad(out,((0,0),(1,1),(1,1),(0,0)))
    return out.transpose(0,3,1,2).reshape(32,128,128).copy()


def pointwise(x,params,packets):
    """每个像素的 32 个输入通道全部参与。用矩阵乘法对照分 Bank 累加与归并结果。

    PACB 格式把 bias、定点乘数和移位量放在 16 字头之后，其后才是 4 组 32×4 权重。
    输入为 [32,128,128]，输出为 [16,128,128]，这一层没有 ReLU。
    """
    pos=packets[32]['const']+64
    block=params[pos:pos+176*4]
    for p in packets[33:36]:
        off=p['const']+64
        require(block==params[off:off+176*4],'Mismatch between PW tile parameters')
    coef=np.frombuffer(block,'<i4',48).reshape(3,16)
    weight=np.frombuffer(block,np.int8,512,48*4).reshape(4,32,4)
    matrix=weight.transpose(1,0,2).reshape(32,16).astype(np.int64)
    dot=x.reshape(32,-1).T.astype(np.int64)@matrix
    return quant(dot,coef,-127).T.reshape(16,128,128).copy()


def replay_layout(raw,packets,first,last,where,size):
    """将 V20 的 32 位输出流按 ROM 的 mode 转换成 DDR 中的字节顺序。"""
    area=bytearray(size)
    cursor=sum(p['words']*4 for p in packets[:first])
    for p in packets[first:last]:
        j=p['dst']-where
        width=p['words']*4
        data=raw[cursor:cursor+width]
        cursor+=width
        if p['mode']==2:
            # 首层写每行 128 个 HWC4 像素，行距 130。halo 在上电后由软件预清零。
            for start in range(0,width,512):
                require(0<=j and j+512<=size,'Stem layout out of bounds')
                area[j:j+512]=data[start:start+512]
                j+=520
        else:
            require(p['mode']==1 and p['words']==p['groups']*p['pixels'],'Unexpected scatter mode')
            sz=p['pixels']
            for group in range(p['groups']):
                for lane in range(4):
                    start=group*4*sz+lane
                    require(0<=j and j+sz<=size,'CHW plane out of bounds')
                    area[j:j+sz]=data[start:start+sz*4:4]
                    j+=p['pitch']
    return bytes(area)


def generate(v20,bundle):
    frozen=v20/'experiments/b/out_b'
    for fn,sha in ROOT_DIGEST.items():
        require(digest((frozen/fn).read_bytes())==sha, 'Unexpected V20 '+fn)
    boot=(frozen/'sim/boot.bin').read_bytes()
    pic=boot[:257*257*4]
    parms=(v20/'deployment/p125/parameters.bin').read_bytes()
    require(boot[0x42000:]==parms and not any(boot[len(pic):0x42000]),'Unexpected P125 boot layout')
    packets=json.loads((frozen/'results/schedule.json').read_bytes())['packets']
    rx=(frozen/'sim/rx.bin').read_bytes()
    inputs=np.frombuffer(pic,np.int8).reshape(257,257,4)
    stem=stem_or_dw(inputs,boot,packets,True)
    dw=stem_or_dw(stem,boot,packets,False)
    pw=pointwise(dw,boot,packets)
    summary={'id':'0x0021E113','compatible_legacy_id':'0x0021D113','input_bytes':len(pic),'input_sha256':digest(pic),
             'parameter_bytes':len(parms),'parameter_sha256':digest(parms),
             'output_sha256':ROOT_DIGEST['sim/scores.bin'],'layers':[]}
    for info,y in zip(LAYERS,(stem,dw,pw)):
        cmd,op,first,last,where,size=info
        expect=replay_layout(rx,packets,first,last,where,size)
        require(expect==y.tobytes(),op+' failed numerical equality, first mismatch '+
                str(np.flatnonzero(np.frombuffer(expect,np.int8)!=y.ravel())[:6]))
        # 各分组字数从调度计划累加，均以 32 位字为单位，非 64 位 AXI 拍数。
        reads=sum(16+p['tail']+p['line']*p['lines'] for p in packets[first:last])
        writes=sum(p['words'] for p in packets[first:last])
        summary['layers'].append(dict(command=cmd,layer=op,packets=last-first,offset=where,size=size,
                                      read_words=reads,write_words=writes,shape=list(y.shape),sha256=digest(expect)))
    if bundle:
        bundle.mkdir(parents=True,exist_ok=False)
        # 不把整个参数包或所有中间特征复制到板上，只传内部固定输入与摘要。
        (bundle/'fixed_input.bin').write_bytes(pic)
        (bundle/'expected.json').write_text(json.dumps(summary,indent=2)+'\n',encoding='ascii')
    return summary


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--v20',type=Path,required=True)
    parser.add_argument('--bundle',type=Path)
    a=parser.parse_args()
    print(json.dumps(generate(a.v20,a.bundle),indent=2))
