"""V16 BMP acceleration. Keep PIL for unsupported formats and unusual streams."""
import ctypes as ct
import io
import os
from collections import Counter

import numpy as np
from PIL import Image


_MAX_BYTES = 1078 + 4096 * 4096


def _read_bmp_candidate(path):
    # The board benchmark opens the original ZIP entries as BytesIO. Read
    # the entire object just as PIL seeks to the start; no mutable buffer.
    if type(path) is io.BytesIO:
        return path.getvalue()
    if isinstance(path, (str, os.PathLike)) and os.path.isfile(path):
        if os.path.getsize(path) <= _MAX_BYTES:
            with open(path, "rb") as f:
                return f.read(_MAX_BYTES + 1)
    return None


class NativePreprocess:
    """Add preprocessing to PrecisionDriver without changing infer_image."""

    preprocess_enabled = True
    _bmp_lut = None

    def bind_preprocess(self, lib):
        fn = getattr(lib, "v16_bmp_lut", None)
        if fn is not None:
            fn.argtypes = [ct.c_char_p, ct.c_size_t] + [ct.c_void_p, ct.c_size_t] * 3
            fn.restype = ct.c_int
        self._bmp_lut = fn
        self.reset_preprocess_stats()

    def reset_preprocess_stats(self):
        self._prep_counts = Counter()

    def preprocess_stats(self):
        counts = getattr(self, "_prep_counts", {})
        total = sum(counts.values())
        hits = counts.get("bmp8", 0)
        return dict(total=total, native=hits, fallback=total-hits,
                    hit_rate=hits/total if total else 0.0,
                    available=self._bmp_lut is not None,
                    enabled=bool(self.preprocess_enabled), routes=dict(counts))

    def _make_lut(self):
        # Keep the V15 float32 normalization, float64 division and symmetric
        # round-away-from-zero on ties. This is model-specific, never static.
        x = np.repeat(np.arange(256, dtype=np.uint8)[None, None, :].astype(
            np.float32)/np.float32(255), 3, axis=0)
        x = (x-np.array([.485, .456, .406], np.float32)[:, None, None]) / (
            np.array([.229, .224, .225], np.float32)[:, None, None])
        v = x.astype(np.float64) / self.plan["input_scale"]
        q = np.clip(np.sign(v)*np.floor(np.abs(v)+.5), -127, 127).astype(np.int8)
        return q[:, 0, :]

    def preprocess(self, path):
        if not hasattr(self, "_prep_counts"):
            self.reset_preprocess_stats()
        if not hasattr(self, "pixel_lut"):
            self.pixel_lut = self._make_lut()
        lut = self.pixel_lut
        if (not isinstance(lut, np.ndarray) or lut.dtype != np.int8
                or lut.shape != (3, 256) or not lut.flags.c_contiguous):
            raise ValueError("Expected contiguous int8 LUT with shape (3, 256)")
        q = np.empty((3, 256, 256), dtype=np.int8)
        if not self.preprocess_enabled:
            route = "disabled"
        elif self._bmp_lut is None:
            route = "unavailable"
        else:
            blob = _read_bmp_candidate(path)
            route = "stream_or_size"
            if blob is not None:
                if blob.startswith(b"BM") and 1078 <= len(blob) <= _MAX_BYTES:
                    raw = np.empty((256, 256), dtype=np.uint8)
                    rc = self._bmp_lut(blob, len(blob), lut.ctypes.data, lut.nbytes,
                                       raw.ctypes.data, raw.nbytes, q.ctypes.data, q.nbytes)
                    if rc == 1:
                        self._prep_counts["bmp8"] += 1
                        raw.setflags(write=False)
                        return raw, q
                    if rc != 0:
                        raise RuntimeError("Invalid native preprocessing contract")
                    route = "unsupported_bmp"
                else:
                    route = "other_format_or_size"
                path = io.BytesIO(blob)
        # Same V15 path for non-grayscale BMP, PNG, JPEG, IO wrappers etc.
        # Do not hide decoding errors by producing partial output.
        raw = np.asarray(Image.open(path).convert("L").resize(
            (256, 256), getattr(Image, "Resampling", Image).BILINEAR), np.uint8)
        if hasattr(self, "apply_lut"):
            if raw.shape != (256, 256) or not raw.flags.c_contiguous:
                raise ValueError("Expected a contiguous grayscale plane")
            self.apply_lut(raw.ctypes.data, lut.ctypes.data, q.ctypes.data)
        else:
            q = np.take(lut, raw, axis=1)
        self._prep_counts[route] += 1
        return raw, q
