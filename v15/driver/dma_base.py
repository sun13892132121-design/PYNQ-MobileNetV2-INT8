# -*- coding: utf-8 -*-
"""PYNQ-Z1四路整数CNN驱动。PS仅预处理、编排、DMA、转置及显示。

CNN所有MAC、偏置、重量化、ReLU、Pool、GAP、FC和Argmax均由PL执行。
不调用软件CNN；单独的reference目录仅用于明确标注的ARM基准。
"""
import time,json,os
from pathlib import Path
import numpy as np
from PIL import Image
from pynq import Overlay,allocate,MMIO,Clocks
REGS={'control':0,'status':4,'core_cycles':8,'run_cycles':12,'load_cycles':16,'tx_cycles':20,'stall_cycles':24,'rx_words':28,'tx_words':32,'argmax':36,'error_code':40,'job_count':44,'version':48}

class DMABase:
    def progress(self,step):
        # 用于定位Overlay/寄存器/DMA阶段；落盘后再进入可能出错的硬件访问。
        path=self.root/'results/driver_progress.json'
        with path.open('w',encoding='utf-8') as f:
            json.dump({'step':step,'time':time.strftime('%Y-%m-%d %H:%M:%S')},f);f.flush();os.fsync(f.fileno())
        print('HARDWARE_STEP',step,flush=True)

    def __init__(self,root=None,timeout=15):
        self.root=Path(root or Path(__file__).resolve().parent)
        self.timeout=timeout;self.quarantine=[]
        # HWH参数先行检查，拒绝已知会把AXI永久置于复位的旧发布包。
        import xml.etree.ElementTree as ET
        hwh=ET.parse(self.root/'bitstream/roll_surface_cnn.hwh')
        aux=hwh.find(".//MODULE[@MODTYPE='proc_sys_reset']/PARAMETERS/PARAMETER[@NAME='C_AUX_RESET_HIGH']")
        if aux is None or aux.get('VALUE')!='1':raise RuntimeError('辅助复位配置不匹配，拒绝加载旧Overlay')
        self.progress('before_overlay_download')
        self.overlay=Overlay(str(self.root/'bitstream/roll_surface_cnn.bit'),download=True)
        self.progress('after_overlay_download')
        self.ip_dict=self.overlay.ip_dict
        def find(fragment):
            names=[n for n in self.ip_dict if fragment in n]
            if len(names)!=1:raise RuntimeError(f'IP数量异常: {fragment}: {names}')
            i=self.ip_dict[names[0]];return MMIO(i['phys_addr'],i['addr_range'])
        self.ctrl=find('cnn_top_0');self.dma=find('axi_dma_0')
        self.clock_mhz=float(Clocks.fclk0_mhz)
        self.progress('before_cnn_version_read')
        if self.ctrl.read(48)!=0xf0013:raise RuntimeError('CNN版本不匹配，V15 驱动需要支持 PW→DW 的 V15 硬件')
        self.progress('after_cnn_version_read')
        expected=66.66667
        if abs(self.clock_mhz-expected)>0.1:raise RuntimeError('硬件时钟与构建配置不一致')
        self.reset_dma()
        self.progress('after_initial_dma_reset')

    def poll(self,condition,message,timeout=None):
        limit=time.monotonic()+(self.timeout if timeout is None else timeout)
        while not condition():
            if time.monotonic()>limit:raise TimeoutError(message)
            time.sleep(.0001)

    def reset_dma(self):
        """DMA全局复位有上限；失败时保留缓冲区，禁止释放仍被DMA访问的内存。"""
        self.dma.write(0,4)
        self.poll(lambda: not(self.dma.read(0)&4),'DMA复位超时',2)
        self.ctrl.write(0,1)
        for offset in (0,0x30):
            self.dma.write(offset+4,0x7000)
            self.dma.write(offset,1)
        self.poll(lambda: not((self.dma.read(4)|self.dma.read(0x34))&1),'DMA启动超时',2)

    def counters(self):return {k:int(self.ctrl.read(v)) for k,v in REGS.items() if k!='control'}

    def transact(self,tx,nout):
        """先启动S2MM，再启动MM2S。IOC轮询有超时且检查DMA错误0x70。

        MM2S/S2MM完成墙钟时间含计算/反压重叠，不能相加充当纯传输耗时。
        load_cycles与tx_cycles为PL观测值；独立回环另测DMA路径开销。
        """
        t0=time.perf_counter();src=dst=None;safe=False
        try:
            src=allocate(shape=(len(tx),),dtype=np.uint32)
            dst=allocate(shape=(nout,),dtype=np.uint32)
            src[:]=tx;dst[:]=0;src.flush();dst.flush()
            if max(src.physical_address,dst.physical_address)>=2**32:raise RuntimeError('Zynq地址超过32位')
            self.ctrl.write(0,1);self.ctrl.write(0,2)
            for base in (0,0x30):self.dma.write(base+4,0x7000)
            self.dma.write(0x48,dst.physical_address);self.dma.write(0x4c,0)
            tstart=time.perf_counter();self.dma.write(0x58,nout*4)
            self.dma.write(0x18,src.physical_address);self.dma.write(0x1c,0);self.dma.write(0x28,len(tx)*4)
            end=tstart+self.timeout;mm=None;ss=None
            while mm is None or ss is None:
                now=time.perf_counter();a=self.dma.read(4);b=self.dma.read(0x34)
                if (a|b)&0x70:raise RuntimeError(f'DMA错误: MM2S={a:08x}, S2MM={b:08x}, CNN={self.counters()}')
                if mm is None and a&0x1000:mm=now
                if ss is None and b&0x1000:ss=now
                if now>end:raise TimeoutError(f'DMA超时 MM2S={a:08x},S2MM={b:08x},CNN={self.counters()}')
                if mm is None or ss is None:time.sleep(.0001)
            self.poll(lambda: bool(self.ctrl.read(4)&0x200),'CNN未完成',1)
            safe=bool((self.dma.read(4)&2) and (self.dma.read(0x34)&2))
            if not safe:raise RuntimeError('IOC完成后DMA仍未空闲')
            dst.invalidate();result=np.array(dst,dtype='<u4',copy=True);counts=self.counters()
            if counts['error_code'] or counts['rx_words']!=len(tx) or counts['tx_words']!=nout:
                raise RuntimeError(f'计数或状态异常: {counts}')
            elapsed=time.perf_counter()-t0
            return result,dict(counters=counts,core_ms=counts['core_cycles']/(self.clock_mhz*1000),
                compute_window_ms=counts['run_cycles']/(self.clock_mhz*1000),
                load_window_ms=counts['load_cycles']/(self.clock_mhz*1000),
                output_valid_ms=counts['tx_cycles']/(self.clock_mhz*1000),
                mm2s_completion_wall_ms=(mm-tstart)*1000,s2mm_completion_wall_ms=(ss-tstart)*1000,
                transaction_ms=elapsed*1000,tx_bytes=len(tx)*4,rx_bytes=nout*4)
        finally:
            if not safe:
                try:self.reset_dma();safe=True
                except Exception:self.quarantine.extend([b for b in (src,dst) if b is not None])
            if safe:
                for b in (src,dst):
                    if b is not None:b.freebuffer()

