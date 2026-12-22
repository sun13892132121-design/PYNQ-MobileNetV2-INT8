"""Standalone XSim tests. The two optional full-system runs need private vectors."""
from pathlib import Path
from synthetic import generate
import argparse
import os
import re
import shutil
import subprocess

ROOT = Path(__file__).resolve().parents[1]
HW = ROOT/"hardware"


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--work", required=True, type=Path, help="a new short scratch directory")
    p.add_argument("--bin", type=Path, help="Vivado bin (defaults to tools on PATH)")
    p.add_argument("--vectors", type=Path, help="directory containing seven matching .hex files")
    opt = p.parse_args()
    work = opt.work.resolve()
    work.mkdir(parents=True, exist_ok=False)
    for d in ("rtl", "testbench"):
        for f in (HW/d).iterdir():
            if f.suffix in (".v", ".sv", ".svh"):
                shutil.copyfile(f, work/f.name)

    def run(cmd, *args):
        exe = cmd+(".bat" if os.name == "nt" else "")
        if opt.bin:
            exe = str(opt.bin.resolve()/exe)
        result = subprocess.run([exe,*args], cwd=work, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        log = result.stdout.decode("utf-8", errors="replace")
        if result.returncode or re.search(r"^(?:ERROR:|FATAL:|FAIL )",log,re.I|re.M):
            raise RuntimeError(log[-3000:])
        return log

    def simulate(snapshot, marker, *args):
        log = run("xsim", snapshot, *args, "-runall")
        lines = [s for s in log.splitlines() if s.startswith(marker)]
        if len(lines) != 1:
            raise RuntimeError(log[-3000:])
        print(lines[0],flush=True)

    generate(work)
    run("xvlog", *sorted(f.name for f in work.glob("*.v")))
    run("xvlog", "-sv", *sorted(f.name for f in work.glob("*.sv")))
    for top,marker in (("tb_control","V19_CONTROL_PASS"), ("tb_scatter","PASS packets="),
                       ("tb_burst","PASS V19_BURST"), ("tb_fused","PASS V19_FUSED"),
                       ("tb_system",None), ("tb_fault",None)):
        run("xelab",top,"-s",top+"_sim","-mt","2","-L","xpm")
        if marker:
            simulate(top+"_sim",marker)
        else:
            print("Elaborated",top,flush=True)
    if opt.vectors is None:
        print("Skipped full-frame and fault simulation (no external vectors)")
        return

    for name,count,width in (("boot",362784,16), ("tx",1961051,8), ("rx",1162004,8),
                             ("tx_end",387,8), ("rx_end",387,8), ("scores",20,8), ("node_end",48,8)):
        path = opt.vectors/(name+".hex")
        token = re.compile(r"[a-fA-F0-9]{"+str(width)+r"}")
        with path.open(encoding="ascii") as f:
            n = 0
            for line in f:
                if not token.fullmatch(line.strip()):
                    raise ValueError(f"Invalid hex in {path}")
                n += 1
        if n != count:
            raise ValueError(f"Expected {count} lines in {path}")
        shutil.copyfile(path,work/path.name)
    simulate("tb_fault_sim","PASS V19_FAULT bresp=0","-testplusarg","FAULT")
    simulate("tb_fault_sim","PASS V19_FAULT bresp=1","-testplusarg","FAULT","-testplusarg","BRESP")
    simulate("tb_system_sim","PASS V19_SYSTEM")


if __name__ == "__main__":
    main()
