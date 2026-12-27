"""独立 C11 筛选实验。仅接收有符号 INT8、320×320 的两个公开模型，默认关闭。"""
from sparse_int8 import SparseDecoder
from pathlib import Path
import ctypes as C
import hashlib, json, os, platform, shutil, subprocess, sys
import numpy as np

HERE=Path(__file__).resolve().parent
FOLDER=HERE/'_candidate_lib'
SOURCE=HERE/'candidates.c'
SOURCE_SHA='26c9d714e506538977d54ab97e59304bc4b9f0076d6ecc8246e2ab313f552b5d'
LIB=None


def sha(p):
    return hashlib.sha256(p.read_bytes()).hexdigest()


# 〔原第 19 行〕只在当前包内编译临时动态库，固定 C11、编译参数和源代码摘要。
# 不给操作系统安装全局库。
def compile_candidates():
    if sha(SOURCE)!=SOURCE_SHA:raise RuntimeError('unexpected candidate source')
    if os.name=='nt':
        gcc=shutil.which('gcc.exe')
        ext='.dll'
    elif sys.platform=='linux':
        gcc='/usr/bin/gcc'
        ext='.so'
    else:raise ValueError('unexpected toolchain')
    if not gcc or not Path(gcc).is_file():raise RuntimeError('GCC unavailable, use the original NumPy path')
    FOLDER.mkdir(exist_ok=True)
    if FOLDER.resolve()!=FOLDER or FOLDER.is_symlink():raise ValueError('unexpected build folder')
    cmd=[gcc,'-std=c11','-O3','-fno-fast-math','-ffp-contract=off','-Wall','-Wextra','-Werror','-shared']
    if os.name!='nt':
        cmd.extend(['-fPIC','-fstack-protector-strong','-fvisibility=hidden','-Wl,-z,relro,-z,now,-z,noexecstack'])
    f=FOLDER/('proposal_'+os.urandom(6).hex()+ext)
    cmd.extend([str(SOURCE),'-o',str(f)])
    subprocess.run(cmd,cwd=str(FOLDER),check=True,timeout=90)
    info={'compiler':subprocess.check_output([gcc,'--version'],text=True).splitlines()[0],
          'machine':platform.machine(),'file':f.name,'sha256':sha(f),'source_sha256':SOURCE_SHA,
          'flags':cmd[1:-3]}
    (FOLDER/'build.json').write_text(json.dumps(info,indent=2),encoding='utf-8')
    return info


# 〔原第 44 行〕运行前检查主机架构、源码摘要和已编译库摘要。板上库与 Windows
# 测试库必须分开构建。
def load():
    global LIB
    if LIB is not None:return LIB
    cfg=json.loads((FOLDER/'build.json').read_text(encoding='utf-8'))
    p=(FOLDER/cfg['file']).resolve()
    if p.parent!=FOLDER or cfg['machine']!=platform.machine() or cfg['source_sha256']!=SOURCE_SHA:
        raise RuntimeError('build metadata mismatch')
    if sha(p)!=cfg['sha256'] or sha(SOURCE)!=SOURCE_SHA:raise RuntimeError('changed candidate library')
    dll=C.CDLL(str(p))
    fn=dll.kvi_proposals
    # 〔原第 54 行〕ctypes 参数必须和 C 接口的位宽、符号、顺序严格一致，避免传错地址或指针截断。
    fn.argtypes=[C.c_int32,C.c_int32,I8,I8,F32,F32,C.c_float,F32,C.c_int32,C.c_int32]
    fn.restype=C.c_int32
    LIB=fn
    return fn


I8=C.POINTER(C.c_int8)
F32=C.POINTER(C.c_float)


# 〔原第 64 行〕继承既有的置信度边界检查、NMS、缩放回原图流程，实验只替换候选解码。
class CandidateDecoder(SparseDecoder):
    """复用原稀疏路径的量化参数、映射回原图及 NMS，仅替换 raw_boxes。"""
    def __init__(self,meta,heads):
        super().__init__(meta,heads)
        self.fn=load()
        self.program=[]
        # 〔原第 70 行〕v5 最多 6300 个候选，v8 最多 2100 个。每个实例独立持有临时输出矩阵，
        # 禁止线程共享。
        self.scratch=np.empty((6300 if self.family=='v5s' else 2100,6),dtype=np.float32)
        self.address=self.scratch.ctypes.data_as(F32)
        self.geometry=[]
        for stride in (8,16,32):
            n=320//stride
            c=255 if self.family=='v5s' else 80
            logits=self.heads[stride,c]
            lut=self.logistic[stride,c]
            # 反转补码后的表按 -128,...,0,...,127 排序，要保证概率单调。
            if (lut.shape!=(256,) or lut.dtype!=np.float32 or not lut.flags.c_contiguous or
                    not np.isfinite(lut).all() or not np.all(np.diff(np.roll(lut,128))>=0)):
                raise ValueError('nonmonotonic probability table')
            if c==255:
                # 〔原第 83 行〕v5 读取三组横纵锚框宽高。错误维度、非有限或非法尺寸都会提前终止。
                geom=np.ascontiguousarray(self.anchors[stride],dtype=np.float32)
                if geom.shape!=(3,2) or not np.isfinite(geom).all() or geom.min()<=0:
                    raise ValueError('invalid pixel anchors')
                reg=I8()
            else:
                reg=self.heads[stride,64].ctypes.data_as(I8)
                # 量化值之差为整数。先求 256 个可能的指数，再按每个候选的差值取表。
                # 〔原第 90 行〕v8 表下标为有符号峰值与各分量的非负整数差，范围 0 到 255。
                # 提前计算避免逐候选调用指数。
                geom=np.exp(-np.arange(256,dtype=np.float32)*self.scales[stride,64])
                if geom.dtype!=np.float32 or geom.shape!=(256,) or geom[0]!=1:
                    raise ValueError('invalid softmax lookup')
            # 〔原第 93 行〕任何交给 C 的指针都得有活着的 NumPy 数组所有者。实例同时持有几何表、
            # 概率表和头张量。
            self.geometry.append(geom)
            # self.heads、self.logistic、self.geometry 与实例同寿命，C 端只读它们。
            self.program.append((5 if c==255 else 8,n,logits.ctypes.data_as(I8),reg,
                                 lut.ctypes.data_as(F32),geom.ctypes.data_as(F32)))

    # 〔原第 98 行〕三个尺度依次传入写入位置，C 返回更新后的行数。只有合法前缀会复制返回给后续 NMS。
    def raw_boxes(self,confidence):
        # 始终按 stride=8、16、32 追加。原 NMS 的稳定排序依赖相同分数框的初始顺序。
        count=0
        for item in self.program:
            new=self.fn(*item,float(confidence),self.address,count,len(self.scratch))
            if not count<=new<=len(self.scratch):raise ValueError('candidate rejected '+str(new))
            count=new
        return self.scratch[:count].copy()


if __name__=='__main__':
    if sys.argv[1:]!=['--build']:raise SystemExit('use --build')
    print(compile_candidates())
    load()
    print('CANDIDATE_BUILD_OK')
