"""V16 experimental scatter to tiled consumers, using the verified native restore ABI."""
from collections import Counter
from functools import partial
import numpy as np

def need(value,issue):
    if not value:raise ValueError('tiled layout: '+str(issue))

def descriptor_table(dev,source,consumer):
    frame=dev.frame
    c,h,w=source['output_shape']
    need(consumer['input_shape']==[c,h,w] and c%4==0,'shape')
    packets=frame.slots[source['id']][0]
    views=frame.slots[consumer['id']][1]
    tx_base=dev.src_buffer.ctypes.data
    rx_count=dev.dst_buffer.nbytes//4
    ranges=[]
    descriptors=[]
    for view,y0,y1,width in views:
        pitch=(y1-y0)*w
        need(width==w and 0<=y0<y1<=h and view.shape==(c,y1-y0,w) and
             view.flags.c_contiguous and view.dtype==np.int8,'non-CHW input')
        base=view.ctypes.data-tx_base
        need(0<=base and base+view.nbytes<=dev.src_buffer.nbytes,'TX outside memory')
        need(all(base>=b or base+view.nbytes<=a for a,b in ranges),'overlapping TX slots')
        ranges.append((base,base+view.nbytes))
        painted=np.zeros((c//4,pitch),dtype=bool)
        for desc in packets:
            _,rx,_,words,groups,offset,pixels,full=map(int,desc)
            ch,pix=divmod(offset,h*w)
            need(ch%4==0 and ch+4*groups<=c and full==h*w and pix+pixels<=full,'origin')
            need(groups*pixels==words and 0<=rx and rx+words<=rx_count,'RX outside memory')
            lo,hi=max(pix,y0*w),min(pix+pixels,y1*w)
            if lo>=hi:continue
            k=lo-y0*w
            patch=painted[ch//4:ch//4+groups,k:k+hi-lo]
            need(not patch.any(),'two writers')
            patch[:]=True
            # RX description is in 32-bit words, target offset is in bytes.
            # A row split through a packet needs a separate stride for each group.
            span=hi-lo
            run=groups if span==pixels else 1
            for g in range(0,groups,run):
                dst=base+(ch+4*g)*pitch+k
                src=rx+g*pixels+lo-pix
                need(base<=dst and dst+(4*run-1)*pitch+span<=base+view.nbytes,'TX bounds')
                need(rx<=src and src+run*span<=rx+words,'RX bounds')
                descriptors.append([0,src,0,0,run,dst,span,pitch])
        need(painted.all(),'unwritten TX region')
    data=np.ascontiguousarray(descriptors,dtype='<u4')
    need(data.ndim==2 and data.shape[1]==8 and len(data)>0,'table')
    return data,sum(stop-start for start,stop in ranges)

def install(dev):
    f=dev.frame
    need(f is not None and f.layout_lock.acquire(False),'busy or closed')
    try:
        need(not dev.active and not dev.engine.running and not dev.closed and dev.frame is f,'busy or closed')
        return _install(dev,f)
    finally:
        f.layout_lock.release()

def _install(dev,f):
    need(not getattr(f,'tiled_tables',None) and dev.direct,'requires the stock direct path')
    uses=Counter(x for op in f.ops for x in op['inputs'])
    tables={}
    restore={}
    no_copy=set()
    total=0
    for i,(op,copies,_,_,_) in enumerate(f.steps):
        if not i or op['kind']!='Conv' or not copies:continue
        prev=f.steps[i-1][0]
        if prev['kind']!='Conv' or op['inputs']!=[prev['output']] or uses[prev['output']]!=1:continue
        a,b=prev['id'],op['id']
        need(a not in f.edges and a!='op000' and b!='op001','other layout already active')
        need(len(copies)==len(f.slots[b][1]),'view count')
        t,count=descriptor_table(dev,prev,op)
        tables[a]=t
        restore[a]=partial(dev.restore,t.ctypes.data,len(t),f.rx.ctypes.data,dev.src_buffer.ctypes.data)
        no_copy.add(b)
        total+=count
    need(len(tables)==9 and len(no_copy)==9,'unexpected graph')
    original=f.node
    def route(step,observe):
        # Capture mode also generates all TX tiles, plus the full output for debugging.
        op,copies,dispatch,put,out=step
        key=op['id']
        if key in no_copy:copies=()
        if key in restore:
            if observe:
                def both():
                    step[3]()
                    restore[key]()
                put=both
            else:put=restore[key]
        return original((op,copies,dispatch,put,out),observe)
    f.tiled_restore=restore
    f.tiled_tables=tables
    f.node=route
    def revert():
        need(f.layout_lock.acquire(False),'busy frame')
        try:
            need(not dev.active and not dev.engine.running,'busy frame')
            if getattr(f,'tiled_tables',None) is tables:
                f.__dict__.pop('node',None)
                f.tiled_tables={}
                f.tiled_restore={}
        finally:
            f.layout_lock.release()
    return revert,dict(edges=sorted(tables),bytes=total,descriptors=sum(map(len,tables.values())))
