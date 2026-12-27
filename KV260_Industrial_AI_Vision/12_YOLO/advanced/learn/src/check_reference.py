"""Check portable cores independently against installed Ultralytics primitives and Torchvision NMS.

No upstream executable checkpoint is loaded. Only two allowlisted archives, read via convert_public,
are used. Legacy v5's Detect operates via its original conv modules followed by Torch equations.
"""
import os
os.environ['YOLO_OFFLINE']='true'
os.environ['YOLO_AUTOINSTALL']='false'
from pathlib import Path
import json
import numpy as np
import torch
import torchvision
import ultralytics
from ultralytics.nn import modules as official
from benchmark_data import TestSet,ROOT,PRIV
from graph import load_core
from convert_public import open_public
from postprocess import normalized, raw_boxes,nms


# 〔原第 22 行〕用本机已安装并记录版本的上游基础模块恢复参考计算。
# 读取严格限制在已审核的公开模型，不执行下载仓库中的训练入口。
def restore_reference(model):
    # Bind only audited layers to the installed maintained implementation. Never import a dynamic path.
    ck,_=open_public(model)
    net=ck['model'].float().eval()
    kinds={'C3','C2f','Conv','Concat','Bottleneck','SPPF','DFL'}
    if model=='v8n':kinds.add('Detect')
    table={name:getattr(official,name) for name in kinds}
    for node in net.modules():
        cls=type(node)
        if cls.__module__.startswith(('ultralytics.','models.')) and cls.__name__ in table:
            node.__class__=table[cls.__name__]
    return net


def xywh_to_xyxy(x):
    return torch.cat((x[:,:2]-x[:,2:]*.5,x[:,:2]+x[:,2:]*.5),1)


# 〔原第 40 行〕按原始 from 图层连接逐步生成特征图。参考路径和自建核心不共享同一个后处理实现，
# 便于发现数值定义错误。
def reference(net,img,key,threshold=.25):
    values=[]
    for layer in net.model[:-1]:
        x=img if layer.i==0 else values[-1]
        if layer.f!=-1:
            x=[values[j] for j in layer.f] if isinstance(layer.f,list) else values[layer.f]
        values.append(layer(x))
    head=net.model[-1]
    source=[values[j] for j in head.f]
    out=[]
    if key=='v8n':
        # 〔原第 51 行〕v8 分开取 64 个回归通道和 80 个类别通道，再让参考头完成框解码。
        # 这个张量边界也用于检查计算核是否少了一张检测图。
        for j,f in enumerate(source):out.extend([head.cv2[j](f),head.cv3[j](f)])
        y,_=head(source)
        y=y[0].transpose(0,1)
        boxes=xywh_to_xyxy(y[:,:4])
        conf,kind=y[:,4:].max(1)
    else:
        boxes=[]
        scores=[]
        # 〔原第 59 行〕v5 的三组卷积头先保存未激活输出，再用 Torch 和原始网格锚框公式执行参考解码，
        # 保留宽高单位和中心偏移。
        for j,f in enumerate(source):
            t=head.m[j](f)
            out.append(t)
            s=t.shape[2]
            p=t.reshape(3,85,s,s).permute(0,2,3,1).sigmoid()
            row,col=torch.meshgrid(torch.arange(s),torch.arange(s),indexing='ij')
            grid=torch.stack((col,row),-1)
            center=(2.*p[...,:2]+grid-.5)*head.stride[j]
            wh=(2.*p[...,2:4]).square()*head.anchors[j].reshape(3,1,1,2)*head.stride[j]
            boxes.append(xywh_to_xyxy(torch.cat((center,wh),-1).reshape(-1,4)))
            scores.append((p[...,4:5]*p[...,5:]).reshape(-1,80))
        boxes=torch.cat(boxes)
        conf,kind=torch.cat(scores).max(1)
    valid=conf>=threshold
    pred=torch.cat((boxes[valid],conf[valid,None],kind[valid,None].float()),1)
    # 〔原第 74 行〕参考使用 torchvision 分类别 batched_nms，置信度默认 0.25、IoU 0.45。与 NumPy
    # 的稳定贪心路径分别计算，不默认平分时次序相同。
    indexes=torchvision.ops.batched_nms(pred[:,:4],pred[:,4],pred[:,5].long(),.45)[:300]
    return out,pred.numpy(),pred[indexes].numpy()


@torch.no_grad()
def check(model,corpus,size=320):
    core,meta=load_core(PRIV/'fp'/model)
    ref=restore_reference(model)
    n=0
    raw_max=0.
    post_max=0.
    class_max=0.
    nms_max=0.
    pre=0
    post=0
    nms_count_changed=[]
    # 〔原第 90 行〕每张图只做一次预处理，后续两条计算路径加载相同像素。
    # 统计三尺度头中的全部数值差异和框坐标、得分差异。
    for i,key in enumerate(corpus.ids):
        pix,inv=corpus.image(i,size)
        img=torch.from_numpy(np.ascontiguousarray(normalized(pix).transpose(2,0,1)[None]))
        src,before,after=reference(ref,img,model)
        ours=core(img)
        if len(ours)!=len(src):raise ValueError('head count differs')
        for a,b in zip(ours,src):
            n+=a.numel()
            raw_max=max(raw_max,float((a-b).abs().max()))
        rows=raw_boxes([v.numpy() for v in ours],meta,size)
        if before.shape!=rows.shape:raise ValueError((key,'pre-NMS shape',before.shape,rows.shape))
        if len(rows):
            pre+=len(rows)
            post_max=max(post_max,float(np.max(np.abs(before[:,:4]-rows[:,:4]))))
            class_max=max(class_max,float(np.max(np.abs(before[:,4]-rows[:,4]))))
            if not np.array_equal(before[:,5],rows[:,5]):raise ValueError('class ids differ')
        # 〔原第 106 行〕比较最终保留数量、类别和位置。必要时排序再比较几何误差，
        # 避免把相同集合的显示次序误判为数值错误。
        selected=nms(rows)
        post+=len(selected)
        if len(selected)!=len(after):
            nms_count_changed.append(key)
        elif len(selected):
            # Compare the sorted sets to avoid false failures from exact ties.
            aa=selected[np.lexsort((selected[:,0],selected[:,1],selected[:,5]))]
            bb=after[np.lexsort((after[:,0],after[:,1],after[:,5]))]
            nms_max=max(nms_max,float(np.max(np.abs(aa-bb))))
    # 〔原第 115 行〕报告记录 torch、torchvision 和 ultralytics 的具体版本。
    # 软件等价性只针对本次固定输入和公开子集。
    result=dict(model=model,image_count=corpus.n,size=size,library_ultralytics=ultralytics.__version__,
                torchvision=torchvision.__version__,torch=torch.__version__,raw_elements=n,raw_max_abs=raw_max,
                threshold=.25,iou=.45,pre_nms_count=pre,post_nms_count=post,max_box_delta_pixels=post_max,
                max_score_delta=class_max,nms_count_mismatch_image_ids=nms_count_changed,nms_max_delta=nms_max,
                reference='Ultralytics blocks, native Detect v8 or checkpoint conv + Torch decode v5, Torchvision batched NMS')
    dest=ROOT/'reports'/f'{model}_{size}_native'
    dest.mkdir(exist_ok=True,parents=True)
    (dest/'reference.json').write_text(json.dumps(result,indent=1),encoding='utf-8')
    print(result)


if __name__=='__main__':
    torch.set_num_threads(1)
    torch.set_num_interop_threads(1)
    val=TestSet()
    for name in ('v5s','v8n'):check(name,val)
