"""Record XIR op names and partition boundaries. Compiling is not the same as board execution."""
from pathlib import Path
from collections import Counter
import hashlib,json,sys
import xir


# 〔原第 8 行〕某些属性只有编译后的硬件子图才具备。读取前检查是否存在，缺失时保留为空，
# 避免把默认值当成有效硬件标识。
def val(node,k):
    if not node.has_attr(k):return None
    try:
        x=node.get_attr(k)
        return x if isinstance(x,(bool,int,float,str)) else str(x)[:200]
    except Exception:return None


# 〔原第 16 行〕逐张量保留名字、数据类型、各维长度和定点位置。
# 后面的运行器按这些字段配对输入输出，而非假设返回列表固定。
def tensor(t):
    return dict(name=t.name,shape=list(t.dims),dtype=str(t.dtype),fix_point=val(t,'fix_point'))


# 〔原第 20 行〕调用 VM 中的官方 XIR 解析器。未分区量化图可能只有一个根节点，
# 编译完成后按子图拓扑顺序遍历。
def inspect(file):
    path=Path(file)
    g=xir.Graph.deserialize(str(path))
    top=g.get_root_subgraph()
    seq=[top] if top.is_leaf else list(top.toposort_child_subgraph())
    items=[]
    for i,sub in enumerate(seq):
        # 〔原第 27 行〕硬件指纹和 DPU 名称决定运行目标。相同型号的开发板也可能加载不同 DPU 结构，
        # 因此必须核对实际指纹。
        fp=val(sub,'dpu_fingerprint')
        if fp is None:fp=val(sub,'fingerprint')
        if isinstance(fp,int):fp=hex(fp)
        # 〔原第 30 行〕同时保存每个算子名、算子类型和计数，便于明确指出具体 SiLU、
        # 转置或缺失门控的位置。只报 DPU 总段数不能解释原因。
        ops=sorted([{'name':o.get_name(),'op':o.get_type()} for o in sub.get_ops()],key=lambda p:p['name'])
        items.append(dict(id=i,name=sub.get_name(),device=val(sub,'device'),target=val(sub,'dpu_name'),
                          fingerprint=fp,inputs=[tensor(t) for t in sub.get_input_tensors()],
                          outputs=[tensor(t) for t in sub.get_output_tensors()],
                          counts=dict(Counter(o['op'] for o in ops)),ops=ops))
    # 〔原第 35 行〕将档案 SHA、字节数、设备统计、算子统计和逐子图详情写入机器可读凭据。后续
    # compile_plan.py 还要检查实际连接关系。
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
