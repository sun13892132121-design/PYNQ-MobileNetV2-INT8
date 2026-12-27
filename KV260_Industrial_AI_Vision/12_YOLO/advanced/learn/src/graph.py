"""Portable detector cores for a fixed-shape graph, torch 1.12 through 2.5.

The three-scale heads stop at convolution. Decoding, score filtering and NMS run
separately. We preserve the affine layers, activations and skip connections from
the pinned public YOLOv5s v7.0 and YOLOv8n 8.3 asset checkpoints. No downloads.
"""
# 〔原第 7 行〕读图时先区分两种布局。居中填充后的图是 HWC，PyTorch 的卷积要求 NCHW。
# 检测头固定停在卷积输出，候选框解码、阈值和 NMS 在 CPU 侧完成。
import json, copy
from pathlib import Path
import torch
import torch.nn as nn


# 〔原第 13 行〕SiLU 是 x × sigmoid(x)。拆成两个基础算子可用于编译消融。这个类只是可选写法，
# 不能凭函数名判断板上会分配到 DPU。
class SplitSiLU(nn.Module):
    def forward(self, x):
        return x * torch.sigmoid(x)


# 〔原第 18 行〕Block 读取的是经过检查的层说明。记录层来源、残差开关、拼接维及内部通道数。
# 只把参数量和 shape 相同视为必要条件，还要逐元素复验。
class Block(nn.Module):
    def __init__(self, spec, variation):
        super().__init__()
        self.kind=spec['kind']
        self.variation=variation
        self.f=spec.get('from',-1)
        self.residual=spec.get('residual',False)
        self.axis=spec.get('axis',1)
        self.channels=spec.get('channels',0)
        for name,item in spec['children'].items():
            # 〔原第 28 行〕YOLOv8 的 C2f 原来先卷积出 2C 个通道，再分成 p 和 q 两条支路。
            # 旧量化导出可能丢失其中一条边，所以按输出滤波器顺序离线分成两次卷积。
            # 只允许 groups=1，保证两个卷积都能访问原来的全部输入通道。复制说明后再修改，
            # 避免污染后续模型构建。
            if self.kind=='C2f' and name=='cv1' and variation.endswith('_pair'):
                # Split output channels in the tensor bundle, never in forward().
                child=copy.deepcopy(item)
                conv=child['children']['conv']['kwargs']
                bn=child['children']['bn']['kwargs']
                # 〔原第 33 行〕BN 的 num_features 必须跟着输出通道变化。每支占原滤波器一半，总乘加次数不变。
                # 增加算子节点可能影响调度和访存，因此还需比较实板。
                assert conv['groups']==1 and conv['out_channels']==2*self.channels==bn['num_features']
                conv['out_channels']=self.channels
                bn['num_features']=self.channels
                self.cv1p=make_block(child,variation)
                self.cv1q=make_block(child,variation)
            else:
                self.add_module(name,make_block(item,variation))

    def forward(self,x):
        k=self.kind
        # 〔原第 43 行〕标准卷积块顺序是卷积、批归一化、激活。推理时 BN 的统计量不再更新，
        # 编译器可把线性系数折叠到卷积权重和偏置中。
        if k=='Conv':
            return self.act(self.bn(self.conv(x)))
        # 〔原第 45 行〕残差开关来自预训练结构。只有输入和输出尺寸与通道匹配并启用 shortcut 才相加，
        # 整数实现还需对齐两支尺度。
        if k=='Bottleneck':
            y=self.cv2(self.cv1(x))
            if self.residual:
                return x+y
            return y
        # 〔原第 50 行〕v5 的 C3 用一条深支和一条短支，在通道维接起来后用 1×1 融合。不能把 skip
        # 加法和通道拼接混为一谈。
        if k=='C3':
            p=self.m(self.cv1(x))
            q=self.cv2(x)
            return self.cv3(torch.cat((p,q),1))
        # 〔原第 54 行〕v8 的 C2f 保留 p、初始 q 以及每级瓶颈的中间 q。拼接顺序一旦颠倒，后续 1×1
        # 卷积读到的通道语义就会变化。
        if k=='C2f':
            if self.variation.endswith('_pair'):
                p=self.cv1p(x)
                q=self.cv1q(x)
            else:
                p,q=self.cv1(x).split((self.channels,self.channels),1)
            parts=[p,q]
            for step in self.m:
                q=step(q)
                parts.append(q)
            return self.cv2(torch.cat(parts,1))
        # 〔原第 65 行〕SPPF 连做三次同一池化。对步幅 1 的 5×5 池化，有效感受野逐次扩大到 5、9、13。
        # 四支同一空间大小才能拼接。
        if k=='SPPF':
            a=self.cv1(x)
            b=self.m(a)
            c=self.m(b)
            d=self.m(c)
            return self.cv2(torch.cat((a,b,c,d),1))
        if k=='Concat':
            return torch.cat(x,self.axis)
        # 〔原第 73 行〕输入 320×320，步幅 8、16、32 时网格边长分别为 40、20、10。v5 的每个位置有 3 个
        # anchor，各自输出 4 个几何量、1 个目标分数和 80 个类别，共 255 个通道。
        if k=='Head5':
            return self.m[0](x[0]), self.m[1](x[1]), self.m[2](x[2])
        # 〔原第 75 行〕v8 每尺度输出两张图。框分支 64 通道对应 4 个方向 × 16 个离散距离，类别分支 80
        # 通道。这里不执行 DFL 期望和 NMS。
        if k=='Head8':
            return (self.cv2[0](x[0]),self.cv3[0](x[0]),
                    self.cv2[1](x[1]),self.cv3[1](x[1]),
                    self.cv2[2](x[2]),self.cv3[2](x[2]))
        raise ValueError(k)


# 〔原第 82 行〕递归构建白名单模块，不解释任意字符串源码。Sequential 依次执行，ModuleList
# 只保存子层，具体拓扑由 forward 控制。
def make_block(spec,variation):
    k=spec['kind']
    if k=='Sequential' or k=='ModuleList':
        seq=[make_block(v,variation) for v in spec['children'].values()]
        return nn.Sequential(*seq) if k=='Sequential' else nn.ModuleList(seq)
    # 〔原第 87 行〕激活变体从这里注入。把 SiLU 换成 HardSwish 会改变函数值，由此带来的精度变化需和
    # INT8 误差分开测。_pair 只控制 C2f 分支写法。
    if k=='SiLU':
        if variation.endswith('_pair'):variation=variation[:-5]
        if variation=='native':return nn.SiLU(inplace=False)
        if variation=='decomposed':return SplitSiLU()
        if variation=='hardswish':return nn.Hardswish(inplace=False)
        if variation=='leaky_ablation':return nn.LeakyReLU(0.1015625,inplace=False)
        raise ValueError('unsupported activation')
    leaves={'Conv2d':nn.Conv2d,'BatchNorm2d':nn.BatchNorm2d,'MaxPool2d':nn.MaxPool2d,
            'Upsample':nn.Upsample,'Identity':nn.Identity}
    if k in leaves:
        kw=dict(spec['kwargs'])
        for key,val in list(kw.items()):
            if isinstance(val,list):kw[key]=tuple(val)
        return leaves[k](**kw)
    return Block(spec,variation)


# 〔原第 104 行〕完整网络是带跨层边的有向无环图。第一步注册子层，使 load_state_dict
# 能严格核对每组参数名称和形状。
class DetectorCore(nn.Module):
    def __init__(self,meta,variation='native'):
        super().__init__()
        mode='hardswish_pair' if variation=='leaky14_pair' else variation
        self.model=nn.ModuleList(make_block(s,mode) for s in meta['layers'])
        # 〔原第 109 行〕仅作为备查的 14 处激活替换实验。位置来自缺失 gate 量化边的观察，
        # 正式单子图方案使用显式门控，不能混写结果。
        if variation=='leaky14_pair':
            # VAI release job open_v8c assigned exactly these 14 Hardswish outputs to CPU.
            targets=[self.model[i].cv1p for i in (2,4,6,8,12,15,18,21)]
            targets+=[self.model[i].m[0].cv2 for i in (12,15,18,21)]
            targets+=[self.model[i] for i in (16,19)]
            for block in targets:
                if not isinstance(block.act,nn.Hardswish):raise ValueError('unexpected activation type')
                block.act=nn.LeakyReLU(0.1015625,inplace=False)
        self.srcs=[s['from'] for s in meta['layers']]

    # 〔原第 119 行〕数据来源 -1 对应前一层结果，整数索引从暂存表取特征，列表索引对应多路输入。
    # 这里保留所有特征便于读图，VART 的生命周期独立由编译图确定。
    def forward(self,x):
        stash=[]
        for block,src in zip(self.model,self.srcs):
            if isinstance(src,list):
                data=[x if i==-1 else stash[i] for i in src]
            elif src!=-1:
                data=stash[src]
            else:
                data=x
            x=block(data)
            stash.append(x)
        return x


# 〔原第 133 行〕第二阶段只读取本地预先核验的纯张量包。摘要用于识别资料版本，不能代替可信来源。
# 旧版 Torch 不支持 weights_only 时，仅允许隔离环境中的已核验张量。
def load_core(folder='.',variation='native'):
    import hashlib
    folder=Path(folder)
    meta=json.loads((folder/'detector.json').read_text(encoding='utf-8'))
    path=folder/'tensors.pt'
    if hashlib.sha256(path.read_bytes()).hexdigest()!=meta['tensor_sha256']:
        raise ValueError('tensor file checksum mismatch')
    # Input is always a pinned, locally produced dict of tensors, not an upstream checkpoint.
    import inspect
    flags={'weights_only':True} if 'weights_only' in inspect.signature(torch.load).parameters else {}
    state=torch.load(str(path),map_location='cpu',**flags)
    if not isinstance(state,dict) or not all(isinstance(v,torch.Tensor) for v in state.values()):
        raise TypeError('tensor dict required')
    model=DetectorCore(meta,variation)
    # 〔原第 147 行〕运行前按输出维切卷积核、BN 的 γ、β、运行均值和方差。计数器是标量，
    # 两支共享数值。快路径的推理图中不应残留 split 或 slice。
    if variation.endswith('_pair'):
        if meta['family']!='v8n':raise ValueError('paired input applies only to v8n')
        for i,spec in enumerate(meta['layers']):
            if spec['kind']!='C2f':continue
            prefix='model.%d.cv1.'%i
            n=spec['channels']
            for k in [a for a in state if a.startswith(prefix)]:
                value=state.pop(k)
                if value.dim():
                    assert value.size(0)==2*n
                    pv=value[:n].contiguous()
                    qv=value[n:].contiguous()
                else:
                    pv=qv=value
                state[k.replace('.cv1.','.cv1p.')]=pv
                state[k.replace('.cv1.','.cv1q.')]=qv
    # 〔原第 163 行〕严格载入可以暴露遗漏的键和错误维度。eval 令 BN 使用归档统计量，
    # 推理调用方仍需使用 no_grad 或 inference_mode 禁止构建梯度图。
    model.load_state_dict(state,strict=True)
    model.eval()
    return model,meta


# 〔原第 168 行〕命名按步幅和功能，而非假设编译器返回顺序。320 输入的 v8 每图有
# (64+80)×(40²+20²+10²)=302,400 项输出。
def output_names(meta):
    if meta['family']=='v5s':return ['p8','p16','p32']
    return ['box8','cls8','box16','cls16','box32','cls32']


def expected_output_shapes(meta,size):
    if size%32:raise ValueError('input size must be divisible by 32')
    channels=[255] if meta['family']=='v5s' else [64,80]
    return [(1,c,size//stride,size//stride) for stride in meta['stride'] for c in channels]
