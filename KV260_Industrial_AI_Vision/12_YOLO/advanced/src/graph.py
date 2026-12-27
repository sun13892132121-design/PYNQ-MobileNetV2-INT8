"""Portable detector cores for a fixed-shape graph, torch 1.12 through 2.5.

The three-scale heads stop at convolution. Decoding, score filtering and NMS run
separately. We preserve the affine layers, activations and skip connections from
the pinned public YOLOv5s v7.0 and YOLOv8n 8.3 asset checkpoints. No downloads.
"""
import json, copy
from pathlib import Path
import torch
import torch.nn as nn


class SplitSiLU(nn.Module):
    def forward(self, x):
        return x * torch.sigmoid(x)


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
            if self.kind=='C2f' and name=='cv1' and variation.endswith('_pair'):
                # Split output channels in the tensor bundle, never in forward().
                child=copy.deepcopy(item)
                conv=child['children']['conv']['kwargs']
                bn=child['children']['bn']['kwargs']
                assert conv['groups']==1 and conv['out_channels']==2*self.channels==bn['num_features']
                conv['out_channels']=self.channels
                bn['num_features']=self.channels
                self.cv1p=make_block(child,variation)
                self.cv1q=make_block(child,variation)
            else:
                self.add_module(name,make_block(item,variation))

    def forward(self,x):
        k=self.kind
        if k=='Conv':
            return self.act(self.bn(self.conv(x)))
        if k=='Bottleneck':
            y=self.cv2(self.cv1(x))
            if self.residual:
                return x+y
            return y
        if k=='C3':
            p=self.m(self.cv1(x))
            q=self.cv2(x)
            return self.cv3(torch.cat((p,q),1))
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
        if k=='SPPF':
            a=self.cv1(x)
            b=self.m(a)
            c=self.m(b)
            d=self.m(c)
            return self.cv2(torch.cat((a,b,c,d),1))
        if k=='Concat':
            return torch.cat(x,self.axis)
        if k=='Head5':
            return self.m[0](x[0]), self.m[1](x[1]), self.m[2](x[2])
        if k=='Head8':
            return (self.cv2[0](x[0]),self.cv3[0](x[0]),
                    self.cv2[1](x[1]),self.cv3[1](x[1]),
                    self.cv2[2](x[2]),self.cv3[2](x[2]))
        raise ValueError(k)


def make_block(spec,variation):
    k=spec['kind']
    if k=='Sequential' or k=='ModuleList':
        seq=[make_block(v,variation) for v in spec['children'].values()]
        return nn.Sequential(*seq) if k=='Sequential' else nn.ModuleList(seq)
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


class DetectorCore(nn.Module):
    def __init__(self,meta,variation='native'):
        super().__init__()
        mode='hardswish_pair' if variation=='leaky14_pair' else variation
        self.model=nn.ModuleList(make_block(s,mode) for s in meta['layers'])
        if variation=='leaky14_pair':
            # VAI release job open_v8c assigned exactly these 14 Hardswish outputs to CPU.
            targets=[self.model[i].cv1p for i in (2,4,6,8,12,15,18,21)]
            targets+=[self.model[i].m[0].cv2 for i in (12,15,18,21)]
            targets+=[self.model[i] for i in (16,19)]
            for block in targets:
                if not isinstance(block.act,nn.Hardswish):raise ValueError('unexpected activation type')
                block.act=nn.LeakyReLU(0.1015625,inplace=False)
        self.srcs=[s['from'] for s in meta['layers']]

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
    model.load_state_dict(state,strict=True)
    model.eval()
    return model,meta


def output_names(meta):
    if meta['family']=='v5s':return ['p8','p16','p32']
    return ['box8','cls8','box16','cls16','box32','cls32']


def expected_output_shapes(meta,size):
    if size%32:raise ValueError('input size must be divisible by 32')
    channels=[255] if meta['family']=='v5s' else [64,80]
    return [(1,c,size//stride,size//stride) for stride in meta['stride'] for c in channels]
