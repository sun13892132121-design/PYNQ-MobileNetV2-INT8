"""V20 one START per frame. Caller owns the board lock and loaded overlay.

Public edition: the caller supplies a 3x256 int8 input lookup table,
a matching packed constant image and its deployment metadata. All source
modules and compiled libraries are loaded from this driver directory.
Do not restore the overlay until close() has returned successfully.
"""
import ctypes as ct
import hashlib
import importlib.util
import io
import json
import math
from pathlib import Path
import threading
from time import perf_counter

import numpy as np

COMMAND, STATUS, BASE, SIZE, FAULT = 0, 4, 8, 12, 16
DONE_COUNT, VERSION, START_COUNT = 0x2c, 0x30, 0x34
HW_ID = 0x00200113

PACB_LAYOUT = "pw_coefficients_first_v1_pacb"



def read_pacb(root, *, program_sha256, params_sha256):
    """Reject an old or mixed package before programming or writing any device buffer."""
    for digest in (program_sha256, params_sha256):
        if not isinstance(digest,str) or len(digest)!=64 or any(c not in "0123456789abcdef" for c in digest):
            raise ValueError("Supply both trusted SHA-256 digests")
    root = Path(root)
    meta = json.loads((root/"model.json").read_bytes())
    if (meta.get("hw_id") != f"0x{HW_ID:08x}"
            or meta.get("parameter_order") != PACB_LAYOUT
            or meta.get("program_sha256") != program_sha256
            or meta.get("params_sha256") != params_sha256):
        raise ValueError("Expected the V20 PACB model and program")
    params = (root/"parameters.bin").read_bytes()
    if hashlib.sha256(params).hexdigest() != params_sha256:
        raise ValueError("Wrong PACB parameter image")
    return meta, params


BUSY, COMPLETED, FAILED, REJECTED = 1, 2, 4, 8
COUNTERS = {"packets": 0x14, "cycles": 0x18, "read_words": 0x1c, "write_words": 0x20,
            "run_cycles": 0x24, "stall_cycles": 0x28}
ARENA_BYTES = 8 << 20
INPUT_BYTES = 257 * 257 * 4
OUTPUT_BYTES = 20 * 4
INPUT_SYNC = (INPUT_BYTES + 63) & ~63
OUTPUT_SYNC = (OUTPUT_BYTES + 63) & ~63
# Keep the allocation alive even if the caller drops a failed engine. Never
# free an outstanding DMA target from __del__ or a generic finally block.
_PINNED = set()


def _load_native(driver, pixel_lut):
    spec = importlib.util.spec_from_file_location("_v20_preprocess", driver/"fast_preprocess.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    prep = module.NativePreprocess()
    if (not isinstance(pixel_lut, np.ndarray) or pixel_lut.dtype != np.int8
            or pixel_lut.shape != (3, 256)):
        raise ValueError("Expected int8 input lookup table of shape (3, 256)")
    prep.pixel_lut = pixel_lut.copy(order="C")
    prep.pixel_lut.setflags(write=False)
    lib = ct.CDLL(str(driver/"transfer.so"))
    prep.apply_lut = lib.apply_lut
    prep.apply_lut.argtypes = [ct.c_void_p] * 3
    prep.apply_lut.restype = None
    prep.bind_preprocess(lib)
    pack = lib.v16_pack_stem
    pack.argtypes = [ct.c_void_p, ct.c_uint32] * 2 + [ct.c_uint32] * 2
    pack.restype = ct.c_int
    return prep, pack


class Engine20:
    def __init__(self, root, mmio, *, pixel_lut, program_sha256, params_sha256, timeout=3.0, direct=False, dual=False):
        from pynq import allocate
        from pyxrt import xclBOSyncDirection as direction

        self.timeout = float(timeout)
        if not math.isfinite(self.timeout) or self.timeout <= 0:
            raise ValueError("Expected a positive timeout in seconds")
        self.mmio = mmio
        self._lock = threading.Lock()
        self.poisoned = False
        self.closed = False
        self._sequence = self._idle()
        root = Path(root).resolve()
        meta, params = read_pacb(root, program_sha256=program_sha256, params_sha256=params_sha256)
        stats = meta["stats"]
        if (meta["arena_bytes"] != ARENA_BYTES or meta["image"] != 0
                or meta["output"] != 0x41000 or meta["parameters"] != 0x42000
                or meta["features"] != 0x300000 or len(params) != stats["constant_bytes"]
                or not 0 < len(params) <= meta["features"] - meta["parameters"]
                or meta["params_sha256"] != params_sha256):
            raise ValueError("Incompatible V20 arena layout or parameters")
        if any(stats[k] <= 0 or stats[k] % 4 for k in ("ddr_read", "ddr_write")):
            raise ValueError("Invalid DDR byte counts")
        packets = stats.get("packets", 387)
        if type(packets) is not int or packets <= 0:
            raise ValueError("Invalid packet count")
        if dual and not direct:
            raise ValueError("Dual buffers need direct preprocessing")
        self.expected = {"packets": packets, "read_words": stats["ddr_read"] // 4,
                         "write_words": stats["ddr_write"] // 4}
        driver = Path(__file__).resolve().parent
        self._prep, self._pack = _load_native(driver, pixel_lut)
        self._direct = None
        if direct:
            spec = importlib.util.spec_from_file_location("_packed18", driver/"prep18.py")
            prep18 = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(prep18)
            self._direct = prep18.PackedStem(self._prep,self._pack,driver/'prep18.so')
            if self._direct.fn is None:
                raise RuntimeError("Explicit fused preprocessing requested but unavailable")
        self._to = direction.XCL_BO_SYNC_BO_TO_DEVICE
        self._from = direction.XCL_BO_SYNC_BO_FROM_DEVICE
        self._out = meta["output"]
        self._slots = []
        self._bases = []
        self._index = 0
        self._armed = False
        _PINNED.add(self)
        try:
            # Both slots use the unchanged base-relative hardware layout.
            # Separate allocations keep the PS input flush away from PL writes.
            for _ in range(2 if dual else 1):
                a = allocate(shape=(ARENA_BYTES,), dtype=np.uint8)
                self._slots.append(a)
                base = int(a.physical_address)
                if (base & 63 or not 0x100000 <= base <= 0x1f800000
                        or a.offset != 0 or a.nbytes != ARENA_BYTES or a.bo.size() < ARENA_BYTES
                        or a.dtype != np.uint8 or not a.flags.c_contiguous
                        or any(abs(base-other) < ARENA_BYTES for other in self._bases)
                        or any(np.shares_memory(a, old) for old in self._slots[:-1])):
                    raise RuntimeError("Invalid or overlapping PYNQ allocation for V20")
                self._bases.append(base)
            for a in self._slots:
                mem = np.asarray(a)
                mem.fill(0)
                off = meta["parameters"]
                mem[off:off+len(params)] = np.frombuffer(params, np.uint8)
                a.bo.sync(self._to, ARENA_BYTES, 0)
            if self._idle() != self._sequence:
                raise RuntimeError("Frame counters changed during initialization")
            self._armed = True
            mmio.write(BASE, self._bases[0])
            mmio.write(SIZE, ARENA_BYTES)
            self._check_owner()
        except BaseException as exc:
            self.poisoned = True
            # If initialization failed after allocation, caller may retry
            # exc.engine20.close() once the accelerator is verifiably idle.
            exc.engine20 = self
            raise

    def _idle(self, allow_fault=False):
        read = self.mmio.read
        if read(VERSION) != HW_ID:
            raise RuntimeError("Expected V20 PACB hardware ID 0x00200113")
        status = read(STATUS)
        if status & BUSY:
            raise RuntimeError("V20 is busy, leave the overlay and buffer intact")
        if not allow_fault and status & (FAILED | REJECTED):
            raise RuntimeError(f"V20 status={status:#x} fault={read(FAULT):#x}")
        count = read(START_COUNT)
        if read(DONE_COUNT) != count:
            raise RuntimeError("V20 frame counters disagree")
        return count

    def _check_owner(self):
        if (self._idle() != self._sequence or self.mmio.read(BASE) != self._bases[self._index]
                or self.mmio.read(SIZE) != ARENA_BYTES):
            raise RuntimeError("V20 frame ownership changed")

    def preprocess_stats(self):
        if self._direct is None:
            return self._prep.preprocess_stats()
        return dict(routes=dict(self._direct.routes),fused=True)

    def predict(self, blob):
        if not self._lock.acquire(blocking=False):
            raise RuntimeError("Concurrent Engine20 request")
        try:
            return self._predict(blob)
        finally:
            self._lock.release()

    def resident(self, images):
        """V19 comparison path. Stage on ARM, copy only after PL completes."""
        return self._batch(images, dual=False)

    def resident_dual(self, images):
        """Prepare each next input directly in the idle hardware arena."""
        return self._batch(images, dual=True)

    def _batch(self, images, dual):
        if self._direct is None or not 1 <= len(images) <= 128:
            raise ValueError("Need fused preprocessing and 1 to 128 images")
        images = tuple(images)
        if any(not isinstance(b, bytes) and type(b) is not io.BytesIO for b in images):
            raise TypeError("Each input must be encoded bytes or io.BytesIO")
        # Hold the lock across frame boundaries. Neither close() nor another
        # caller may overwrite the slot prepared for the next START.
        if not self._lock.acquire(blocking=False):
            raise RuntimeError("Concurrent Engine20 request")
        try:
            if dual and len(self._slots) != 2:
                raise RuntimeError("Initialize Engine20 with dual=True")
            stage = None if dual else np.empty(INPUT_BYTES, dtype=np.uint8)
            results = []
            start = began = perf_counter()
            for i, blob in enumerate(images):
                following = images[i+1] if i+1 < len(images) else None
                scores, info = self._predict(blob, i != 0, stage, following, dual)
                info["latency_ms"] = (perf_counter()-began)*1000
                began = info.pop("following_started")
                results.append((scores, info))
            return results, perf_counter()-start
        finally:
            self._lock.release()

    def _predict(self, blob, ready=False, stage=None, following=None, dual=False):
        """Return (19 signed scores copied out of the BO, frame statistics).

        blob is an encoded image, with ZIP extraction already complete.
        preprocess_ms includes pack_ms. No comparison or display is timed.
        """
        start = perf_counter()
        try:
            if self.closed or self.poisoned:
                raise RuntimeError("V20 engine closed or failed")
            self._check_owner()
            switched = dual and ready
            if switched:
                # Previous DONE, counters and scores were all checked. The
                # other slot was already prepared and flushed during that job.
                new_index = 1 - self._index
                base = self._bases[new_index]
                self.mmio.write(BASE, base)
                if self.mmio.read(BASE) != base:
                    raise RuntimeError("V20 failed to switch input arena")
                self._index = new_index
            checked = perf_counter()
            stream = blob if isinstance(blob, io.BytesIO) else io.BytesIO(blob)
            a = self._slots[self._index]
            if ready:
                if not dual:
                    np.copyto(np.asarray(a)[:INPUT_BYTES], stage)
                packed = packed_start = perf_counter()
            elif self._direct is not None:
                self._direct.write(stream, np.asarray(a)[:INPUT_BYTES])
                # No separately timed pack stage in fused mode, including fallback.
                packed = packed_start = perf_counter()
            else:
                _, q = self._prep.preprocess(stream)
                packed_start = perf_counter()
                if q.shape != (3, 256, 256) or q.dtype != np.int8 or not q.flags.c_contiguous:
                    raise RuntimeError("Bad V17 quantized input")
                if self._pack(q.ctypes.data, q.nbytes, a.ctypes.data, INPUT_BYTES, 0, 257):
                    raise RuntimeError("v16_pack_stem failed")
                packed = perf_counter()
            if not switched:
                a.bo.sync(self._to, INPUT_SYNC, 0)
            flushed = perf_counter()
            read = self.mmio.read
            target = (self._sequence + 1) & 0xffffffff
            self.mmio.write(COMMAND, 1)
            deadline = flushed + self.timeout
            following_started = following_ended = next_flush_ms = 0.0
            deferred = None
            if following is not None:
                following_started = perf_counter()
                try:
                    if dual:
                        idle = self._slots[1 - self._index]
                        self._direct.write(following, np.asarray(idle)[:INPUT_BYTES])
                        following_ended = perf_counter()
                        idle.bo.sync(self._to, INPUT_SYNC, 0)
                        next_flush_ms = (perf_counter()-following_ended)*1000
                    else:
                        self._direct.write(following, stage)
                        following_ended = perf_counter()
                except Exception as exc:
                    # Drain the outstanding frame and release ownership first.
                    deferred = exc
            while True:
                status = read(STATUS)
                if status & (FAILED | REJECTED):
                    raise RuntimeError(f"V20 status={status:#x} fault={read(FAULT):#x}")
                if status == COMPLETED:
                    break
                if perf_counter() >= deadline:
                    raise TimeoutError(f"V20 timeout, status={status:#x}, buffer retained")
            waited = perf_counter()
            if read(FAULT) or read(DONE_COUNT) != target or read(START_COUNT) != target:
                raise RuntimeError("Stale frame or incorrect START/DONE count")
            info = {key: read(offset) for key, offset in COUNTERS.items()}
            if (any(info[k] != val for k, val in self.expected.items())
                    or not 0 < info["run_cycles"] <= info["cycles"]
                    or info["stall_cycles"] > info["cycles"]):
                raise RuntimeError(f"Unexpected V20 counters: {info}, expected {self.expected}")
            # Exactly one readback, containing scores and the hardware argmax.
            a.bo.sync(self._from, OUTPUT_SYNC, self._out)
            result = np.frombuffer(np.asarray(a), "<i4", 20, self._out).copy()
            scores = result[:19]
            if int(result[19]) != int(scores.argmax()):
                raise RuntimeError("V20 argmax mismatch")
            self._sequence = target
            end = perf_counter()
            info.update(elapsed_ms=(end-start)*1000, guard_ms=(checked-start)*1000,
                        preprocess_ms=(packed-checked)*1000, pack_ms=(packed-packed_start)*1000,
                        flush_ms=(flushed-packed)*1000, wait_ms=(waited-flushed)*1000,
                        readback_ms=(end-waited)*1000, frame=target, argmax=int(result[19]))
            if deferred is not None:
                raise deferred
            if stage is not None or dual:
                # In this probe wait_ms also includes work on the following frame.
                info.update(following_started=following_started,
                            following_ms=(following_ended-following_started)*1000,
                            next_flush_ms=next_flush_ms, slot=self._index,
                            copy_ms=info["preprocess_ms"] if ready and not dual else 0.0)
            return scores, info
        except BaseException:
            self.poisoned = True
            raise

    def close(self):
        """Disarm and release only after confirming no pending transactions."""
        if not self._lock.acquire(blocking=False):
            raise RuntimeError("Cannot close an active Engine20 request")
        try:
            if self.closed:
                return
            self._idle(allow_fault=True)
            if self._armed:
                if self.mmio.read(BASE) not in [0, *self._bases]:
                    raise RuntimeError("V20 arena ownership changed")
                self.mmio.write(SIZE, 0)
                self.mmio.write(BASE, 0)
                self._idle(allow_fault=True)
                if self.mmio.read(BASE) or self.mmio.read(SIZE):
                    raise RuntimeError("V20 still references the buffer")
                self._armed = False
            while self._slots:
                self._slots[-1].freebuffer()
                self._slots.pop()
            self.closed = True
            _PINNED.discard(self)
        except BaseException:
            self.poisoned = True
            raise
        finally:
            self._lock.release()
