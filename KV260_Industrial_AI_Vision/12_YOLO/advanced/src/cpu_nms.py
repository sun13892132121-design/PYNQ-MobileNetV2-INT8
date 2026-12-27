"""Optional board-local NMS acceleration. Source build only, never installed into the OS."""
from pathlib import Path
import ctypes as C
import hashlib, json, os, platform, shutil, subprocess, sys
import numpy as np

HERE=Path(__file__).resolve().parent
FOLDER=HERE/'_local_nms'
SOURCE=HERE/'cpu_nms.c'
SOURCE_SHA='a71d48951fec71c083a56d776806c66babf9ae962ad6461d64a873461a3efa20'
LIB=None


def sha(p):
    return hashlib.sha256(p.read_bytes()).hexdigest()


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
    cmd=[gcc,'-std=c11','-O3','-fno-fast-math','-ffp-contract=off','-Wall','-Wextra','-Werror','-shared']
    if os.name!='nt':
        cmd.extend(['-fPIC','-fstack-protector-strong','-fvisibility=hidden','-Wl,-z,relro,-z,now,-z,noexecstack'])
    f=FOLDER/('nms_'+os.urandom(6).hex()+ext)
    cmd.extend([str(SOURCE),'-o',str(f)])
    subprocess.run(cmd,cwd=str(FOLDER),check=True,timeout=90)
    info={'compiler':subprocess.check_output([gcc,'--version'],text=True).splitlines()[0],
          'machine':platform.machine(),'file':f.name,'sha256':sha(f),'source_sha256':SOURCE_SHA,
          'flags':cmd[1:-3]}
    (FOLDER/'build.json').write_text(json.dumps(info,indent=2),encoding='utf-8')
    return info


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
    fn.argtypes=[C.POINTER(C.c_float),C.c_int32,C.c_float,C.c_int32,C.POINTER(C.c_int32)]
    fn.restype=C.c_int32
    LIB=fn
    return LIB


def suppress(pred,iou=.45,limit=300):
    if pred.ndim!=2 or pred.shape[1]!=6 or pred.dtype!=np.float32 or not 0<iou<1 or not 1<=limit<=300:
        raise ValueError('invalid NMS input')
    if not len(pred):return pred.copy()
    ids=np.argsort(-pred[:,4],kind='stable')[:30000]
    ordered=np.ascontiguousarray(pred[ids])
    keep=np.empty(limit,np.int32)
    count=load()(ordered.ctypes.data_as(C.POINTER(C.c_float)),len(ordered),float(iou),limit,
                 keep.ctypes.data_as(C.POINTER(C.c_int32)))
    if not 0<=count<=limit:raise RuntimeError('NMS rejected proposals')
    return ordered[keep[:count]]


if __name__=='__main__':
    if sys.argv[1:]!=['--build']:raise SystemExit('use --build to compile the local helper')
    print(compile_nms())
    example=np.array([[1,2,5,6,.88,4],[1,2,5,6,.88,7],[1,2,5,6,.66,4]],np.float32)
    if not np.array_equal(suppress(example),example[:2]):raise ArithmeticError('NMS smoke check')
    print('NMS_BUILD_OK')
