"""PyTorch 重放这里的 YOLO 检测头。仅支持经审计的 XIR 浮点图及其显式 fix 节点。

以 NCHW 存放实际激活，单独检查 XIR 传输布局。只读图中常量，不装载 PyTorch 对象。
"""
from collections import Counter
from pathlib import Path
import os
os.environ.setdefault('OMP_NUM_THREADS','1')
os.environ.setdefault('OPENBLAS_NUM_THREADS','1')
os.environ.setdefault('MKL_NUM_THREADS','1')
import numpy as np
import torch
from torch.nn import functional as F
from xir_fields import graph


def require(condition, message):
    if not condition:
        raise ValueError(message)


def configure():
    torch.set_num_threads(1)
    torch.set_num_interop_threads(1)
    torch.backends.cudnn.allow_tf32=False
    torch.backends.cuda.matmul.allow_tf32=False
    torch.backends.cudnn.benchmark=False
    torch.backends.cudnn.deterministic=True


def rounding(x, position):
    factor=2.**position
    return torch.clamp(torch.floor(x*factor+.5),-128,127)/factor


def quant(x, attrs):
    require(attrs['bit_width']==8 and attrs['if_signed'] and attrs['round_mode']=='DPU_ROUND',
            '仅支持本模型有符号 INT8 和 DPU_ROUND')
    return rounding(x,attrs['fix_point'])


def layout(shape, dimension):
    if dimension=='NHWC':
        return shape[1],shape[2],shape[3]
    if dimension=='NCHW':
        return shape[2],shape[3],shape[1]
    raise ValueError('未知布局')


def head(shape, size):
    require(len(shape)==4 and shape[0]==1 and shape[1]==shape[2] and size%shape[1]==0, '检测头形状')
    stride=size//shape[1]
    require(stride in (8,16,32) and shape[3] in (255,64,80), '输出维度')
    return {255:'p',64:'box',80:'cls'}[shape[3]]+str(stride)


def signatures(nodes):
    ids={k:i for i,k in enumerate(nodes)}
    lost=[]
    for i,n in enumerate(nodes.values()):
        inputs=n.args.get('input',[])
        if n.kind=='concat' and len(inputs)!=len(set(inputs)):
            lost.append(dict(position=i,sources=[ids[s] for s in inputs],shape=list(n.shape)))
    return lost


class DetectorXIR:
    def __init__(self, path, device='cpu', nndct_gate=False):
        self.nndct_gate=nndct_gate
        self.g=graph(path)
        self.device=torch.device(device)
        self.params={}
        self.sequence=[]
        self.usage=Counter()
        self.heads={}
        self.operators=Counter(x.kind for x in self.g.values())
        if self.operators['aten::split_with_sizes']:
            raise ValueError('遇到无法可靠重建多输出的 aten::split_with_sizes，拒绝执行原始失配图')
        require(not signatures(self.g),'存在 concat 重复边')
        inputs=[n for n in self.g.values() if n.kind=='data']
        require(len(inputs)==1,'需要唯一输入')
        shape=inputs[0].shape
        require(shape[0]==1 and shape[-1]==3 and shape[1]==shape[2] and shape[1]%32==0,'输入形状')
        self.size=shape[1]
        done=set()
        formats={}
        for key,n in self.g.items():
            k=n.kind
            deps=[v for values in n.args.values() for v in values]
            require(set(deps)<=done,'图不是前序排列')
            done.add(key)
            if k=='const':
                require(n.bits==32 and n.dtype==4,'非浮点常量')
                array=np.frombuffer(n.attrs['data'],dtype='<f4').reshape(n.shape).copy()
                self.params[key]=torch.from_numpy(array).to(self.device)
                continue
            if k=='fix' and deps[0] in self.params:
                self.params[key]=quant(self.params[deps[0]],n.attrs)
                continue
            if k=='conv2d':
                weight=n.args['weights'][0]
                require(weight in self.params and n.args['bias'][0] in self.params,'卷积参数')
                require(n.attrs['group']==1 and n.attrs['dilation']==[1,1],'组卷积或膨胀参数')
                require(n.attrs['stride'][0]==n.attrs['stride'][1] and len(set(n.attrs['pad']))==1,'卷积布局')
                self.params[weight]=self.params[weight].permute(0,3,1,2).contiguous()
            source=n.args.get('input',[])
            dynamic=[s for s in source if s not in self.params]
            order='NHWC' if k=='data' else formats[dynamic[0]]
            require(all(formats[x]==order for x in dynamic),'输入布局混合')
            if len(dynamic)!=len(source):
                require(k=='mul' and len(dynamic)==1 and len(source)==2,'常量输入位置')
                require(all(self.params[q].numel()==1 for q in source if q in self.params),'乘法常量应为标量')
            if k=='transpose':
                # 用来源和形状验证转置方向，实际 NCHW 张量无需重复搬运。
                perm=n.attrs['order']
                require((order,perm) in [('NHWC',[0,3,1,2]),('NCHW',[0,2,3,1])],'转置方向')
                order='NCHW' if order=='NHWC' else 'NHWC'
            if k in ('conv2d','concat','maxpool2d','resize'):
                require(order=='NHWC','卷积或重排不符合 XIR 端口顺序')
            if k=='concat':require(n.attrs['axis']==3,'拼接轴')
            if k=='resize':
                require(n.attrs['scale']==[2.,2.] and n.attrs['mode']=='NEAREST'
                        and not n.attrs['align_corners'] and not n.attrs['half_pixel_centers'],'上采样')
            if k=='maxpool2d':
                require(n.attrs['kernel']==[5,5] and n.attrs['stride']==[1,1]
                        and n.attrs['pad']==[2,2,2,2] and n.attrs['pad_mode']=='FLOOR','池化布局')
            formats[key]=order
            self.sequence.append((n,source,layout(n.shape,order)))
            self.usage.update(source)
        for n,_,_ in self.sequence:
            if self.usage[n.name]==0:
                require(n.kind=='fix' and formats[n.name]=='NHWC','输出必须有显式量化位置')
                tag=head(n.shape,self.size)
                require(tag not in self.heads,'检测头重复')
                self.heads[tag]=(n.name,n.attrs['fix_point'])
        require(set(self.heads) in ({'p8','p16','p32'},{'box8','box16','box32','cls8','cls16','cls32'}),'检测头不完整')

    @torch.no_grad()
    def infer(self, data):
        require(data.dtype==np.uint8 and data.ndim==4 and data.shape[1:]==(self.size,self.size,3),'像素布局')
        cache=self.params.copy()
        usage=self.usage.copy()
        b=data.shape[0]
        x=torch.from_numpy(data.transpose(0,3,1,2).copy()).to(self.device).float()/255.
        for n,source,(h,w,c) in self.sequence:
            values=[cache[s] for s in source]
            v=values[0] if values else None
            k=n.kind
            if k=='data':y=x
            elif k=='fix':y=quant(v,n.attrs)
            elif k=='conv2d':
                weights=self.params[n.args['weights'][0]]
                bias=self.params[n.args['bias'][0]]
                y=F.conv2d(v,weights,bias,stride=n.attrs['stride'][0],padding=n.attrs['pad'][0])
            elif k=='transpose':y=v
            elif k=='aten::silu':y=F.silu(v)
            elif k=='add':y=v+values[1]
            elif k=='concat':y=torch.cat(values,dim=1)
            elif k=='maxpool2d':y=F.max_pool2d(v,5,stride=1,padding=2)
            elif k=='resize':y=F.interpolate(v,scale_factor=2,mode='nearest')
            elif k=='hard-sigmoid':y=F.relu6(v+3.)/6.
            elif k=='mul':
                y=v*values[1]
                if self.nndct_gate and self.g[source[0]].kind=='hard-sigmoid':
                    # 模拟 NNDCT 的 7 位门控。导出到某些拼接分支的 XIR 缺少此 fix，不可默认补入。
                    y=rounding(y,7)
            else:raise ValueError('不支持的操作符 '+k)
            require(tuple(y.shape)==(b,c,h,w),'输出维度异常 '+n.name)
            cache[n.name]=y
            for s in source:
                usage[s]-=1
                if usage[s]==0:del cache[s]
        return {key:cache[name].cpu().numpy().copy() for key,(name,_) in self.heads.items()}

