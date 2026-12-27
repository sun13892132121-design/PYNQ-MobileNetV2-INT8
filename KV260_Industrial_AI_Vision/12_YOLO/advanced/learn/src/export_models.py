"""Static ONNX export, tensor-by-tensor checks and held-out COCO evaluation on CPU."""
import argparse, csv, hashlib, json, platform, time, warnings, os
from collections import Counter
from pathlib import Path

# 共享工作站上的可选低内存保护。在导入 Torch 之前等待空闲，避免挤占 Vivado。
# 仅在显式设置 KVI_MEMORY_GUARD 时需要 psutil，其余环境可直接运行。
if os.environ.get('KVI_MEMORY_GUARD')=='1':
    from host_budget import wait_ready,check
    wait_ready(4100,30,900)
else:
    def check(limit=2560):return None
import cv2
import numpy as np
import onnx, onnxruntime as ort
import torch
from benchmark_data import TestSet,ROOT,PRIV
from graph import load_core,output_names,expected_output_shapes
from postprocess import decode,normalized

# 〔原第 21 行〕逐层结构、卷积 MAC 和节点清单用 UTF-8 CSV 导出。表内名称与本地重建模型一致，
# 便于回到 PyTorch 查结构。
def write_csv(path,rows):
    with path.open('w',encoding='utf-8-sig',newline='') as f:
        w=csv.DictWriter(f,fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)


def shape(x):
    if isinstance(x,(tuple,list)):
        return ' | '.join(shape(t) for t in x)
    return 'x'.join(map(str,x.shape))


# 〔原第 34 行〕profile 用一次真实前向的输出形状计算。PyTorch 的 hook 只用于统计，
# 结束后立即移除，不进入正式性能循环。
def profile(core,meta,x,report):
    hooks=[]
    summary=[]
    costs=[]
    def layer_cost(name):
        def on_conv(m,inp,out):
            # 〔原第 40 行〕卷积 MAC = 输出元素总数 × 每组输入通道数 × 核高 × 核宽。包含 batch 维。
            # 未把激活、加法、池化、解码或 NMS 算成卷积。一次乘加记一个 MAC。
            mac=out.numel()*(m.in_channels//m.groups)*m.kernel_size[0]*m.kernel_size[1]
            costs.append(dict(path=name,input=shape(inp[0]),kernel=tuple(m.kernel_size),stride=tuple(m.stride),
                              groups=m.groups,output=shape(out),parameters=sum(p.numel() for p in m.parameters()),MAC=mac))
        return on_conv
    def stage(i):
        # 〔原第 45 行〕阶段统计从顶层模块聚合所有子卷积。先记录 from、输入和输出维度，
        # 再按模块名前缀汇总，避免把父模块和子模块重复相加。
        def record(m,inp,out):
            key=meta['layers'][i]
            summary.append(dict(stage=i,op=key['kind'],source=key['from'],input=shape(inp[0]),
                                output=shape(out),parameters=sum(p.numel() for p in m.parameters()),
                                MAC=sum(v['MAC'] for v in costs if v['path'].startswith(f'model.{i}.'))))
        return record
    for name,m in core.named_modules():
        if isinstance(m,torch.nn.Conv2d):hooks.append(m.register_forward_hook(layer_cost(name)))
    for i,m in enumerate(core.model):
        hooks.append(m.register_forward_hook(stage(i)))
    with torch.no_grad():
        y=core(x)
    for hook in hooks:hook.remove()
    # 〔原第 58 行〕汇总 MAC 与全部卷积逐条相加的值必须相同。参数总数按不含固定 DFL
    # 投影的计算核心核对。
    assert sum(s['MAC'] for s in summary)==sum(c['MAC'] for c in costs)
    assert sum(s['parameters'] for s in summary)==meta['parameter_count_core']
    write_csv(report/'convolutions.csv',costs)
    write_csv(report/'stages.csv',summary)
    return {'conv_count':len(costs),'conv_mac':sum(c['MAC'] for c in costs),
            'parameters_core':meta['parameter_count_core'],
            'parameters_upstream_including_frozen':meta['parameter_count_including_frozen'],
            'head_shapes':shape(y),'stages':len(summary),'head_elements':sum(t.numel() for t in y)}


# 〔原第 68 行〕固定 batch=1、通道 3、输入边长和每个输出名。opset 12 与旧版 ARM OpenCV
# 的实际运行兼容性仍需上板测试。导出核心不会把 NMS 一并塞进硬件图。
def export_raw(core,meta,path,x,report):
    torch.onnx.export(core,(x,),str(path),opset_version=12,input_names=['rgb'],output_names=output_names(meta),
                      training=torch.onnx.TrainingMode.EVAL,do_constant_folding=True,export_params=True,
                      keep_initializers_as_inputs=False)
    onnx.checker.check_model(str(path))
    # 〔原第 73 行〕禁用外部权重文件，核对所有参数都在 ONNX 本体。导出实际节点名和输入输出边，
    # 区分源模型中的模块和转换后的算子。
    model=onnx.load(str(path),load_external_data=False)
    assert not any(i.external_data for i in model.graph.initializer)
    nodes=[]
    for i,n in enumerate(model.graph.node):
        nodes.append(dict(id=i,op=n.op_type,name=n.name,inputs=' | '.join(n.input),outputs=' | '.join(n.output)))
    write_csv(report/'onnx_nodes.csv',nodes)
    return dict(bytes=path.stat().st_size,sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
                opset=int(model.opset_import[0].version),ir_version=int(model.ir_version),
                operators=dict(Counter(n.op_type for n in model.graph.node)))


# 〔原第 84 行〕对照使用 ONNX Runtime CPU，会话加载不计入单帧前向。宿主机计时不能当作板端 ARM
# 的实测值。
def new_session(path):
    opts=ort.SessionOptions()
    opts.intra_op_num_threads=1
    opts.inter_op_num_threads=1
    return ort.InferenceSession(str(path),sess_options=opts,providers=['CPUExecutionProvider'])


def stats(values):
    return dict(mean=float(np.mean(values)),median=float(np.median(values)),p95=float(np.percentile(values,95)),
                min=float(np.min(values)),max=float(np.max(values)))


# 〔原第 96 行〕原始与补偿模型分目录，补偿模型必须有已完成的训练归档。
# 验证集只用于已冻结的候选模型比较，不参与比例或轮次选择。
def benchmark(family,size=320,count=128,activation='native',export=True,candidate=None):
    check(3000)
    corpus=TestSet(count)
    origin=PRIV/'fp'/family
    if candidate:
        if not __import__('re').fullmatch('[a-z0-9_]{3,40}',candidate):raise ValueError('invalid adapted model')
        study=json.loads((ROOT/'reports'/candidate/'study.json').read_text())
        if not study.get('complete') or study['model']!=family:raise ValueError('invalid study')
        origin=PRIV/'adapted'/candidate
        if hashlib.sha256((origin/'tensors.pt').read_bytes()).hexdigest()!=study['chosen_tensor_sha256']:
            raise ValueError('checkpoint changed after freezing')
    core,meta=load_core(origin,activation)
    corpus.validate_class_order(meta)
    label=f'{family}_{size}_{activation}'
    if candidate:label+='_'+candidate
    if count!=128:label+=f'_n{count}'
    report=ROOT/'reports'/label
    output=PRIV/'metrics'/label
    report.mkdir(parents=True,exist_ok=True)
    output.mkdir(parents=True,exist_ok=True)
    # 〔原第 116 行〕零张量确定固定输入签名，正式评估仍按相同的 128 张公开图逐图运行。
    # 输入尺寸改变后网格和总计算量都会改变。
    x=torch.zeros(1,3,size,size)
    result={'model':family,'adaptation':candidate,'activation':activation,'image_size':size,'calibration':None,
            'versions':{'python':platform.python_version(),'torch':torch.__version__,'cv2':cv2.__version__,
                        'numpy':np.__version__,'onnx':onnx.__version__,'ort':ort.__version__},
            'host_cpu_threads':1,'dataset':corpus.summary(),'source_sha256':meta['source_sha256'],
            'evaluation':dict(confidence=.001,nms_iou=.7,limit=300,top_class_only=True),
            'profile':profile(core,meta,x,report)}
    if export:
        path=origin/f'core_{size}_{activation}.onnx'
        result['onnx']=export_raw(core,meta,path,x,report)
        session=new_session(path)
        if [v.name for v in session.get_outputs()]!=output_names(meta):raise ValueError('output name mismatch')
    expected=expected_output_shapes(meta,size)
    records={'torch':[],'ort':[]} if export else {'torch':[]}
    with torch.no_grad():
        # 〔原第 131 行〕独立预热后再按图记录时间。与板端不同的运行时、预热和主机平台要单独列出。
        for _ in range(4):
            core(x)
            if export:session.run(None,{'rgb':x.numpy()})
    total=0
    maxdiff=0.
    sumdiff=0.
    timing=[]
    per_head={k:0. for k in output_names(meta)}
    matched_count=0
    for i,item in enumerate(corpus.records):
        check()
        # 〔原第 142 行〕同一份预处理结果同时供 PyTorch 与 ONNX 使用。归一化后将 HWC 转为连续的 NCHW，
        # 避免两路各自解码引入误差。
        pix,inv=corpus.image(i,size)
        arr=np.ascontiguousarray(normalized(pix).transpose(2,0,1)[None])
        inp=torch.from_numpy(arr)
        t0=time.perf_counter_ns()
        with torch.no_grad():
            pred=core(inp)
        t1=time.perf_counter_ns()
        pt=[a.numpy() for a in pred]
        assert [tuple(t.shape) for t in pt]==expected
        row={'id':item['id'],'torch_ms':(t1-t0)*1e-6}
        if export:
            t2=time.perf_counter_ns()
            rt=session.run(None,{'rgb':arr})
            row['ort_ms']=(time.perf_counter_ns()-t2)*1e-6
            assert [tuple(t.shape) for t in rt]==expected
            diffs=[]
            # 〔原第 158 行〕除了最终预测数，还逐头检查形状和最大绝对误差。
            # 浮点后端的融合与舍入可能使阈值边界发生离散变化。
            for name,p,r in zip(output_names(meta),pt,rt):
                d=np.abs(p-r)
                if not np.isfinite(d).all():raise ValueError('nonfinite inference')
                mx=float(d.max())
                diffs.append(mx)
                per_head[name]=max(mx,per_head[name])
                sumdiff+=float(d.sum(dtype=np.float64))
                total+=d.size
            row['max_abs_error']=max(diffs)
            maxdiff=max(maxdiff,max(diffs))
        for backend in records:
            t3=time.perf_counter_ns()
            # 〔原第 170 行〕所有正式 AP 使用相同置信度、同类 NMS 阈值与每图上限。
            # 每个后端独立传入标准评估器，避免复制另一路分数。
            boxes=decode(pt if backend=='torch' else rt,meta,inv,size=size,confidence=.001,iou=.7,limit=300)
            row[backend+'_post_ms']=(time.perf_counter_ns()-t3)*1e-6
            row[backend+'_count']=len(boxes)
            records[backend].extend(corpus.format(i,boxes))
        if export and row['torch_count']==row['ort_count']:matched_count+=1
        timing.append(row)
        if (i+1)%32==0:print(label,i+1,'/',count,'max head abs',maxdiff,flush=True)
    write_csv(report/'comparison.csv',timing)
    if export:
        result['ort_comparison']=dict(head_elements=total,mean_abs=sumdiff/total,max_abs=maxdiff,
                                      max_per_head=per_head,images_same_detection_count=matched_count)
    result['timing_ms']={k:stats([r[k] for r in timing]) for k in timing[0] if k.endswith('_ms')}
    for backend,det in records.items():
        check(2850)
        result[backend]=corpus.evaluate(det,output/backend)
        print(label,backend,'COCO',result[backend]['AP'],result[backend]['AP50'],flush=True)
    (report/'summary.json').write_text(json.dumps(result,indent=2),encoding='utf-8')
    return result


if __name__=='__main__':
    cli=argparse.ArgumentParser(description=__doc__)
    cli.add_argument('--models',nargs='+',choices=['v5s','v8n'],default=['v5s','v8n'])
    cli.add_argument('--sizes',nargs='+',type=int,choices=[320,416,640],default=[320])
    cli.add_argument('--count',type=int,default=128)
    cli.add_argument('--activation',choices=['native','decomposed','hardswish','hardswish_pair','native_pair','leaky_ablation','leaky_ablation_pair','leaky14_pair'],default='native')
    cli.add_argument('--no-onnx',action='store_true')
    cli.add_argument('--candidate')
    args=cli.parse_args()
    # 〔原第 199 行〕严格单线程 CPU 方式便于在同机进行硬件综合时限制影响。
    # 命令行同时支持两个固定输入尺寸，注意对照同样输入大小的结果。
    torch.set_num_threads(1)
    torch.set_num_interop_threads(1)
    cv2.setNumThreads(1)
    for size in args.sizes:
        for model in args.models:benchmark(model,size,args.count,args.activation,not args.no_onnx,args.candidate)
