"""预先打包固定权重和参数；仅改变PS布局准备，CNN算术仍由PL执行。"""
import numpy as np
from tiled_graph import TiledGraph,words,packet

class OptimizedGraph(TiledGraph):
 def __init__(self,plan,params,transport):
  super().__init__(plan,params,transport);self.fixed={};self.headers={}
  for op in plan['ops']:
   key=op['id']
   if op['kind']=='Conv':
    w=params[key+'_weight'];co,ci,kh,kw=w.shape
    for c in range(0,co,4):
     valid=min(4,co-c);ww=np.zeros((4,ci,kh,kw),np.int8);ww[:valid]=w[c:c+valid]
     b=np.zeros(4,np.int32);m=np.ones(4,np.int32);s=np.ones(4,np.int32)
     b[:valid]=params[key+'_bias'][c:c+valid];m[:valid]=params[key+'_multiplier'][c:c+valid];s[:valid]=params[key+'_shift'][c:c+valid]
     self.fixed[key,c]=(words(ww.transpose(1,2,3,0)),np.concatenate([b,m,s]).view('<u4'))
   elif op['kind']=='Gemm':
    ci=params[key+'_weight'].shape[1];w=np.zeros((20,ci),np.int8);w[:19]=params[key+'_weight']
    b=np.zeros(20,np.int32);m=np.ones(20,np.int32);s=np.ones(20,np.int32)
    b[:19]=params[key+'_bias'];m[:19]=params[key+'_multiplier'];s[:19]=params[key+'_shift']
    self.fixed[key,0]=(words(w.reshape(5,4,ci).transpose(0,2,1)),np.concatenate([b,m,s]).view('<u4'))
  # 缓存中仅有固定权重、偏置及重重量化参数；输入图片和特征图不缓存。
  for w,t in self.fixed.values():w.flags.writeable=False;t.flags.writeable=False

 def pack(self,code,a,fixed,cin=1,cout=4,ih=1,iw=1,oh=1,ow=1,k=1,stride=1,relu=False,nvec=0):
  a=words(a);w,tail=fixed
  assert 0<len(a)<=32768 and len(w)<=8192
  key=(code,len(a),len(w),cin,cout,ih,iw,oh,ow,k,stride,int(relu),nvec)
  if key not in self.headers:
   h=np.array([0x50414331,*key,0,0],dtype='<u4');h.flags.writeable=False;self.headers[key]=h
  return np.concatenate((self.headers[key],a,w,tail))

 def node(self,op,args):
  p=self.p;key=op['id'];kind=op['kind']
  if kind=='Conv':
   a=args[0];w=p[key+'_weight'];co,ci,kh,kw=w.shape;sh,sw=op['stride'];assert sh==sw and kh==kw
   dw=op['groups']!=1;assert op['groups']==1 or op['groups']==co==a.shape[0]
   shape=op['output_shape'];out=np.empty(shape,np.int8);H,W=shape[-2:];th=H;tw=W
   # 包含halo的块必须完整放入131072字节BRAM。深度卷积一次只取4通道。
   while (4 if dw else ci)*((th-1)*sh+kh)*((tw-1)*sw+kw)>131072:
    if th>=tw:th=max(1,th//2)
    else:tw=max(1,tw//2)
   top,left,bot,right=op['pads']
   padded=np.pad(a,((0,0),(top,bot),(left,right)),constant_values=0)
   for c in range(0,co,4):
    valid=min(4,co-c)
    fixed=self.fixed[(key,c)]
    for y in range(0,H,th):
     for x in range(0,W,tw):
      hh=min(th,H-y);wwidth=min(tw,W-x);ih=(hh-1)*sh+kh;iw=(wwidth-1)*sw+kw
      if dw:
       aa=np.zeros((4,ih,iw),np.int8);aa[:valid]=padded[c:c+valid,y*sh:y*sh+ih,x*sw:x*sw+iw]
      else:aa=padded[:,y*sh:y*sh+ih,x*sw:x*sw+iw]
      tx=self.pack(7 if dw else 0,aa,fixed,cin=1 if dw else ci,ih=ih,iw=iw,oh=hh,ow=wwidth,k=kh,stride=sh,relu=op.get('activation')=='relu6')
      result=self.call(tx,hh*wwidth).view(np.int8).reshape(hh,wwidth,4).transpose(2,0,1)
      out[c:c+valid,y:y+hh,x:x+wwidth]=result[:valid]
   return out
  if kind=='Add':
   flat=[a.reshape(-1) for a in args];out=np.empty(flat[0].shape,np.int8)
   for start in range(0,len(out),65536):
    n=min(65536,len(out)-start);assert n%4==0
    if hasattr(self,'tx') and len(flat)==2 and all(x.dtype==np.int8 and x.size==out.size for x in flat):
     if not hasattr(self,'add_templates'):self.add_templates={}
     if (key,n) not in self.add_templates:
      proto=packet(2,np.zeros(2*n,np.int8),b=[0]*4,m=[int(p[key+'_m0']),int(p[key+'_m1']),1,1],s=[int(p[key+'_s0']),int(p[key+'_s1']),14,1],nvec=n//4)
      self.add_templates[key,n]=(proto[:16].copy(),proto[-12:].copy())
     tx=self.tx[:28+n//2]
     tx[:16],tx[-12:]=self.add_templates[key,n]
     data=tx[16:-12].view(np.int8)
     data[:n]=flat[0][start:start+n]
     data[n:]=flat[1][start:start+n]
     out[start:start+n]=self.call(tx,n//4).view(np.int8)
     continue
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
   a=args[0].astype('<i4');ci=a.size
   tx=self.pack(5,a,self.fixed[(key,0)],cin=ci,cout=20)
   y=self.call(tx,20).view('<i4');assert int(y[19])==int(y[:19].argmax())
   return y[:19]
  raise ValueError('硬件未实现算子 '+kind)
