"""MobileNetV2分块调度：只切片/补零/布局变换，算术均由transport对应的PL完成。

特征图CHW；AXIS每字四个INT8小端；输出每像素四通道。FC/GAP为INT32。
不存在ARM浮点/整数卷积回退。参考运算只放在独立验证脚本。
"""
import time
import numpy as np

def words(a):
 a=np.ascontiguousarray(a).view(np.uint8).reshape(-1)
 if len(a)%4:a=np.pad(a,(0,4-len(a)%4))
 return a.view('<u4')

def packet(code,a,w=None,b=None,m=None,s=None,cin=1,cout=4,ih=1,iw=1,oh=1,ow=1,k=1,stride=1,relu=False,nvec=0):
 a=words(a);w=np.array([],dtype='<u4') if w is None else words(w)
 h=np.array([0x50414331,code,len(a),len(w),cin,cout,ih,iw,oh,ow,k,stride,int(relu),nvec,0,0],dtype='<u4')
 parts=[h,a,w]
 if code not in (4,6):
  for v in (b,m,s):parts.append(np.asarray(v,dtype='<i4').view('<u4'))
 assert 0<len(a)<=32768 and len(w)<=8192
 return np.concatenate(parts)

class TiledGraph:
 def __init__(self,plan,params,transport):self.plan=plan;self.p=params;self.transport=transport;self.stats=[]
 def call(self,tx,n):
  y,info=self.transport(tx,n);self.stats.append(info);return np.asarray(y,dtype='<u4')
 def node(self,op,args):
  p=self.p;key=op['id'];kind=op['kind']
  if kind=='Conv':
   a=args[0];w=p[key+'_weight'];co,ci,kh,kw=w.shape;sh,sw=op['stride'];assert sh==sw and kh==kw
   dw=op['groups']!=1;assert op['groups']==1 or op['groups']==co==a.shape[0]
   shape=op['output_shape'];out=np.empty(shape,np.int8);H,W=shape[-2:];th=min(32,H);tw=min(32,W)
   # 包含halo的块必须完整放入131072字节BRAM。深度卷积一次只取4通道。
   while (4 if dw else ci)*((th-1)*sh+kh)*((tw-1)*sw+kw)>131072:
    if th>=tw:th=max(1,th//2)
    else:tw=max(1,tw//2)
   top,left,bot,right=op['pads']
   padded=np.pad(a,((0,0),(top,bot),(left,right)),constant_values=0)
   for c in range(0,co,4):
    valid=min(4,co-c)
    ww=np.zeros((4,ci,kh,kw),np.int8);ww[:valid]=w[c:c+valid]
    # DW权重只有每通道单个核，布局仍K,LANE；常规卷积IC,K,LANE。
    ww=ww.transpose(1,2,3,0)
    b=np.zeros(4,np.int32);m=np.ones(4,np.int32);s=np.ones(4,np.int32)
    b[:valid]=p[key+'_bias'][c:c+valid];m[:valid]=p[key+'_multiplier'][c:c+valid];s[:valid]=p[key+'_shift'][c:c+valid]
    for y in range(0,H,th):
     for x in range(0,W,tw):
      hh=min(th,H-y);wwidth=min(tw,W-x);ih=(hh-1)*sh+kh;iw=(wwidth-1)*sw+kw
      if dw:
       aa=np.zeros((4,ih,iw),np.int8);aa[:valid]=padded[c:c+valid,y*sh:y*sh+ih,x*sw:x*sw+iw]
      else:aa=padded[:,y*sh:y*sh+ih,x*sw:x*sw+iw]
      tx=packet(7 if dw else 0,aa,ww,b,m,s,cin=1 if dw else ci,ih=ih,iw=iw,oh=hh,ow=wwidth,k=kh,stride=sh,relu=op.get('activation')=='relu6')
      result=self.call(tx,hh*wwidth).view(np.int8).reshape(hh,wwidth,4).transpose(2,0,1)
      out[c:c+valid,y:y+hh,x:x+wwidth]=result[:valid]
   return out
  if kind=='Add':
   flat=[a.reshape(-1) for a in args];out=np.empty(flat[0].shape,np.int8)
   for start in range(0,len(out),65536):
    n=min(65536,len(out)-start);assert n%4==0
    a=np.concatenate([v[start:start+n] for v in flat])
    m=[int(p[key+'_m0']),int(p[key+'_m1']),1,1];s=[int(p[key+'_s0']),int(p[key+'_s1']),14,1]
    tx=packet(2,a,b=[0]*4,m=m,s=s,nvec=n//4)
    out[start:start+n]=self.call(tx,n//4).view(np.int8)
   return out.reshape(args[0].shape)
  if kind=='GlobalAveragePool':
   a=args[0];c,h,w=a.shape;assert h*w%4==0 and a.nbytes<=131072
   tx=packet(4,a,cin=c,ih=h,iw=w)
   return self.call(tx,c).view('<i4').reshape(c,1,1)
  if kind=='Flatten':return args[0].reshape(-1)
  if kind=='Gemm':
   a=args[0].astype('<i4');ci=a.size;w=np.zeros((20,ci),np.int8);w[:19]=p[key+'_weight']
   w=w.reshape(5,4,ci).transpose(0,2,1)
   b=np.zeros(20,np.int32);m=np.ones(20,np.int32);s=np.ones(20,np.int32)
   b[:19]=p[key+'_bias'];m[:19]=p[key+'_multiplier'];s[:19]=p[key+'_shift']
   tx=packet(5,a,w,b,m,s,cin=ci,cout=20)
   y=self.call(tx,20).view('<i4');assert int(y[19])==int(y[:19].argmax())
   return y[:19]
  raise ValueError('硬件未实现算子 '+kind)
 def infer_quantized(self,q,capture=False,check=None):
  self.stats=[];start=time.perf_counter();env={self.plan['input']:q};trace={}
  if not hasattr(self,'release_after'):
   last={n:i for i,op in enumerate(self.plan['ops']) for n in op['inputs']}
   self.release_after=[tuple(n for n in set(op['inputs']) if last[n]==i and n!=self.plan['output']) for i,op in enumerate(self.plan['ops'])]
  for i,op in enumerate(self.plan['ops']):
   y=self.node(op,[env[n] for n in op['inputs']]);env[op['output']]=y
   if capture:trace[op['id']+'_output']=y
   if check is not None:check(op,y,len(self.stats))
   # 当前图只有残差分支引用；及时释放不再使用的张量。
   for name in self.release_after[i]:del env[name]
  logits=env[self.plan['output']].reshape(-1)
  return dict(prediction=int(logits.argmax()),logits=logits,stages=trace,jobs=len(self.stats),
    graph_ms=(time.perf_counter()-start)*1000,core_ms=sum(s.get('core_ms',0) for s in self.stats),transactions=self.stats)
