"""Record XIR op names and partition boundaries. Compiling is not the same as board execution."""
from pathlib import Path
from collections import Counter
import hashlib,json,sys
import xir


def val(node,k):
    if not node.has_attr(k):return None
    try:
        x=node.get_attr(k)
        return x if isinstance(x,(bool,int,float,str)) else str(x)[:200]
    except Exception:return None


def tensor(t):
    return dict(name=t.name,shape=list(t.dims),dtype=str(t.dtype),fix_point=val(t,'fix_point'))


def inspect(file):
    path=Path(file)
    g=xir.Graph.deserialize(str(path))
    top=g.get_root_subgraph()
    seq=[top] if top.is_leaf else list(top.toposort_child_subgraph())
    items=[]
    for i,sub in enumerate(seq):
        fp=val(sub,'dpu_fingerprint')
        if fp is None:fp=val(sub,'fingerprint')
        if isinstance(fp,int):fp=hex(fp)
        ops=sorted([{'name':o.get_name(),'op':o.get_type()} for o in sub.get_ops()],key=lambda p:p['name'])
        items.append(dict(id=i,name=sub.get_name(),device=val(sub,'device'),target=val(sub,'dpu_name'),
                          fingerprint=fp,inputs=[tensor(t) for t in sub.get_input_tensors()],
                          outputs=[tensor(t) for t in sub.get_output_tensors()],
                          counts=dict(Counter(o['op'] for o in ops)),ops=ops))
    summary=dict(file=path.name,sha256=hashlib.sha256(path.read_bytes()).hexdigest(),bytes=path.stat().st_size,
                 devices=dict(Counter(str(t['device']) for t in items)),
                 op_counts=dict(Counter(o.get_type() for o in g.get_ops())),partitions=items)
    print('XIR',summary['file'],summary['sha256'],summary['devices'],summary['op_counts'])
    for t in items:
        print('PART',t['id'],t['device'],t['target'],t['fingerprint'],len(t['ops']),
              [(i['shape'],i['fix_point']) for i in t['inputs']],[(i['shape'],i['fix_point']) for i in t['outputs']])
    return summary


if __name__=='__main__':
    report=inspect(sys.argv[1])
    Path(sys.argv[2]).write_text(json.dumps(report,indent=1,sort_keys=True))
