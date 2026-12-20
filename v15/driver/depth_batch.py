import numpy as np


class DepthBatch:
    def node(self, op, args):
        if op["kind"] != "Conv" or op["groups"] == 1:
            return super().node(op, args)
        a = args[0]
        c, h, w = op["output_shape"]
        stride = op["stride"][0]
        ih, iw = (h-1)*stride+3, (w-1)*stride+3
        pixels = ih*iw
        if (op["weight_shape"] != [c,1,3,3] or op["stride"] != [stride]*2
                or c % 4 or op["groups"] != c or pixels > 32768 or h*w > 32768):
            return super().node(op, args)
        top,left,bottom,right = op["pads"]
        a = np.ascontiguousarray(a)
        if a.dtype != np.int8 or a.ndim != 3 or a.shape[0]!=c or not 0<=left<iw or not 0<=top<ih:
            raise ValueError('invalid depthwise input')
        _, height, width = a.shape
        key = op["id"]
        if not hasattr(self, "depth_tables"):
            self.depth_tables = {}
        if key not in self.depth_tables:
            header = np.array([0x50414331,9,pixels,9,1,4,ih,iw,h,w,3,stride,
                               int(op.get("activation")=="relu6"),0,0,0], dtype="<u4")
            tails = np.stack([np.concatenate(self.fixed[key,i]) for i in range(0,c,4)])
            self.depth_tables[key] = header, tails
        header, tails = self.depth_tables[key]
        size = 16 + pixels + 21
        step = min(len(self.tx)//size, 524288//(h*w))
        out = np.empty((c//4,4,h,w),np.int8)
        for i in range(0,c//4,step):
            n = min(step,c//4-i)
            tx = self.tx[:n*size]
            packets = tx.reshape(n,size)
            packets[:,:16] = header
            self.weave(a.ctypes.data+4*i*height*width,tx.ctypes.data+64,
                       n,height,width,ih,iw,top,left,size*4)
            packets[:,16+pixels:] = tails[i:i+n]
            y, info = self.transport(tx,n*h*w,n)
            self.stats.append(dict(info, packets=n))
            self.unweave(y.ctypes.data,out.ctypes.data+4*i*h*w,n,h*w,h*w)
        return out.reshape(c,h,w)

