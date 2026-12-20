"""精度优先MobileNetV2硬件驱动。没有CPU卷积、残差加法或FC回退。"""
import json,time
from pathlib import Path
import numpy as np
from fast_preprocess import NativePreprocess
from dma_base import DMABase
from tiled_graph import TiledGraph,packet
class PrecisionDriver(NativePreprocess, DMABase):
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
 def infer_quantized(self,q,capture=False,check=None):return self.engine.infer_quantized(q,capture,check)
 def infer_image(self,path,capture=False,check=None):
  t=time.perf_counter();raw,q=self.preprocess(path);prep=(time.perf_counter()-t)*1000
  result=self.infer_quantized(q,capture,check);result.update(raw=raw,preprocess_ms=prep,end_to_end_ms=(time.perf_counter()-t)*1000)
  return result
