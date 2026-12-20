"""精度优先MobileNetV2硬件驱动。没有CPU卷积、残差加法或FC回退。"""
import json,time
from pathlib import Path
import numpy as np
from PIL import Image
from dma_base import DMABase
from tiled_graph import TiledGraph,packet
class PrecisionDriver(DMABase):
 def __init__(self,root=None,timeout=15):
  root=Path(root or Path(__file__).resolve().parent)
  self.plan=json.loads((root/'configs/graph_plan.json').read_text(encoding='utf-8'))
  self.params=dict(np.load(root/'weights/int8_parameters.npz',allow_pickle=False))
  assert len([op for op in self.plan['ops'] if op['kind']=='Conv'])==52
  super().__init__(root,timeout)
  self.engine=TiledGraph(self.plan,self.params,self.transact)
 def loopback(self,n=1024):
  a=(np.arange(n,dtype=np.uint32)*123456789).astype('<u4');b,m=self.transact(packet(6,a),n)
  assert np.array_equal(a,b);return m
 def preprocess(self,path):
  raw=np.asarray(Image.open(path).convert('L').resize((256,256),getattr(Image,'Resampling',Image).BILINEAR),np.uint8)
  if not hasattr(self,'pixel_lut'):
   x=np.repeat(np.arange(256,dtype=np.uint8)[None,None,:].astype(np.float32)/np.float32(255),3,axis=0)
   x=(x-np.array([.485,.456,.406],np.float32)[:,None,None])/np.array([.229,.224,.225],np.float32)[:,None,None]
   v=x.astype(np.float64)/self.plan['input_scale'];q=np.clip(np.sign(v)*np.floor(np.abs(v)+.5),-127,127).astype(np.int8)
   self.pixel_lut=q[:,0,:]
  if hasattr(self,'apply_lut'):
   q=np.empty((3,256,256),dtype='i1')
   assert raw.shape==(256,256) and raw.flags.c_contiguous and self.pixel_lut.flags.c_contiguous
   self.apply_lut(raw.ctypes.data,self.pixel_lut.ctypes.data,q.ctypes.data)
  else:q=np.take(self.pixel_lut,raw,axis=1)
  return raw,q
 def infer_quantized(self,q,capture=False,check=None):return self.engine.infer_quantized(q,capture,check)
 def infer_image(self,path,capture=False,check=None):
  t=time.perf_counter();raw,q=self.preprocess(path);prep=(time.perf_counter()-t)*1000
  result=self.infer_quantized(q,capture,check);result.update(raw=raw,preprocess_ms=prep,end_to_end_ms=(time.perf_counter()-t)*1000)
  return result
