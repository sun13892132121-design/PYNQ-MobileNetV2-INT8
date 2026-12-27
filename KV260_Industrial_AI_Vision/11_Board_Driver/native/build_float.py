"""在板端本地构建非特权预处理库，无须修改 /usr 或安装系统依赖。"""
import platform,subprocess,json,tempfile,os,hashlib
from pathlib import Path
def sha(p):return hashlib.sha256(p.read_bytes()).hexdigest()
def build():
    if platform.machine()!='aarch64':raise RuntimeError('在 KV260 运行此步骤')
    here=Path(__file__).resolve().parent
    src=here/'kv_float.c'
    flags=['-std=c11','-Wall','-Wextra','-Werror','-shared','-fPIC','-O3','-mcpu=cortex-a53']
    with tempfile.TemporaryDirectory(dir=here) as d:
        out=Path(d)/'kv_float.so'
        subprocess.run(['gcc',*flags,str(src),'-o',str(out)],check=True)
        m=dict(sha256=sha(out),source_sha256=sha(src),common_sha256=sha(here/"kv_preprocess.c"),flags=flags,
               compiler=subprocess.check_output(['gcc','--version'],text=True).splitlines()[0])
        out.with_suffix('.json').write_text(json.dumps(m,indent=2),encoding='utf8')
        for p in (out,out.with_suffix('.json')):os.replace(p,here/p.name)
        print(m)
if __name__=='__main__':build()
