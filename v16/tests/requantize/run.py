"""Run deterministic V16 requantization unit checks using Vivado 2024.2 XSim."""
from collections import Counter
from pathlib import Path
import argparse
import hashlib
import json
import os
import random
import re
import subprocess

HERE = Path(__file__).resolve().parent
BUILD = HERE / "build"
SEED = 0x160008
LOW = -(1 << 31)
HIGH = (1 << 31)-1


def source():
    rng = random.Random(SEED)
    # Edge fields: category, resetn, valid, clip8, shift, signed acc, multiplier.
    def rand(phase, reset=1, valid=1):
        return phase, reset, valid, rng.randrange(2), rng.randint(1,62), rng.randint(LOW,HIGH), rng.randint(1,HIGH)
    def gap(length=12):
        for _ in range(length):
            yield rand("bubble",valid=0)
    yield rand("reset",0)
    yield rand("reset",0,0)
    yield "isolated",1,1,0,1,-1,1
    yield from gap()
    # All shifts, both clipping modes, signed split-word boundaries, products near +/-2^62.
    accs = [LOW,LOW+1,LOW+65535,-65537,-65536,-65535,-32769,-129,-128,-127,-126,-3,-1,
            0,1,3,126,127,128,129,32767,65535,65536,65537,HIGH-65535,HIGH-1,HIGH]
    coeffs = [1,2,3,32767,32768,65535,65536,65537,2**30-1,2**30,2**30+1,HIGH-1,HIGH]
    for s in range(1,63):
        for a in accs:
            for m in coeffs:
                for c in [0,1]:
                    yield "cross",1,1,c,s,a,m
    yield from gap()
    # Construct half-way values and neighbors, including shift 62 (negative exact tie).
    for s in range(1,63):
        m = 1 << min(30, s-1)
        half = (1 << (s-1))//m
        for q in [0,1,2,125,126,127,128,32767,65535,2**30-1]:
            for delta in [-1,0,1]:
                for sign in [-1,1]:
                    a = sign*((2*q+1)*half+delta)
                    if LOW<=a<=HIGH:
                        for c in (0,1):
                            yield "round",1,1,c,s,a,m
    yield from gap()
    # Reset after 1..9 active samples. This includes reset on the expected output edge.
    for depth in range(1,10):
        for _ in range(depth):
            yield rand("pre_reset")
        yield rand("reset",0)
        yield rand("first_after_reset")
        yield from gap()
    for _ in range(32768):
        yield rand("fullrate")
    yield from gap()
    for _ in range(45000):
        yield rand("bubbles",int(rng.randrange(113)!=0),int(rng.randrange(4)!=0))
    yield from gap(20)


def oracle(a,m,s,c):
    # Arbitrary precision products. No split multipliers or round-bias shift.
    product = a*m
    divisor = 2**s
    quotient, remainder = divmod(abs(product),divisor)
    nearest = quotient+int(2*remainder>=divisor)
    signed = -nearest if product<0 else nearest
    lo,hi = (-127,127) if c else (LOW,HIGH)
    return product, max(lo,min(hi,signed)), 2*remainder==divisor, not lo<=signed<=hi


def generate():
    stats = Counter()
    shifts = set()
    ties = set()
    categories = Counter()
    stream = list(source())
    with (BUILD / "samples.mem").open("w",encoding="ascii",newline="\n") as f:
        for i,(phase,reset,valid,c,s,a,m) in enumerate(stream):
            if not (LOW<=a<=HIGH and 1<=m<=HIGH and 1<=s<=62):
                raise ValueError((phase,a,m,s))
            p,q,tie,clipped = oracle(a,m,s,c)
            x = (reset<<168)|(valid<<167)|(c<<166)|(s<<160)|((a & 0xffffffff)<<128)|(m<<96)
            x |= ((p & 0xffffffffffffffff)<<32)|(q & 0xffffffff)
            f.write(f"{x:043x}\n")
            categories[phase]+=1
            stats["cycles"]+=1
            if not reset:
                stats["reset_cycles"]+=1
                continue
            if not valid:
                stats["bubbles"]+=1
                continue
            stats["accepted"]+=1
            if all(row[1] for row in stream[i+1:i+4]):
                stats["products"]+=1
            if not all(row[1] for row in stream[i+1:i+8]):
                stats["flushed"]+=1
                continue
            stats["checked"]+=1
            shifts.add((s,c))
            if tie:
                ties.add(s)
                stats["ties_negative" if p<0 else "ties_positive"]+=1
                if not clipped: stats["unclipped_ties"]+=1
            if clipped: stats[f"clip_{8 if c else 32}_{'neg' if p<0 else 'pos'}"]+=1
    if len(shifts)!=124 or len(ties)!=62 or not stats["flushed"]:
        raise ValueError("Incomplete coverage")
    (BUILD/"count.txt").write_text(str(len(stream))+"\n",encoding="ascii")
    return dict(stats),dict(categories)


def digest(f):
    return hashlib.sha256(f.read_bytes()).hexdigest()


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rtl",type=Path,default=HERE.parents[1]/"hardware/rtl/requantize.v")
    parser.add_argument("--bin",type=Path,default=Path(os.getenv("XILINX_VIVADO","."))/"bin")
    args=parser.parse_args()
    BUILD.mkdir(exist_ok=True)
    rtl=args.rtl.resolve()
    h=digest(rtl)
    totals,phases=generate()

    def run(tool,*argv):
        log=HERE/(tool+".log")
        with log.open("wb") as f:
            rc=subprocess.call([str(args.bin.resolve()/(tool+".bat")),*map(str,argv)],cwd=BUILD,
                               stdout=f,stderr=subprocess.STDOUT)
        text=log.read_text(encoding="utf8",errors="replace")
        if rc or re.search(r"(?i)(fatal|error):",text):
            raise SystemExit(f"{tool} failed {rc}\n{text[-2000:]}")
        return text

    run("xvlog","--sv",rtl,HERE/"tb_requantize.sv")
    run("xelab","tb_requantize","-s","rq_unit","--mt","2")
    text=run("xsim","rq_unit","-tclbatch","../run.tcl")
    pass_line=re.findall(r"^RQ_PASS .+$",text,re.M)
    if len(pass_line)!=1 or "FIRST launch=2 output=9 observed_after_NBA=1" not in text:
        raise SystemExit("No unique pass marker or isolated latency mismatch")
    counts={k:int(v) for k,v in re.findall(r"(\w+)=(\d+)",pass_line[0])}
    for k in ["cycles","accepted","products","checked","flushed"]:
        if counts[k]!=totals[k]:
            raise SystemExit(f"{k} mismatch {counts[k]} != {totals[k]}")
    if digest(rtl)!=h: raise SystemExit("DUT changed during simulation")
    report=dict(rtl=str(rtl),sha256=h,seed=SEED,clock_stages=8,post_edge_delta=7,
                first_launch=2,first_result=9,max_burst=counts["max_burst"],totals=totals,
                phase_lengths=phases,sample_sha256=digest(BUILD/"samples.mem"),
                shifts_per_mode=62,tie_shifts=62,result="PASS")
    (HERE/"summary.json").write_text(json.dumps(report,indent=2)+"\n",encoding="utf8")
    print(pass_line[0],flush=True)


if __name__=="__main__":
    main()
