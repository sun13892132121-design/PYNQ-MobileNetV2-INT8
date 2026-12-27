"""Expose missing HardSwish gate rounding on concat-only branches at NNDCT deployment export.

Specific to the installed Vitis AI 3.0 PyTorch API. Does not edit installed libraries, training
parameters, serialized fields, compiled code, or the measured calibration of any existing node.
"""
from pathlib import Path
import json, copy


def export_gates(qt, folder):
    from pytorch_nndct.qproc import base as tools
    from nndct_shared.base import NNDCT_OP
    q=qt.processor.quantizer
    if not tools.quant_model_inferenced(q.quant_model) or q.quant_mode!=2:
        raise ValueError('Requires a completed NNDCT test forward')
    if q.quant_strategy_info['target_device']!='DPU':raise ValueError('DPU required')
    graphs,_=tools.get_deploy_graph_list(q.quant_model,q.Nndctgraph)
    plans,_=tools.get_xmodel_and_dump_infos(q,graphs)
    if len(plans)!=1:raise ValueError('Only one detector graph is supported')
    item=plans[0]
    g=item.dev_graph
    config=copy.deepcopy(item.quant_info)
    out=config['output']
    compiler=tools.CompilerFactory.get_compiler('xmodel')
    valid,msg=compiler.verify_nndct_graph(g)
    if not valid:raise RuntimeError(str(msg))
    nodes=list(g.nodes)
    changes=[]
    for node in nodes:
        if node.op.type==NNDCT_OP.INPUT and node.out_tensors[0].shape[0]!=1:
            raise ValueError('Batch one required')
        if node.op.type!=NNDCT_OP.HSWISH or node.name in out:
            continue
        # VAI 3.0's hswish converter conditionally inserts the gate fix at bit_width - 1
        # only when the post-activation tensor has a quantization entry of its own.
        consumers=[c for c in nodes if node.name in c.in_nodes]
        if not consumers or any(c.op.type!=NNDCT_OP.CONCAT or c.name not in out for c in consumers):
            raise ValueError('Unexpected HardSwish users '+str([(n.name,n.op.type) for n in consumers]))
        scale=copy.deepcopy(out[consumers[0].name])
        if not (len(scale)==1 and len(scale[0])==2 and scale[0][0]==8 and isinstance(scale[0][1],int)):
            raise ValueError('Expected an INT8 concat scale '+str(scale))
        if any(out[c.name]!=scale for c in consumers):raise ValueError('Conflicting concat scales')
        out[node.name]=scale
        changes.append(dict(node=node.name,concat=[c.name for c in consumers],output_entry=scale,gate_fix=7))
    if not changes:raise ValueError('No missing gate found, no transformation performed')
    Path('out/explicit_gates.json').write_text(json.dumps(dict(changes=changes,added=len(changes),
        method='VAI 3.0 deployment quant_info, peer concat scale applied to omitted HSwish outputs'),indent=2))
    print('KVI_GATE_EXPORT',len(changes),'HardSwish branches',flush=True)
    xgraph=compiler.do_compile(g,quant_config_info=config,output_file_name=str(Path(folder)/g.name))
    compiler.verify_xmodel(g,xgraph)
    print('KVI_GATE_EXPORTED',g.name,flush=True)

