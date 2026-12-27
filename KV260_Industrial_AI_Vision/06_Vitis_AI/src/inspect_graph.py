"""解析 Vitis AI 的原始 XIR 与编译后 XIR，不把编译成功等同板端执行成功。"""
from pathlib import Path
from collections import Counter
import sys,json,hashlib,xir

TARGET_FP=0x101000056010407
EXPECTED_DPU="DPUCZDX8G_ISA1_B4096"
def val(obj,name):
    if not obj.has_attr(name):return None
    try:v=obj.get_attr(name)
    except Exception as exc:return str(exc)[:120]
    if isinstance(v,(str,int,float,bool)):return v
    return str(v)[:100]
def tensor(t):
    return dict(name=t.name,shape=list(t.dims),dtype=str(t.dtype),fix_point=val(t,'fix_point'))
def ops(g):
    return dict(sorted(Counter(o.get_type() for o in g.get_ops()).items()))
def item(s):
    fp=val(s,"dpu_fingerprint")
    if fp is None:fp=val(s,"fingerprint")
    if isinstance(fp,str) and fp.startswith('0x'):fp=int(fp,16)
    if isinstance(fp,int):fp=hex(fp)
    return dict(name=s.get_name(),device=val(s,"device"),target=val(s,'dpu_name'),
        fingerprint=fp,op_count=s.get_op_num(),operators=ops(s),
        inputs=[tensor(t) for t in s.get_input_tensors()],outputs=[tensor(t) for t in s.get_output_tensors()])
def inspect(path):
    g=xir.Graph.deserialize(str(path))
    r=g.get_root_subgraph()
    subs=list(r.toposort_child_subgraph()) if not r.is_leaf else [r]
    return dict(filename=path.name,size=path.stat().st_size,sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
        graph=g.get_name(),operators=ops(g),subgraphs=[item(s) for s in subs])
def validate(report):
    d=[x for x in report['subgraphs'] if x['device']=='DPU']
    report['dpu_subgraphs']=len(d)
    report['fingerprint_match']=bool(d) and all(x['fingerprint']==hex(TARGET_FP) for x in d)
    report['dpu_type_match']=bool(d) and all(x['target']==EXPECTED_DPU for x in d)
    report['single_dpu_complete_shape']=(len(d)==1 and len(d[0]['inputs'])==len(d[0]['outputs'])==1
        and d[0]['inputs'][0]['shape']==[1,256,256,3] and
        d[0]['outputs'][0]['shape'] in ([1,19],[1,1,1,19]) and
        all(isinstance(t['fix_point'],int) for t in (d[0]['inputs'][0],d[0]['outputs'][0])))
    print('COMPILED',report['sha256'],'DPU count',len(d),'fingerprint',report['fingerprint_match'],
          'type',report['dpu_type_match'],'shape',report['single_dpu_complete_shape'])
    for s in report['subgraphs']:
        print('SUBGRAPH',s['device'],s['target'],s['fingerprint'],'operators',s['operators'],
              'inputs',[(t['shape'],t['fix_point']) for t in s['inputs']],
              'outputs',[(t['shape'],t['fix_point']) for t in s['outputs']])
if __name__=='__main__':
    q,c=map(Path,sys.argv[1:3])
    result=inspect(c)
    validate(result)
    Path('out/compiled_graph.json').write_text(json.dumps(result,indent=2,sort_keys=True))
    raw=inspect(q)
    Path('out/quantized_graph.json').write_text(json.dumps(raw,indent=2,sort_keys=True))
    print('QUANTIZED',raw['operators'])
    if not result['fingerprint_match'] or not result['dpu_type_match']:raise RuntimeError('target mismatch or unknown')

