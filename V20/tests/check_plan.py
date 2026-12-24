"""Validate the public 224-bit address program. No images or coefficients required."""
from pathlib import Path
import re

ROM = Path(__file__).resolve().parents[1]/"hardware/rtl/v18_plan.v"
WIDTHS = (24,16,32,16,16,32,32,16,2,4,15,15)
SRAM = 1 << 31


def check(ok, msg):
    if not ok:
        raise ValueError(msg)


def decode():
    pattern = r"9'd(\d+): row <= 224'h([0-9a-fA-F]{56});"
    for i,(index,h) in enumerate(re.findall(pattern, ROM.read_text(encoding="ascii"))):
        bits = int(h,16)
        fields = []
        for width in WIDTHS:
            fields.append(bits & ((1 << width)-1))
            bits >>= width
        check(i == int(index) and bits == 0, f"ROM index or reserved bits {i}")
        yield fields


def check_plan():
    # [DDR reads, DDR writes, scratch reads, scratch writes] in bytes.
    totals = [0,0,0,0]
    def account(addr, n, write):
        local = bool(addr & SRAM)
        offset = addr - (SRAM if local else 0)
        limit = 128*1024 if local else 8*1024*1024
        check(0 <= offset < offset+n <= limit and (offset|n) % 4 == 0,
              f"Packet {i} out of range or misaligned")
        totals[2*int(local)+int(write)] += n

    program = list(decode())
    check(len(program) == 387, "Expected 387 packets")
    for i,(const,tail,src,line,rows,step,dst,words,mode,groups,pixels,pitch) in enumerate(program):
        n = 4*(16+tail)
        check(0x42000 <= const and const+n <= 0x42000+2631936, f"Constant block {i}")
        account(const,n,False)
        for j in range(rows):
            account((src+j*step) & 0xffffffff,4*line,False)  # 32-bit RTL addition
        if mode == 0:
            account(dst,4*words,True)
        elif mode == 1:
            check(words == groups*pixels and pixels % 4 == 0 and pitch >= pixels,f"Planes {i}")
            for channel in range(4*groups):
                account(dst+channel*pitch,pixels,True)
        else:
            check(mode == 2 and words > 0 and words % 128 == 0,f"Stem {i}")
            for j in range(words//128):
                account(dst+j*520,512,True)
    check(program[-1][6:9] == [0x41000,20,0], "Unexpected classifier output")
    check(totals == [6337900,3424336,1506304,1223680], "Traffic ledger differs")
    print(f"PASS packets={len(program)} DDR_read/write={totals[:2]} scratch_read/write={totals[2:]} bytes")


if __name__ == "__main__":
    check_plan()
