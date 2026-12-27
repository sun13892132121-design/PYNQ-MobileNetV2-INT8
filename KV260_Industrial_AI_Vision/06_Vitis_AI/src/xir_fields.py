"""读取本项目的 XIR v2 算子、连接及公开属性。只支持本任务的本地模型，不改写模型。

字段对照 https://github.com/Xilinx/Vitis-AI/blob/v3.0/src/vai_runtime/xir/src/xir/proto/graph_proto_v2.proto
官方 xir.Graph 负责目标及子图核验。本文件用于 Windows 侧的数值交叉检查。
"""
import hashlib,struct,collections
from pathlib import Path
from typing import NamedTuple

def number(raw,start=0):
    value=0
    for k in range(10):
        if start+k>=len(raw):raise ValueError('incomplete varint')
        b=raw[start+k];value|=(b&127)<<(k*7)
        if b<128:return value,start+k+1
    raise ValueError('integer length')
def fields(raw):
    i=0
    while i<len(raw):
        key,i=number(raw,i)
        idx,wire=divmod(key,8)
        if not idx:raise ValueError('invalid XIR field')
        if wire==0:
            value,i=number(raw,i)
        else:
            if wire==2:length,i=number(raw,i)
            elif wire==1:length=8
            elif wire==5:length=4
            else:raise ValueError('wire type')
            if length>len(raw)-i:raise ValueError('field overrun')
            value=raw[i:i+length]
            i+=length
        yield idx,value
def many(raw,idx):
    return (value for i,value in fields(raw) if idx==i)
def one(raw,idx,default=None):
    return next(many(raw,idx),default)
def signed(value,bits):
    return (value+2**(bits-1))%2**bits-2**(bits-1)
def integer_list(raw):
    if isinstance(raw,int):return [raw]
    arr=[];i=0
    while i<len(raw):
        n,i=number(raw,i);arr.append(n)
    return arr
def attr(raw):
    which,v=next(fields(raw),(None,None))
    if which==4:return bool(v)
    if which==5:return signed(v,32)
    if which==7:return signed(v,64)
    if which in (6,8):return v
    if which in (9,10):return struct.unpack('<f' if which==9 else '<d',v)[0]
    if which==11:return v.decode()
    if which==12:return one(v,1,b'')
    if which in (13,14,15,16,17):
        return [signed(i,32 if which==14 else 64) if which in (14,16) else i for packed in many(v,1) for i in integer_list(packed)]
    if which in (18,19):
        return [i[0] for packed in many(v,1) for i in struct.iter_unpack('<f' if which==18 else '<d',packed)]
    if which==20:return [s.decode() for s in many(v,1)]
    return None  # 本任务不用 Map 等复合类型。
def attrs(message,num):
    return {one(entry,1,b'').decode():attr(one(entry,2,b'')) for entry in many(message,num)}
class Node(NamedTuple):
    name:str
    kind:str
    args:dict
    attrs:dict
    shape:tuple
    dtype:int
    bits:int
    tensor:dict
def graph(path):
    f=Path(path)
    if not 1000<f.stat().st_size<64<<20:raise ValueError('unexpected model length')
    out={}
    for p in many(f.read_bytes(),5):
        name=one(p,1).decode()
        args={one(a,1).decode():[key.decode() for key in many(a,2)] for a in many(p,4)}
        t=one(p,5)
        shape=tuple(n for packed in many(t,2) for n in integer_list(packed))
        node=Node(name,one(p,2).decode(),args,attrs(p,3),shape,one(t,5,0),one(t,6,0),attrs(t,10))
        if name in out:raise ValueError('duplicate node')
        out[name]=node
    if len(out)<2:raise ValueError('empty XIR')
    return out
def short(d):
    return {k:('bytes[%d]'%len(v) if isinstance(v,bytes) else v) for k,v in d.items()}
if __name__=='__main__':
    import sys
    for f in sys.argv[1:]:
        g=graph(f)
        print('nodes',len(g),collections.Counter(n.kind for n in g.values()))
        seen=set()
        for n in g.values():
            if n.kind in seen:continue
            print(n.kind,n.shape,n.dtype,n.bits,short(n.attrs),short(n.tensor),list(n.args))
            seen.add(n.kind)

