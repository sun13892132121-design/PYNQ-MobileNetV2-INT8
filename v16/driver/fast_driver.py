"""V16 fused PW/DW and native layer dispatch on V16 RTL for PYNQ."""
from pathlib import Path
from collections import Counter
import ctypes as ct
from frame_plan import FramePlan, SCRATCH_WORDS
import sys,time
import numpy as np

HERE = Path(__file__).resolve().parent
ROOT = HERE
from grouped import GroupedPointwise, tile_shape
from optimized_driver import OptimizedDriver
from optimized_graph import OptimizedGraph
from fused_pw_dw import compile_fused, execution_plan


from depth_batch import DepthBatch
class DirectGraph(DepthBatch, GroupedPointwise, OptimizedGraph):
    def __init__(self, plan, params, transport):
        # Build fixed coefficients from all 65 original nodes first. The new
        # schedule holds one visible DW result for each of 16 fused pairs.
        super().__init__(plan, params, transport)
        self.plan = execution_plan(plan)
        if len(self.plan["ops"]) != 49 or sum("fused_pw" in op for op in self.plan["ops"]) != 16:
            raise ValueError("Unexpected V16 graph")
        self.running = False
        self.direct_targets = {}

    def infer_quantized(self, q, capture=False, check=None):
        if self.running:
            raise RuntimeError("Concurrent execution on one driver is not supported")
        # Only the graph's private environment can refer to a DMA-backed array.
        # Return independent snapshots to callbacks and to a caller keeping traces.
        trace = {}
        def observe(op, y, jobs):
            key = op["id"]
            value = y.copy() if self.direct_targets.get(key) is y else y
            if capture:
                trace[key + "_output"] = value
            if check is not None:
                check(op, value, jobs)

        self.running = True
        try:
            observer = observe if capture or check is not None else None
            result = super().infer_quantized(q, capture=False, check=observer)
            result["stages"] = trace
            return result
        finally:
            self.running = False

    def node(self, op, args):
        if "fused_pw" in op or op["id"] in self.batches or op["id"] == "op000":
            return self.stream(op, args[0])
        return super().node(op, args)

    def pack(self, code, a, fixed, cin=1, cout=4, ih=1, iw=1, oh=1, ow=1,
             k=1, stride=1, relu=False, nvec=0):
        weights, tail = fixed
        count = (a.nbytes + 3) // 4
        key = (code, count, len(weights), cin, cout, ih, iw, oh, ow, k,
               stride, int(relu), nvec)
        if key not in self.headers:
            self.headers[key] = np.array([0x50414331, *key, 0, 0], dtype='<u4')
        end = 16 + count
        stop = end + len(weights)
        length = stop + len(tail)
        if not 0 < count <= 32768 or len(weights) > 8192 or length > len(self.tx):
            raise ValueError('invalid packet size')
        out = self.tx[:length]
        out[:16] = self.headers[key]
        if a.nbytes % 4:
            out[end-1] = 0
        out[16:end].view(a.dtype)[:a.size].reshape(a.shape)[:] = a
        out[end:stop] = weights
        out[stop:] = tail
        return out


from functools import partial
import pyxrt

def sync_range(buf, receive=False):
    # Align cache lines inside the chosen slot. No unrelated BO is addressed.
    direction = pyxrt.xclBOSyncDirection
    mode = direction.XCL_BO_SYNC_BO_FROM_DEVICE if receive else direction.XCL_BO_SYNC_BO_TO_DEVICE
    offset = int(buf.offset)
    lo = offset & ~63
    hi = (offset + int(buf.nbytes) + 63) & ~63
    if not (0 <= lo < hi <= buf.bo.size()):
        raise ValueError("Invalid BO sync range")
    return partial(buf.bo.sync,mode,hi-lo,lo)


class FastDriver(OptimizedDriver):
    def __init__(self, root=ROOT, timeout=15, direct=True, bridge=True, tiled=True):
        init_start = time.perf_counter()
        self.remove_tiles = None
        self.tile_info = None
        self.direct = bool(direct)
        self.direct_edges = {}
        self.direct_hits = self.direct_bytes = 0
        lib = ct.CDLL(str(HERE/"transfer.so"))
        self.apply_lut=lib.apply_lut
        self.apply_lut.argtypes=[ct.c_void_p]*3
        self.apply_lut.restype=None
        self.bind_preprocess(lib)
        self.native = lib.transfer
        self.batch = lib.batch
        self.native.argtypes = [ct.c_void_p, ct.c_void_p] + [ct.c_uint32]*4 + [ct.c_double]
        self.native.restype = ct.c_int
        self.batch.argtypes = self.native.argtypes + [ct.c_uint32]
        self.batch.restype = ct.c_int
        super().__init__(root, timeout)
        try:
            self._compile_graph(lib)
            self.frame=FramePlan(self,lib,sync_range,bridge=bridge)
            if tiled and self.direct:
                from tile_restore import install
                self.remove_tiles,self.tile_info = install(self)
        except BaseException:
            self.close()
            raise
        self.initialization_ms = (time.perf_counter()-init_start)*1000

    def infer_quantized(self, q, capture=False, check=None):
        frame = self.frame
        if frame is None or self.closed or self.poisoned:
            raise RuntimeError("DMA unavailable")
        return frame.run(q, capture, check)
    
    def _compile_graph(self, lib):
        self.maps = (self.ctrl.array.ctypes.data, self.dma.array.ctypes.data,
                     int(self.src_buffer.physical_address), int(self.dst_buffer.physical_address))
        self.views = {}
        self.engine = DirectGraph(self.plan, self.params, self.transact)
        self.engine.weave = lib.weave
        self.engine.unweave = lib.unweave
        for fn, count in [(lib.weave,8),(lib.unweave,3)]:
            fn.argtypes = [ct.c_void_p,ct.c_void_p]+[ct.c_uint]*count
            fn.restype = None
        # Old packet builders write directly into this slice before transact()
        # checks the length, so it must never overlap persistent TX templates.
        self.engine.tx = np.asarray(self.src_buffer)[:SCRATCH_WORDS]
        self.cursor=524288
        self.layer = lib.layer
        self.layer.argtypes = [ct.c_void_p,ct.c_void_p,ct.c_uint32,ct.c_uint32,ct.c_void_p,ct.c_uint,ct.c_double]
        self.layer.restype = ct.c_int
        self.restore = lib.restore_planes
        self.restore.argtypes = [ct.c_void_p,ct.c_uint,ct.c_void_p,ct.c_void_p]
        self.restore.restype = None
        self.engine.stream = self.stream
        self.stream_plans = {}
        self.stream_meta = {}
        for op in self.engine.plan['ops']:
            if "fused_pw" in op or op['id']=='op000' or op['id'] in self.engine.batches:
                self.compile_layer(op)
        if self.direct:
            self._link_streams()

    def _link_streams(self):
        """Restore CHW bytes directly into the next packet's input slot.

        The slots never overlap and the downstream send() is still required.
        A split tile, halo, secondary consumer or graph output blocks linking.
        """
        graph = self.engine.plan
        ops = graph["ops"]
        uses = Counter(name for op in ops for name in op["inputs"])
        uses[graph["output"]] += 1
        for src, dst in zip(ops, ops[1:]):
            a, b = src["id"], dst["id"]
            if a not in self.stream_plans or b not in self.stream_plans:
                continue
            if uses[src["output"]] != 1 or dst["inputs"] != [src["output"]]:
                continue
            views = self.stream_plans[b][1]
            if len(views) != 1 or src["output_shape"] != dst["input_shape"]:
                continue
            view, begin, end, iw = views[0]
            shape = tuple(src["output_shape"])
            if (view.shape != shape or view.dtype != np.int8 or len(shape) != 3
                    or (begin, end, iw) != (0, shape[1], shape[2])
                    or not view.flags.c_contiguous or not view.flags.writeable
                    or view.nbytes != self.stream_meta[a]["rx_bytes"]):
                continue
            self.engine.direct_targets[a] = view
            self.direct_edges[a] = b

    def compile_layer(self, op):
        # Cache descriptors and coefficients. Refresh every activation per frame.
        key = op["id"]
        if "fused_pw" in op:
            table, fixed, tiles = compile_fused(op, self.engine)
            rx_bytes = 4 * int(table[:, 3].sum())
            return self._install_layer(key, table, fixed, tiles, rx_bytes)
        stem = key == "op000"
        co, h, w = op["output_shape"]
        ci, height, width = op["input_shape"]
        if stem:
            if (ci,height,width,co,h,w)!=(3,256,256,32,128,128) or op["pads"] != [1]*4 or op["stride"] != [2,2] or op["weight_shape"] != [32,3,3,3]:
                raise ValueError("Unexpected stem shape")
            batches = [(c,1,self.engine.fixed[key,c]) for c in range(0,co,4)]
        else:
            if (h,w)!=(height,width) or op["weight_shape"][:2]!=[co,ci]:
                raise ValueError("Unexpected PW shape")
            batches = self.engine.batches[key]
        plan = []
        parts = []
        tiles = []
        tx_bytes = rx_bytes = 0
        step = 63 if stem else tile_shape(h,w,ci,max(g for _,g,_ in batches))[0]
        for y in range(0,h,step):
            tag = 1 + (int(key[2:]) << 16) + y
            for first, groups, (weights,tail) in batches:
                reuse = first != 0
                rows = min(step,h-y)
                ih,iw,k,stride = (2*rows+1,2*w+1,3,2) if stem else (rows,w,1,1)
                begin = y*stride
                shape = (ih,iw,4) if stem else (ci,ih,iw)
                code = 11 if stem else 10 if w%4==0 and ci%4==0 else 0
                n = ih*iw if stem else (ci*ih*iw+3)//4
                header = np.array([0x50414331,code,n,len(weights),ci,4*groups,
                                   ih,iw,rows,w,k,stride,int(op.get("activation")=="relu6"),0,int(reuse),tag],dtype="<u4")
                fixed = np.concatenate((weights,tail))
                end = 16 if reuse else 16+n
                size, nout = end+len(fixed), rows*w*groups
                if not (0<n<=32768 and len(weights)<=8192 and size<=self.tx_capacity
                        and 0<nout<=self.rx_capacity and first+4*groups<=co):
                    raise ValueError("Invalid DMA dimensions")
                if code not in (10,11) or tx_bytes+4*size>self.src_buffer.nbytes or rx_bytes+4*nout>self.dst_buffer.nbytes:
                    raise ValueError("Layer exceeds CMA capacity")
                off=(first*h+y)*w
                if off+(4*groups-1)*h*w+rows*w>co*h*w:
                    raise ValueError("Output exceeds layer shape")
                plan.append([tx_bytes//4,rx_bytes//4,size,nout,groups,off,rows*w,h*w])
                parts.append(header)
                if not reuse:
                    parts.append(np.zeros(n,dtype="<u4"))
                    tiles.append((tx_bytes//4+16,n,shape,begin,begin+ih,iw))
                parts.append(fixed)
                tx_bytes+=4*size
                rx_bytes+=4*nout
        table=np.array(plan,dtype='<u4')
        fixed=np.concatenate(parts)
        return self._install_layer(key, table, fixed, tiles, rx_bytes)

    def _install_layer(self, key, table, fixed, tiles, rx_bytes):
        tx_bytes = fixed.nbytes
        if not (0 < len(table) <= 4096 and 0 < rx_bytes <= self.dst_buffer.nbytes
                and table[:, 2].max() <= self.tx_capacity and table[:, 3].max() <= self.rx_capacity):
            raise ValueError("Layer exceeds DMA capacity: " + key)
        start=self.cursor
        stop=start+tx_bytes//4
        if stop>len(self.src_buffer):raise ValueError("Insufficient static DMA space")
        self.cursor=(stop+15)&~15
        table[:,0]+=start
        buf=np.asarray(self.src_buffer)[start:stop]
        buf[:]=fixed
        sync_range(self.src_buffer[start:stop])()
        if buf.size != fixed.size: raise ValueError("Invalid template")
        views=[(buf[i:i+n].view('i1').reshape(sh),begin,end,iw) for i,n,sh,begin,end,iw in tiles]
        # Only input features change between images. All immutable fields
        # live in disjoint 64-byte aligned layer ranges, beyond scratch.
        lo=tiles[0][0]
        hi=tiles[-1][0]+tiles[-1][1]
        entry=(table,views,sync_range(self.src_buffer[start+lo:start+hi]),sync_range(self.dst_buffer[:rx_bytes//4],True))
        self.stream_meta[key]=dict(jobs=1,tx_bytes=tx_bytes,rx_bytes=rx_bytes,flush_bytes=4*(hi-lo))
        self.stream_plans[key]=entry
        return entry

    def stream(self,op,a):
        if self.closed or self.poisoned or self.active: raise RuntimeError('DMA unavailable')
        if a.dtype!=np.int8 or list(a.shape)!=op['input_shape']:raise ValueError("Bad input")
        key=op["id"]
        table,views,send,receive=self.stream_plans[key]
        stem=key=="op000"
        out = self.engine.direct_targets.get(key) if self.direct and self.engine.running else None
        if out is None:
            out = np.empty(op["output_shape"], dtype=np.int8)
        self.active=True
        try:
            for view,begin,end,iw in views:
                if a is view:
                    self.direct_hits += 1
                    self.direct_bytes += view.nbytes
                elif stem:
                    # The zero-filled packet template permanently holds the padding and fourth lane.
                    first = max(begin, 1)
                    view[first-begin:,1:,:3] = a[:,first-1:end-1,:iw-1].transpose(1,2,0)
                else:
                    view[:] = a[:,begin:end,:iw]
            send()
            status=self.layer(*self.maps,table.ctypes.data,len(table),self.timeout)
            if status:raise RuntimeError(f'DMA/PL error {status}')
            receive()
            self.restore(table.ctypes.data,len(table),self.dst_buffer.ctypes.data,out.ctypes.data)
            self.transaction_count+=len(table)
            self.engine.stats.append(dict(packets=len(table)))
            return out
        except BaseException:
            self._recover()
            raise
        finally:
            self.active=False

    def _recover(self):
        try:
            self.reset_dma()
        except BaseException:
            self.poisoned = True
            self.quarantine.extend([self.src_buffer,self.dst_buffer])
            self.src_buffer = self.dst_buffer = None

    def close(self):
        graph = getattr(self, "engine", None)
        if getattr(graph, "running", False):
            raise RuntimeError("Cannot close during graph execution")
        if not self.active:
            if self.remove_tiles is not None:
                self.remove_tiles()
                self.remove_tiles = None
            self.frame = None
            getattr(graph, "direct_targets", {}).clear()
            if hasattr(graph, "tx"):
                graph.tx = None
            getattr(self,"stream_plans",{}).clear()
            getattr(self,"views",{}).clear()
        super().close()

    def transact(self, tx, nout, count=1):
        if self.closed or self.poisoned or self.active:
            raise RuntimeError('DMA unavailable')
        size = len(tx)
        if size>SCRATCH_WORDS:
            raise ValueError("TX collides with static templates")
        if not (0<size<=524288 and 0<nout<=524288 and count>=1 and size<=count*self.tx_capacity and nout<=count*self.rx_capacity):
            raise ValueError('invalid DMA length')
        if count < 1 or size % count or nout % count:
            raise ValueError("invalid batch")
        key = (size, nout)
        if key not in self.views:
            src, dst = self.src_buffer[:size], self.dst_buffer[:nout]
            self.views[key] = src, dst, sync_range(src), sync_range(dst, True)
        src, dst, send_sync, recv_sync = self.views[key]
        self.active = True
        safe = False
        try:
            if tx.base is not self.engine.tx and not np.shares_memory(tx, src):
                src[:] = tx
            send_sync()
            status = self.batch(*self.maps, size//count*4, nout//count*4, self.timeout, count) if count > 1 else self.native(*self.maps, size*4, nout*4, self.timeout)
            if status:
                raise RuntimeError(f'DMA/PL error {status}: {self.dma.read(4):x}, {self.dma.read(52):x}')
            safe = True
            recv_sync()
            self.transaction_count += count
            if count>1: return np.asarray(dst), {}
            return np.array(dst, dtype='<u4', copy=True), {}
        finally:
            if not safe:
                self._recover()
            self.active = False
