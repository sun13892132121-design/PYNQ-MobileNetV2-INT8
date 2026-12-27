"""Optional board-local NMS acceleration. Source build only, never installed into the OS."""
from pathlib import Path
import ctypes as C
import hashlib, json, os, platform, shutil, subprocess, sys
import numpy as np

HERE=Path(__file__).resolve().parent
# 〔原第 8 行〕编译产物写入脚本旁的 _local_nms，原始 C 文件按 SHA256 固定。
# 仅编译已审核的本机源码，不下载或使用来源不明的共享库。
FOLDER=HERE/'_local_nms'
SOURCE=HERE/'cpu_nms.c'
SOURCE_SHA='a71d48951fec71c083a56d776806c66babf9ae962ad6461d64a873461a3efa20'
LIB=None


def sha(p):
    return hashlib.sha256(p.read_bytes()).hexdigest()


# 〔原第 18 行〕--build 才允许执行编译。Linux 选择板载 GCC，Windows 测试可用 gcc.exe。
# 编译器缺失时可去掉 KVI_C_NMS，回到可移植的 NumPy 基线。
def compile_nms():
    if sha(SOURCE)!=SOURCE_SHA:raise RuntimeError('unexpected NMS source')
    if os.name=='nt':
        gcc=shutil.which('gcc.exe')
        ext='.dll'
    elif sys.platform=='linux':
        gcc='/usr/bin/gcc'
        ext='.so'
    else:raise ValueError('unexpected toolchain')
    if not gcc or not Path(gcc).is_file():raise RuntimeError('GCC unavailable, use the original NumPy path')
    FOLDER.mkdir(exist_ok=True)
    # 〔原第 29 行〕使用 C11、O3，禁止 fast-math 和浮点融合，控制 CPU 端边界舍入。库文件随机命名，
    # 避免覆盖仍被当前进程打开的库。
    cmd=[gcc,'-std=c11','-O3','-fno-fast-math','-ffp-contract=off','-Wall','-Wextra','-Werror','-shared']
    if os.name!='nt':
        cmd.extend(['-fPIC','-fstack-protector-strong','-fvisibility=hidden','-Wl,-z,relro,-z,now,-z,noexecstack'])
    f=FOLDER/('nms_'+os.urandom(6).hex()+ext)
    cmd.extend([str(SOURCE),'-o',str(f)])
    subprocess.run(cmd,cwd=str(FOLDER),check=True,timeout=90)
    # 〔原第 35 行〕记录编译器版本、机器架构、源文件和编译产物摘要。x86_64 上的 DLL 不能直接复制为
    # ARM64 共享库。
    info={'compiler':subprocess.check_output([gcc,'--version'],text=True).splitlines()[0],
          'machine':platform.machine(),'file':f.name,'sha256':sha(f),'source_sha256':SOURCE_SHA,
          'flags':cmd[1:-3]}
    (FOLDER/'build.json').write_text(json.dumps(info,indent=2),encoding='utf-8')
    return info


# 〔原第 42 行〕只复用本进程已校验的函数指针。首次加载检查路径所在目录、架构和摘要，
# 失败时报告错误。
def load():
    global LIB
    if LIB is not None:return LIB
    cfg=json.loads((FOLDER/'build.json').read_text(encoding='utf-8'))
    p=(FOLDER/cfg['file']).resolve()
    if p.parent!=FOLDER or cfg['machine']!=platform.machine() or cfg['source_sha256']!=SOURCE_SHA:
        raise RuntimeError('build metadata mismatch')
    if sha(p)!=cfg['sha256'] or sha(SOURCE)!=SOURCE_SHA:raise RuntimeError('changed NMS library')
    dll=C.CDLL(str(p))
    fn=dll.kvi_nms_f32
    # 〔原第 52 行〕ctypes 明确声明连续 float32 输入指针、int32 长度、float 阈值、int32
    # 最大个数和索引缓冲区指针。ABI 与 C 原型必须一致。
    fn.argtypes=[C.POINTER(C.c_float),C.c_int32,C.c_float,C.c_int32,C.POINTER(C.c_int32)]
    fn.restype=C.c_int32
    LIB=fn
    return LIB


# 〔原第 58 行〕严格要求 N×6 的 float32 输入，先稳定排序再截取候选。C 代码只负责抑制，
# 不改变排序规则。
def suppress(pred,iou=.45,limit=300):
    if pred.ndim!=2 or pred.shape[1]!=6 or pred.dtype!=np.float32 or not 0<iou<1 or not 1<=limit<=300:
        raise ValueError('invalid NMS input')
    if not len(pred):return pred.copy()
    ids=np.argsort(-pred[:,4],kind='stable')[:30000]
    # 〔原第 63 行〕保证最后一维连续后再交给 C，保留数组对象的 Python 引用直到函数返回。C
    # 返回的是有序数组的索引，不能误用于排序前的 pred。
    ordered=np.ascontiguousarray(pred[ids])
    keep=np.empty(limit,np.int32)
    count=load()(ordered.ctypes.data_as(C.POINTER(C.c_float)),len(ordered),float(iou),limit,
                 keep.ctypes.data_as(C.POINTER(C.c_int32)))
    # 〔原第 67 行〕拒绝错误返回码和超出容量的结果，只读取 keep 已写入的前 count 项，
    # 避免使用未初始化数据。
    if not 0<=count<=limit:raise RuntimeError('NMS rejected proposals')
    return ordered[keep[:count]]


if __name__=='__main__':
    if sys.argv[1:]!=['--build']:raise SystemExit('use --build to compile the local helper')
    print(compile_nms())
    # 〔原第 74 行〕两个相同坐标、不同类别的框都保留。第三个与第一项同类且低分，应被抑制。
    # 编译后的简单检查不代替全帧回归。
    example=np.array([[1,2,5,6,.88,4],[1,2,5,6,.88,7],[1,2,5,6,.66,4]],np.float32)
    if not np.array_equal(suppress(example),example[:2]):raise ArithmeticError('NMS smoke check')
    print('NMS_BUILD_OK')
