"""19类MobileNetV2软件优化：复用CMA缓冲区；CNN算术仍全部在PL。

模型、RTL、寄存器协议和DMA长度均不改变。每次只同步有效的发送区域，
接收区只由DMA写入、CPU读取，因此初始化清理一次后无需逐任务清零。
出错时先确认DMA复位，复位失败则隔离缓冲区，禁止释放或继续使用。
"""
from pathlib import Path
import sys,time
import numpy as np
ROOT=Path(__file__).resolve().parent
sys.path.insert(0,str(ROOT))
from precision_driver import PrecisionDriver
from pynq import allocate
from optimized_graph import OptimizedGraph

class OptimizedDriver(PrecisionDriver):
 def __init__(self,root=ROOT,timeout=15,diagnostics=False):
  self.src_buffer=self.dst_buffer=None
  self.active=False;self.poisoned=False;self.closed=False
  self.diagnostics=diagnostics;self.allocation_count=0;self.transaction_count=0
  self.tx_capacity=65536;self.rx_capacity=32768
  start=time.perf_counter();super().__init__(root,timeout)
  try:
   self.src_buffer=allocate(shape=(2359296,),dtype=np.uint32);self.allocation_count+=1
   self.dst_buffer=allocate(shape=(524288,),dtype=np.uint32);self.allocation_count+=1
   for buf in (self.src_buffer,self.dst_buffer):
    if buf.physical_address+buf.nbytes>2**32:raise RuntimeError('DMA地址超过32位')
    buf.flush()
   self.engine=OptimizedGraph(self.plan,self.params,self.transact)
  except Exception:
   self.close();raise
  self.initialization_ms=(time.perf_counter()-start)*1000

 def transact(self,tx,nout):
  if self.closed or self.poisoned:raise RuntimeError('驱动已关闭或DMA状态不安全')
  if self.active:raise RuntimeError('同一驱动不允许并行DMA事务')
  if not (0<len(tx)<=self.tx_capacity and 0<nout<=self.rx_capacity):raise ValueError('DMA长度超出固定缓冲区容量')
  safe=False;self.active=True
  try:
   src=self.src_buffer[:len(tx)];dst=self.dst_buffer[:nout]
   src[:]=tx;src.flush()
   # 接收区初始化时已flush，之后CPU不写入它；DMA完成后只invalidate。
   self.ctrl.write(0,1);self.ctrl.write(0,2)
   for base in (0,0x30):self.dma.write(base+4,0x7000)
   self.dma.write(0x48,dst.physical_address);self.dma.write(0x4c,0)
   self.dma.write(0x58,nout*4)
   self.dma.write(0x18,src.physical_address);self.dma.write(0x1c,0)
   self.dma.write(0x28,len(tx)*4)
   end=time.monotonic()+self.timeout;mm=ss=False
   while not mm or not ss:
    a=self.dma.read(4);b=self.dma.read(0x34)
    if (a|b)&0x70:raise RuntimeError('DMA错误 %08x %08x'%(a,b))
    mm=mm or bool(a&0x1000);ss=ss or bool(b&0x1000)
    if time.monotonic()>end:raise TimeoutError('DMA等待超时')
    if not mm or not ss:time.sleep(.0001)
   self.poll(lambda:bool(self.ctrl.read(4)&0x200),'CNN未完成',1)
   if self.ctrl.read(4)&0x400:raise RuntimeError('硬件错误标志')
   if not ((self.dma.read(4)&2) and (self.dma.read(0x34)&2)):raise RuntimeError('DMA完成后未空闲')
   safe=True;dst.invalidate();result=np.array(dst,dtype='<u4',copy=True)
   info={}
   if self.diagnostics:
    c=self.counters()
    if c['error_code'] or c['rx_words']!=len(tx) or c['tx_words']!=nout:raise RuntimeError('计数不匹配')
    info=dict(counters=c,core_ms=c['core_cycles']/(self.clock_mhz*1000))
   self.transaction_count+=1
   return result,info
  finally:
   if not safe:
    try:self.reset_dma();safe=True
    except Exception:
     self.poisoned=True
     self.quarantine.extend(b for b in (self.src_buffer,self.dst_buffer) if b is not None)
     self.src_buffer=self.dst_buffer=None
   self.active=False

 def close(self):
  if self.active:raise RuntimeError('DMA活动时禁止释放缓冲区')
  for name in ('src_buffer','dst_buffer'):
   b=getattr(self,name,None)
   if b is not None:b.freebuffer();setattr(self,name,None)
  self.closed=True
 def __enter__(self):return self
 def __exit__(self,*args):self.close()
