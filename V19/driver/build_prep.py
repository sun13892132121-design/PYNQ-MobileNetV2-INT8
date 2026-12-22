"""Build only the fused experiment; the verified V17 driver stays unchanged."""
import argparse
import hashlib
from pathlib import Path
import subprocess

HERE = Path(__file__).resolve().parent
DRIVER = HERE
BMP_SHA = "f6f97784c7a6b89a2180c39e6c68843024ed3226194c598cb86e9d67ab8e0e35"


def build(output, driver=DRIVER, cc="gcc", pynq=False):
    # V17 keeps parse, tent, init_horizontal, filter_row and combine static.
    # Reuse the exact code in a single TU, without linking MMIO/DMA symbols.
    src = (Path(driver)/"bmp_preprocess.c").read_bytes().replace(b"\r\n", b"\n")
    if hashlib.sha256(src).hexdigest() != BMP_SHA or src.count(b"\n/* C ABI:") != 1:
        raise ValueError("Unexpected V17 BMP decoder; review before rebuilding")
    c = src.split(b"\n/* C ABI:")[0] + b'\n#line 1 "packed_stem.c"\n'
    c += (HERE/"packed_stem.c").read_bytes()
    flags = ["-std=c11", "-shared", "-fPIC", "-Wall", "-Wextra", "-Werror", "-O3"]
    if pynq:
        flags += ["-mcpu=cortex-a9","-mfpu=neon","-mfloat-abi=hard"]
    subprocess.run([cc, *flags, "-x", "c", "-", "-o", str(output)], input=c, check=True)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--pynq", action="store_true")
    p.add_argument("--driver", type=Path, default=DRIVER)
    p.add_argument("--cc", default="gcc")
    p.add_argument("-o", type=Path, default=HERE/"prep18.so")
    a = p.parse_args()
    build(a.o, a.driver, a.cc, a.pynq)
