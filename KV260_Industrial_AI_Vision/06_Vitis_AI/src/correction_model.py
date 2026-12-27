"""固定 NNDCT 的所有定点位置，用训练集上的浮点教师纠正少量权重的取整方向。

不更新原始网络，不读测试集。仅在新模型中调节卷积和分类头的量化格点。
输出必须再次由 Vitis AI 3.0 的 test/export 和 vai_c_xir 编译，在实际 DPU 复核。
"""
from pathlib import Path
import os,sys,math,hashlib,json,collections
from reference import torch,np,F,graph,LUT
nn=torch.nn

class Activation(torch.autograd.Function):
    @staticmethod
    def forward(ctx,x,s):
        return (x*s).add_(.5).floor_().clamp_(-128,127).div_(s)
    @staticmethod
    def backward(ctx,dy):
        return dy,None

class Lattice(torch.autograd.Function):
    @staticmethod
    def forward(ctx,v,s):
        ctx.s=s
        return v.round().clamp_(-128,127).div_(s)
    @staticmethod
    def backward(ctx,grad):
        return grad/ctx.s,None

def _integer_diff(original,reference,scale):
    base=reference*scale
    if not torch.equal(base,base.round()):raise ValueError('XIR constants should have exact dyadic values')
    difference=original*scale-base
    return base+difference.clamp(-.498,.498),base

class Layer(nn.Module):
    def __init__(self,origin,wq,bq,ws,bs,act,activation,groups=1,stride=1,pad=0):
        super().__init__()
        self.ws=ws;self.bs=bs;self.act=act;self.activation=activation
        self.groups=groups;self.stride=stride;self.pad=pad
        for name,s,q,t in [('w',ws,wq,origin[0]),('b',bs,bq,origin[1])]:
            base,anchor=_integer_diff(t,q,s)
            self.register_buffer(name+'_base',base.detach())
            self.register_buffer(name+'_anchor',anchor.detach())
            setattr(self,name,nn.Parameter(torch.zeros_like(q)))
    def params(self):
        return Lattice.apply(self.w_base+self.w,self.ws),Lattice.apply(self.b_base+self.b,self.bs)
    def forward(self,x):
        w,b=self.params()
        if self.activation=='linear':x=F.linear(x,w,b)
        else:
            x=F.conv2d(x,w,b,stride=self.stride,padding=self.pad,groups=self.groups)
            if self.activation=='relu6':x=F.relu6(x)
            elif self.activation!='none':raise ValueError(self.activation)
        return Activation.apply(x,self.act)
    @torch.no_grad()
    def clamp_correction(self,bound):
        for p in (self.w,self.b):p.clamp_(-bound,bound)

def add_scale(fix):
    if fix.kind!='fix' or fix.attrs['bit_width']!=8:raise ValueError('expect int8 fix')
    return 2.**fix.attrs['fix_point']

def array(n,order=None):
    y=np.frombuffer(n.attrs['data'],dtype='<f4').reshape(n.shape)
    if order:y=y.transpose(order)
    return torch.from_numpy(y.copy())
def bn_name(prefix):
    left,i=prefix.rsplit('.',1)
    return left+'.'+str(int(i)+1)

class Correctable(nn.Module):
    def __init__(self,original,job):
        super().__init__()
        meta=json.loads((job/'quant/ptq.json').read_text())
        if meta['policy']!='preserve' or not meta['train_only']:raise ValueError('expected ReLU6 baseline')
        nodes=graph(job/'quant/MobileNetV2_int.xmodel')
        active=[n for n in nodes.values() if n.kind not in ('stack','const') and
                not (n.kind=='fix' and nodes[n.args['input'][0]].kind=='const')]
        self.blocks=nn.ModuleList([nn.ModuleList() for _ in range(19)])
        self.names=[[] for _ in range(19)]
        self.adds={}
        mods=dict(original.named_modules())
        convs=iter((k,m) for k,m in mods.items() if isinstance(m,nn.Conv2d))
        self.input_scale=add_scale(active[1]);index=2
        while index<len(active):
            n=active[index];a=n.attrs
            if n.kind in ('conv2d','depthwise-conv2d'):
                name,conv=next(convs)
                if not name.startswith('features.'):raise ValueError(name)
                stage=int(name.split('.')[1])
                bn=mods[bn_name(name)]
                wname=n.args['weights'][0];bname=n.args['bias'][0]
                if wname!='MobileNetV2__'+name.replace('.','_')+'_weight_fix':raise ValueError(name)
                with torch.no_grad():
                    folded=bn.weight/torch.sqrt(bn.running_var+bn.eps)
                    ow=conv.weight*folded.reshape(-1,1,1,1)
                    ob=bn.bias-bn.running_mean*folded
                order=(3,0,1,2) if n.kind=='depthwise-conv2d' else (0,3,1,2)
                wk=nodes[wname];bk=nodes[bname]
                w=array(nodes[wk.args['input'][0]],order)
                b=array(nodes[bk.args['input'][0]])
                idx=index+1
                activation='none'
                if active[idx].kind=='relu6':activation='relu6';idx+=1
                fix=add_scale(active[idx])
                if ow.shape!=w.shape or ob.shape!=b.shape or conv.groups!=a['group']:
                    raise ValueError('incorrect folding dimensions')
                self.blocks[stage].append(Layer((ow,ob),w,b,add_scale(wk),add_scale(bk),fix,activation,
                    a['group'],a['stride'][0],a['pad'][0]))
                self.names[stage].append(name)
                index=idx+1
            elif n.kind=='add':
                if not original.features[stage].use_res_connect:raise ValueError('unmatched residual')
                self.adds[stage]=add_scale(active[index+1])
                index+=2
            elif n.kind=='avgpool2d':
                if active[index+1].kind!='mul' or a['kernel']!=[8,8]:raise ValueError('pool shape')
                factor=nodes[active[index+1].args['input'][1]]
                if array(factor).item()!=1.:raise ValueError('pool factor')
                self.pool_scale=add_scale(active[index+2]);index+=3
            elif n.kind=='reshape':index+=1
            elif n.kind=='matmul':
                fc=original.classifier[1]
                wk=nodes[n.args['input'][1]];bk=nodes[n.args['bias'][0]]
                w=array(nodes[wk.args['input'][0]]);b=array(nodes[bk.args['input'][0]])
                self.fc=Layer((fc.weight.detach(),fc.bias.detach()),w,b,add_scale(wk),add_scale(bk),
                    add_scale(active[index+1]),'linear')
                index+=2
            else:raise ValueError('unsupported student graph '+n.kind)
        if next(convs,None) is not None or len(self.adds)!=10:raise ValueError('missing layer')
    def layers(self):
        return [(n,layer) for names,b in zip(self.names,self.blocks) for n,layer in zip(names,b)]+[('classifier.1',self.fc)]
    def forward(self,x,features=()):
        x=Activation.apply(x,self.input_scale)
        h=[]
        for i,b in enumerate(self.blocks):
            before=x
            for op in b:x=op(x)
            if i in self.adds:x=Activation.apply(before+x,self.adds[i])
            if i in features:h.append(x)
        x=Activation.apply(F.avg_pool2d(x,8),self.pool_scale).flatten(1)
        return self.fc(x),h
    @torch.no_grad()
    def stats(self):
        total=changed=maximum=0
        for _,layer in self.layers():
            for p,s,orig in zip(layer.params(),[layer.ws,layer.bs],[layer.w_anchor,layer.b_anchor]):
                d=(p*s-orig).abs()
                total+=d.numel();changed+=int((d!=0).sum().item())
                maximum=max(maximum,int(d.max().item()))
        return dict(total=total,changed=changed,max_lsb=maximum)
    @torch.no_grad()
    def export(self,original,out):
        # 回填为原 torchvision 结构，BN 采用等价的单位方差并承载折叠偏置。
        # 参数均在已锁定的二进制定点网格上，再由官方量化器导出。
        state={k:v.detach().cpu().clone() for k,v in original.state_dict().items()}
        mods=dict(original.named_modules())
        for n,layer in self.layers():
            w,b=layer.params()
            state[n+'.weight']=w.detach().cpu().contiguous()
            if n=='classifier.1':state[n+'.bias']=b.detach().cpu().contiguous()
            else:
                bn=bn_name(n)
                state[bn+'.weight'].fill_(1.)
                state[bn+'.bias']=b.detach().cpu().contiguous()
                state[bn+'.running_mean'].zero_()
                state[bn+'.running_var'].fill_(1.-mods[bn].eps)
        torch.save(state,out,pickle_protocol=2)

