"""Offline input layout test with synthetic bytes. No PYNQ or model required."""
import argparse
import io
from pathlib import Path
import subprocess
import sys

import numpy as np
from PIL import Image

DRIVER = Path(__file__).resolve().parents[1]/"driver"
sys.path.insert(0, str(DRIVER))
from build_prep import build
from engine20 import _load_native, INPUT_BYTES
from prep18 import PackedStem


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--work", type=Path, required=True, help="a new scratch directory")
    args = p.parse_args()
    out = args.work.resolve()
    out.mkdir(parents=True,exist_ok=False)
    subprocess.run(["gcc","-std=c11","-shared","-O3","-fPIC","-Wall","-Wextra","-Werror",
                    str(DRIVER/"input_layout.c"), str(DRIVER/"bmp_preprocess.c"),
                    "-o", str(out/"transfer.so")],check=True)
    build(out/"prep18.so")
    # Load Python from the source tree and the two test libraries from scratch.
    (out/"fast_preprocess.py").write_bytes((DRIVER/"fast_preprocess.py").read_bytes())
    rng = np.random.default_rng(18)
    lut = rng.integers(-127,128,size=(3,256),dtype=np.int8)
    prep,pack = _load_native(out,lut)
    direct = PackedStem(prep,pack,out/"prep18.so")
    if direct.fn is None:
        raise RuntimeError(direct.load_error)
    for height,width,fmt in ((256,256,"BMP"),(297,301,"BMP"),(385,512,"BMP"),
                             (33,17,"BMP"),(128,256,"PNG")):
        image = rng.integers(0,256,size=(height,width),dtype=np.uint8)
        stream = io.BytesIO()
        Image.fromarray(image).save(stream,fmt)
        data = bytearray(stream.getvalue())
        if fmt == "BMP":
            data[57:1078:4] = bytes(256)  # reserved palette bytes
        blob = bytes(data)
        raw,chw = prep.preprocess(io.BytesIO(blob))
        baseline = np.full(INPUT_BYTES,13,np.uint8)
        if pack(chw.ctypes.data,chw.nbytes,baseline.ctypes.data,INPUT_BYTES,0,257):
            raise RuntimeError("Reference pack failed")
        output = np.full(INPUT_BYTES+64,0xa5,np.uint8)
        route = direct.write(blob,output)
        if route != ("direct" if fmt=="BMP" else "unsupported"):
            raise RuntimeError(f"Unexpected route {route}")
        expected = np.zeros((257,257,4),np.int8)
        expected[1:,1:,:3] = lut[:,raw].transpose(1,2,0)
        np.testing.assert_array_equal(expected.view(np.uint8).ravel(),baseline)
        np.testing.assert_array_equal(baseline,output[:INPUT_BYTES])
        np.testing.assert_array_equal(output[INPUT_BYTES:],0xa5)
    print("PASS input",dict(direct.routes))


if __name__ == "__main__":
    main()
