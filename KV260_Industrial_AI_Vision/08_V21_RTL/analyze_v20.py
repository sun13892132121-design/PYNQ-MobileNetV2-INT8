"""从 V20 的静态计划计算实际工作量，输出仅含形状、计数和流量的分析文件。

读取原有 JSON 与二进制参数头，不加载任何模型执行器，也不写入 V20 目录。
卷积的 MAC 数计入数学卷积中的所有核位置。残差、池化、激活和重排单列，不算 MAC。
"""
from pathlib import Path
from collections import Counter
import argparse
import csv
import hashlib
import json
import math
import struct

PLAN='a2da2e91b34e47efc75af6a3e3557e43eaaeb147525bf89da7065742011c564f'
SCHEDULE='6d29ed917fbb1bf075401abac3caa228119fe4dccda47b76d566fda100f0a542'
PARAMS='350b3a9394a91904ea1c9d94e3d57d7563148123334bff83c8384bddb8542f65'


def checked(path,digest):
    data=path.read_bytes()
    if hashlib.sha256(data).hexdigest()!=digest:
        raise ValueError('冻结输入已变化，请先独立核对来源 '+str(path))
    return data


def audit(v20):
    ops=json.loads(checked(v20/'results/plan.json',PLAN))
    schedule=json.loads(checked(v20/'experiments/b/out_b/results/schedule.json',SCHEDULE))
    coeff=checked(v20/'deployment/p125/parameters.bin',PARAMS)
    graph=[]
    for d in ops:
        op=d['op']
        for layer in (op.get('fused_pw'),op):
            if not layer: continue
            w=layer.get('weight_shape',[])
            # [Cout, Cin/groups, K, K] 或 [Cout, Cin]。
            # 一个卷积核权重在每个输出空间坐标使用一次。Gemm 的空间乘积为空，按 1 处理。
            group='Gemm' if len(w)==2 else 'Stem' if layer['id']=='op000' else (
                'DW' if w and w[1]==1 else 'PW' if w else layer['kind'])
            weights=math.prod(w) if w else 0
            shape=layer['output_shape']
            graph.append(dict(node=layer['id'],materialized_by=op['id'],kind=group,
                              input='x'.join(map(str,layer['input_shape'])),
                              output='x'.join(map(str,shape)),kernel='x'.join(map(str,w)),
                              weights=weights,channels_with_weights=w[0] if w else 0,
                              mac=weights*math.prod(shape[1:])))
    packets=schedule['packets']
    packet_counts=Counter()
    ddr_read=ddr_write=local_read=local_write=0
    overhead=Counter()
    pw_issued=0
    for p in packets:
        packet_counts[p['code']]+=1
        # 计数只含逻辑上有效的字节，奇数尾字的相邻半拍单独由 AXI 仿真记录。
        overhead['header_and_coefficients']+=4*(16+p['tail'])
        ddr_read+=4*(16+p['tail'])
        for j in range(p['lines']):
            a=(p['src']+p['step']*j)&0xffffffff
            if a&(1<<31):
                local_read+=p['line']*4
            else:
                key='input' if p['node']=='op000' else 'intermediate'
                overhead[key]+=p['line']*4
                ddr_read+=p['line']*4
        if p['dst']&(1<<31): local_write+=4*p['words']
        else: ddr_write+=4*p['words']
        if p['code'] in (10,12):
            # 融合块分片时相邻 PW 可能重复计算边界行。这里按硬件头中 ih×iw 统计实际矩阵规模。
            pos=p['const']-schedule['meta']['parameters']
            h=struct.unpack_from('<16I',coeff,pos)
            if h[1]!=p['code'] or h[2]*4!=h[4]*h[6]*h[7]: raise ValueError(p['node'])
            pw_issued+=math.prod(h[4:8])
    summary={}
    for row in graph:
        group=summary.setdefault(row['kind'],Counter())
        group['layers']+=1
        for k in ('weights','channels_with_weights','mac'): group[k]+=row[k]
    traffic=dict(ddr_read=ddr_read,ddr_write=ddr_write,bram_read=local_read,bram_write=local_write)
    if any(schedule['meta']['stats'][k]!=v for k,v in traffic.items()): raise ValueError('流量统计不一致')
    info=dict(scope='static graph and packet analysis, no device execution',plan_sha256=PLAN,
              schedule_sha256=SCHEDULE,parameters_sha256=PARAMS,sections=summary,
              materialized_nodes=len(ops),graph_entries_without_flatten=len(graph),
              total_kernel_weights=sum(u['weights'] for u in graph),
              total_output_channels_with_weights=sum(u['channels_with_weights'] for u in graph),
              nominal_mac=sum(u['mac'] for u in graph),packets=len(packets),opcode_counts=packet_counts,
              pw_matrix_mac_with_tile_overlap=pw_issued,pw_extra_mac=pw_issued-summary['PW']['mac'],
              traffic_bytes=traffic,read_breakdown_bytes=overhead)
    return graph,info


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--v20',type=Path,required=True)
    p.add_argument('--out',type=Path,required=True)
    a=p.parse_args()
    graph,info=audit(a.v20)
    a.out.mkdir(parents=True,exist_ok=False)
    (a.out/'workload.json').write_bytes((json.dumps(info,indent=2)+'\n').encode())
    with (a.out/'layers.csv').open('w',encoding='utf-8-sig',newline='') as f:
        c=csv.DictWriter(f,fieldnames=tuple(graph[0]));c.writeheader();c.writerows(graph)
    print('PASS',info['materialized_nodes'],'nodes,',info['packets'],'packets,',info['nominal_mac'],'MAC')
