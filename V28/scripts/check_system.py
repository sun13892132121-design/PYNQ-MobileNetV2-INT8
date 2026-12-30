"""V28 整机仿真。仅使用一帧冻结的输入、逐包参考流以及分数。"""
from pathlib import Path
import hashlib, subprocess, tempfile, shutil, sys
root = Path(__file__).resolve().parents[1]
src = root / 'src'
sim = root / 'sim'
tb = sim / 'tb'
front_only='--front' in sys.argv
packed='--packed' in sys.argv
out = root / 'results'/('packed_front.log' if front_only and packed else
                        'front.log' if front_only else 'packed.log' if packed else 'system.log')

def main():
    # 公开仓库不附带内部测试向量，缺少输入时保留已有仿真日志。
    if not (sim/'vectors/sha256.txt').is_file():
        raise SystemExit('整帧仿真需要配套的 sim/vectors 目录和 sha256.txt，公开源码不含测试向量。')
    out.parent.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=sim) as td, out.open('wb') as log:
        work = Path(td)
        for line in (sim/'vectors/sha256.txt').read_text().splitlines():
            digest, name = line.split()
            f = sim/'vectors'/name
            if hashlib.sha256(f.read_bytes()).hexdigest()!=digest:
                raise ValueError('参考向量校验失败 '+name)
            shutil.copyfile(f,work/name)
        shutil.copyfile(tb/'ports.svh',work/'ports.svh')
        def run(name,*args):
            tool = shutil.which(name)
            if not tool:
                raise RuntimeError(f'找不到 {name}，请先加载 Vivado 2024.2 运行环境')
            rc = subprocess.call([tool,*map(str,args)], cwd=work,
                                 stdout=log, stderr=subprocess.STDOUT)
            log.flush()
            if rc:
                raise RuntimeError(f'{name} 失败，详见 {out}')
        run('xvlog',*sorted(f for f in src.glob('*.v') if not f.name.startswith('kv260_')))
        run('xvlog','-sv',*sorted(src.glob('*.sv')),tb/'tb_system.sv')
        run('xelab','tb_system','-s','sys28','-L','xpm','-mt','2')
        args=[]
        if front_only:args+=['-testplusarg','FRONT']
        if packed:args+=['-testplusarg','PACKED']
        run('xsim','sys28',*args,'-runall')
    body=out.read_bytes()
    marker=b'PASS V28_FRONT 24 packets' if front_only else b'PASS V28_SYSTEM 387 packets TX=1886267 RX=1162004 output_bytes=80'
    if marker not in body or b'FAIL ' in body or b'FATAL' in body or b'ERROR:' in body:
        raise RuntimeError('整机验证未通过，检查 '+str(out))
    print('PASS',out)
if __name__=='__main__':
    main()
