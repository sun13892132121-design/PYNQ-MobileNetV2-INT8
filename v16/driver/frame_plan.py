"""Static V16 ABI. Reserve a unique TX region per operation.

All DMA jobs still execute, in order. Only metadata and coefficients are
persistent. Every feature byte is regenerated for the current picture.
"""
import ctypes as ct
import time
from threading import Lock
from functools import partial
import numpy as np
from tiled_graph import packet

# Reserve the complete single-packet capacity. A maximal loopback has
# 32768 payload words plus a 16-word header; legacy Add needs 32796 words.
SCRATCH_WORDS = 65536


def check(ok, msg):
    if not ok:
        raise ValueError(msg)


class FramePlan:
    def __init__(self, dev, lib, sync, bridge=True):
        self.layout_lock = Lock()
        self.dev = dev
        self.ops = dev.engine.plan["ops"]
        self.sync = sync
        self.bridge = bridge
        self.slots = dict(dev.stream_plans)
        self.extra = SCRATCH_WORDS
        P, U = ct.c_void_p, ct.c_uint32
        self.pack = lib.v16_pack_stem
        self.pack.argtypes = [P, U, P, U, U, U]
        self.pack.restype = ct.c_int
        bridge_fn = lib.v16_stem_to_dw
        bridge_fn.argtypes = [P, U, P, U, P, U]
        bridge_fn.restype = ct.c_int
        check([op["id"] for op in self.ops[:2]] == ["op000", "op001"], "Stem ordering")
        stem_out = self.ops[0]["output"]
        check(self.ops[1]["inputs"] == [stem_out] and
              sum(op["inputs"].count(stem_out) for op in self.ops) == 1, "Stem branch")
        for op in self.ops:
            if op["id"] not in self.slots and op["kind"] != "Flatten":
                self._extra_slot(op)
        self.rx = np.asarray(dev.dst_buffer)
        self.sources, self.edges, self.steps = {}, {}, []
        self.stem_views = self.slots["op000"][1]
        stem_table = self.slots["op000"][0]
        dw = self.slots["op001"][1][0][0]
        self.copy_bridge = partial(bridge_fn, stem_table.ctypes.data, len(stem_table),
                                   self.rx.ctypes.data, 524288, dw.ctypes.data-64, 541984)
        # Static, unique per-consumer TX slots have no lifetime overlap.
        # Reserve single contiguous inputs as destinations of their producers.
        targets = {}
        for op in (self.ops[2:] if dev.direct else ()):
            if op["kind"] == "Flatten":
                continue
            key = op["id"]
            views = self.slots[key][1]
            if len(views) != len(op["inputs"]):
                continue
            for name, (v, _, _, _) in zip(op["inputs"], views):
                if v.flags.c_contiguous and list(v.shape) == op["input_shape"]:
                    targets.setdefault(name, (key, v))
        for op in self.ops:
            key, kind, name = op["id"], op["kind"], op["output"]
            if kind == "Flatten":
                self.sources[name] = self.sources[op["inputs"][0]].reshape(-1)
                self.steps.append((op, (), (), None, self.sources[name]))
                continue
            table, views, send, recv = self.slots[key]
            if key in ("op000", "op001"):
                copies = []
            else:
                inputs = [self.sources[i] for i in op["inputs"]]
                copies = []
                for j, (v, lo, hi, width) in enumerate(views):
                    src = inputs[j % len(inputs)]
                    if src is v:
                        continue
                    if kind == "Conv":
                        src = src[:, lo:hi, :width]
                    elif kind == "Add":
                        src = src.reshape(-1)[lo:hi].reshape(v.shape)
                    check(src.shape == v.shape and src.dtype == v.dtype, "layout mismatch " + key)
                    copies.append(partial(np.copyto, v, src))
            if name in targets:
                next_id, out = targets[name]
                self.edges[key] = next_id
            else:
                out = np.empty(op["output_shape"], np.int8 if kind in ("Conv","Add") else "<i4")
            check(out.flags.c_contiguous and out.shape == tuple(op["output_shape"]), "bad output")
            check(out.dtype == (np.int8 if kind in ("Conv","Add") else np.int32), "bad dtype")
            self.sources[name] = out
            n = int(table[:,3].sum())
            check(4*n == out.nbytes + (4 if kind == "Gemm" else 0), "output size")
            if kind == "Conv":
                restore = partial(dev.restore,table.ctypes.data,len(table),self.rx.ctypes.data,out.ctypes.data)
            else:
                raw = self.rx[:out.nbytes // 4].view(out.dtype).reshape(out.shape)
                restore = partial(np.copyto,out,raw)
            dispatch = (send, recv, (*dev.maps, table.ctypes.data, len(table), dev.timeout))
            self.steps.append((op, copies, dispatch, restore, out))
        self.output = self.sources[dev.engine.plan["output"]]
        check(len(self.steps)==49 and sum(len(item[0]) for item in self.slots.values())==387,
              "Unexpected packet count")
        self.results = []
        self.bridge_hits = 0

    def _extra_slot(self, op):
        key,kind = op["id"],op["kind"]
        p = self.dev.params
        parts,table,views = [],[],[]
        rx=0
        start = self.extra
        def append(buf, count, g=1, pixels=0, pitch=0):
            nonlocal rx
            offset = self.extra
            check(0<len(buf)<=65536 and 0<count<=32768, "DMA size")
            table.append([offset,rx,len(buf),count,g,0,pixels,pitch])
            parts.append(buf)
            self.extra += len(buf)
            rx += count
            return offset+16
        if key == "op001":
            check(op["input_shape"] == op["output_shape"] == [32,128,128] and
                  op["pads"]==[1]*4 and op["stride"]==[1,1] and op["groups"]==32
                  and op["weight_shape"]==[32,1,3,3], "op001 shape")
            head = np.array([0x50414331,9,16900,9,1,4,130,130,128,128,3,1,
                            int(op["activation"]=="relu6"),0,0,0],dtype="<u4")
            for c in range(0,32,4):
                w,t = self.dev.engine.fixed[key,c]
                buf = np.concatenate([head,np.zeros(16900,dtype="<u4"),w,t])
                check(len(buf)==16937, "bad DW packet")
                append(buf,16384,1,16384,16384)
                table[-1][5]=c*16384
            views.append((start+16,16900,(130,130,4),0,130,130,"i1"))
        elif kind == "Add":
            length = int(np.prod(op["input_shape"]))
            check(length%4==0 and len(op["inputs"])==2, "Add size")
            for lo in range(0,length,65536):
                n=min(65536,length-lo)
                buf=packet(2,np.zeros(2*n,np.int8),b=[0]*4,
                           m=[int(p[key+"_m0"].item()),int(p[key+"_m1"].item()),1,1],
                           s=[int(p[key+"_s0"].item()),int(p[key+"_s1"].item()),14,1],nvec=n//4)
                pos=append(buf,n//4)
                for branch in (0,1):
                    shape=op["input_shape"] if n==length else (n,)
                    views.append((pos+branch*n//4,n//4,shape,lo,lo+n,0,"i1"))
        elif kind=="GlobalAveragePool":
            c,h,w=op["input_shape"]
            buf=packet(4,np.zeros((c,h,w),np.int8),cin=c,ih=h,iw=w)
            views.append((append(buf,c),c*h*w//4,(c,h,w),0,h,w,"i1"))
        elif kind=="Gemm":
            ci=op["input_shape"][0]
            weights,tail=self.dev.engine.fixed[key,0]
            head=np.array([0x50414331,5,ci,len(weights),ci,20,1,1,1,1,1,1,0,0,0,0],dtype="<u4")
            buf=np.concatenate((head,np.zeros(ci,"<u4"),weights,tail))
            views.append((append(buf,20),ci,(ci,),0,ci,0,"<i4"))
        else:
            raise ValueError("Missing template " + key)
        stop=self.extra
        self.extra=(stop+15)&~15
        check(self.extra<=524288 and rx<=524288, "scratch collision")
        src=np.asarray(self.dev.src_buffer)
        src[start:stop]=np.concatenate(parts)
        self.sync(self.dev.src_buffer[start:stop])()
        vv=[(src[pos:pos+n].view(dtype).reshape(shape),lo,hi,w) for pos,n,shape,lo,hi,w,dtype in views]
        lo,hi=(start,stop) if key=="op001" else (views[0][0],views[-1][0]+views[-1][1])
        self.slots[key]=(np.array(table,dtype="<u4"), vv,
                         self.sync(self.dev.src_buffer[lo:hi]), self.sync(self.dev.dst_buffer[:rx],True))

    def node(self, step, observe):
        op,copies,dispatch,restore,out=step
        if not dispatch:
            return
        key=op["id"]
        dev=self.dev
        for copy in copies:
            copy()
        send,receive,args=dispatch
        send()
        status=dev.layer(*args)
        if status:
            raise RuntimeError(f"{key} DMA/PL failure {status}")
        receive()
        dev.transaction_count+=args[-2]
        if key=="op000":
            if self.bridge:
                if self.copy_bridge():
                    raise ValueError("Stem bridge layout")
                self.bridge_hits+=1
                if not observe:
                    return
            else:
                restore()
                dev.engine.weave(out.ctypes.data,self.slots["op001"][1][0][0].ctypes.data,
                                 8,128,128,130,130,1,1,16937*4)
                return
        restore()
        if key=="op064" and int(self.rx[19]) != int(out.argmax()):
            raise RuntimeError("Hardware argmax mismatch")

    def run(self, q, capture=False, check=None):
        if not self.layout_lock.acquire(False):
            raise RuntimeError("Frame or layout operation in progress")
        try:
            return self._run(q, capture, check)
        finally:
            self.layout_lock.release()

    def _run(self, q, capture, check):
        dev=self.dev
        if dev.active or dev.closed or dev.poisoned or dev.engine.running:
            raise RuntimeError("DMA not available")
        if q.shape!=(3,256,256) or q.dtype!=np.int8:
            raise ValueError("Expected a 3x256x256 signed integer image")
        start=time.perf_counter()
        dev.active=dev.engine.running=True
        trace={}
        try:
            q=np.ascontiguousarray(q)
            for view,lo,hi,_ in self.stem_views:
                if self.pack(q.ctypes.data,q.nbytes,view.ctypes.data,view.nbytes,lo,hi):
                    raise ValueError("Stem input dimensions")
            observe=capture or check is not None
            before=dev.transaction_count
            jobs=0
            for step in self.steps:
                self.node(step,observe)
                if step[2]:
                    jobs+=1
                if observe:
                    snap=step[-1].copy()
                    if capture:
                        trace[step[0]["id"]+"_output"]=snap if check is None else snap.copy()
                    if check is not None:
                        check(step[0],snap,jobs)
            logits=self.output.copy()
            return dict(prediction=int(logits.argmax()), logits=logits, stages=trace, jobs=jobs,
                        graph_ms=(time.perf_counter()-start)*1000,
                        transactions=dev.transaction_count-before)
        except BaseException:
            dev._recover()
            raise
        finally:
            dev.active=dev.engine.running=False
