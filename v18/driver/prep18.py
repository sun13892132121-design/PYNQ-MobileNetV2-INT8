"""Optional V18 host input writer. Does not start PL or touch caches."""
from collections import Counter
import ctypes as ct
import io
from pathlib import Path

import numpy as np

INPUT_BYTES = 257*257*4


class PackedStem:
    """Bind once to an initialized V17 NativePreprocess and v16_pack_stem.

    Call write(encoded_bytes_or_BytesIO, writable_uint8_arena) per frame.
    Return 'direct' or the successful fallback reason. Errors propagate.
    Caller must own the idle buffer and synchronize it after this call.
    """
    def __init__(self, native, pack, library=Path(__file__).with_name("prep18.so")):
        self.native = native
        self.pack = pack
        self.routes = Counter()
        self.load_error = None
        self.fn = None
        lut = native.pixel_lut
        if lut.shape != (3,256) or lut.dtype != np.int8 or not lut.flags.c_contiguous:
            raise ValueError("Expected the V17 input lookup table")
        self._snapshot = lut.tobytes()
        # Reuse all 768 signed bytes exactly. No new float quantization.
        self._lut = np.zeros((256,4), dtype=np.int8)
        self._lut[:,:3] = lut.T
        self._lut.setflags(write=False)
        self._address = self._lut.ctypes.data
        try:
            lib = ct.CDLL(str(Path(library).resolve()))
            lib.v18_prep_abi.argtypes = []
            lib.v18_prep_abi.restype = ct.c_uint32
            if lib.v18_prep_abi() != 0x180001:
                raise OSError("Incompatible v18_prep_abi")
            fn = lib.v18_bmp_stem
            fn.argtypes = [ct.c_char_p,ct.c_size_t] + [ct.c_void_p,ct.c_size_t]*2
            fn.restype = ct.c_int
            self.fn = fn
        except (AttributeError, OSError) as err:
            self.load_error = str(err)

    def write(self, image, dst):
        if (not isinstance(dst, np.ndarray) or dst.dtype != np.uint8
                or dst.nbytes < INPUT_BYTES or not dst.flags.c_contiguous
                or not dst.flags.writeable or dst.ctypes.data & 3):
            raise ValueError("Expected aligned, writable, contiguous uint8 destination")
        if type(image) is io.BytesIO:
            blob = image.getvalue()
        elif isinstance(image, bytes):
            blob = image
        else:
            raise TypeError("Expected bytes or io.BytesIO")
        prep = self.native
        address = dst.ctypes.data
        if self.fn is None:
            route = "library_unavailable"
        elif not prep.preprocess_enabled or prep._bmp_lut is None:
            route = "disabled"
        elif prep.pixel_lut.tobytes() != self._snapshot:
            route = "changed_lut"
        else:
            rc = self.fn(blob,len(blob),self._address,1024,address,INPUT_BYTES)
            if rc == 1:
                self.routes["direct"] += 1
                return "direct"
            if rc != 0:
                raise RuntimeError("Invalid v18_bmp_stem ABI, no frame may be submitted")
            route = "unsupported"
        stream = image if type(image) is io.BytesIO else io.BytesIO(blob)
        _, q = prep.preprocess(stream)
        if q.shape != (3,256,256) or q.dtype != np.int8 or not q.flags.c_contiguous:
            raise RuntimeError("Unexpected fallback CHW input")
        if self.pack(q.ctypes.data,q.nbytes,address,INPUT_BYTES,0,257):
            raise RuntimeError("Original v16_pack_stem failed")
        self.routes[route] += 1
        return route
