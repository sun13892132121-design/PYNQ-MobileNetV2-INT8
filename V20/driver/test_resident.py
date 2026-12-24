"""Synthetic noncoherent memory and MMIO test. No board, model or Vivado needed."""
import contextlib
import hashlib
import io
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
import engine20 as e
from audit_dual import audit

BASE0 = 0x01200000
OUT = 0x41000
CONST = 0x42000
PARAMS = bytes(range(32))
PLAN_HASH = hashlib.sha256(b"mock").hexdigest()


def model(root):
    (root/'parameters.bin').write_bytes(PARAMS)
    (root/'model.json').write_text(json.dumps(dict(
        arena_bytes=e.ARENA_BYTES, image=0, output=OUT, parameters=CONST, features=0x300000,
        params_sha256=hashlib.sha256(PARAMS).hexdigest(),
        parameter_order=e.PACB_LAYOUT, program_sha256=PLAN_HASH, hw_id=f"0x{e.HW_ID:08x}",
        stats=dict(constant_bytes=len(PARAMS), ddr_read=128, ddr_write=80, packets=387)
    )), encoding='utf8')


class Array(np.ndarray):
    def freebuffer(self):
        assert not self.bo.board.active and not self.bo.freed
        assert self.bo.board.reg[e.BASE] == self.bo.board.reg[e.SIZE] == 0
        self.bo.freed = True


class BO:
    def __init__(self, board, data):
        self.board = board
        self.data = data
        self.freed = self.ready = False
        self.packet = None
        self.result = None

    def size(self):
        return self.data.nbytes

    def sync(self, direction, size, offset):
        b = self.board
        assert not self.freed and self is not b.active
        if direction == 0 and size == e.ARENA_BYTES:
            assert offset == 0 and not b.active and self.data[CONST:CONST+len(PARAMS)].tobytes() == PARAMS
            assert not np.any(self.data[:CONST]) and not np.any(self.data[CONST+len(PARAMS):])
            b.boots += 1
        elif direction == 0:
            assert size == 264256 and offset == 0 and not self.ready
            if b.active and b.fail_flush:
                raise OSError("synthetic flush error")
            self.packet = self.data[:e.INPUT_BYTES].tobytes()
            assert self.packet == bytes([self.packet[0]]) * e.INPUT_BYTES
            self.ready = True
            b.flushes += 1
            b.hidden += int(b.active is not None)
        else:
            assert direction == 1 and (size, offset) == (128, OUT) and self.result is not None
            assert b.reg[e.BASE] == self.data.physical_address and not b.active
            self.data[OUT:OUT+80] = self.result.view(np.uint8)
            self.result = None
            b.reads += 1


class Board:
    def __init__(self):
        self.reg = {e.BASE:0, e.SIZE:0, e.VERSION:e.HW_ID, e.STATUS:0, e.DONE_COUNT:0,
                    e.START_COUNT:0, e.FAULT:0}
        self.reg.update({e.COUNTERS[k]: v for k, v in dict(packets=387, read_words=32,
                         write_words=20, cycles=1, run_cycles=1, stall_cycles=0).items()})
        self.slots = []
        self.active = None
        self.boots = self.reads = self.flushes = self.hidden = 0
        self.hold = self.fail_flush = self.alias = self.bad_switch = False
        self.on_prepare = None
        self.starts = []

    def allocate(self, shape, dtype):
        a = np.empty(shape, dtype).view(Array)
        a.physical_address = BASE0 + len(self.slots)*(64 if self.alias else e.ARENA_BYTES)
        a.offset = 0
        a.bo = BO(self, a)
        self.slots.append(a.bo)
        return a

    def write(self, key, value):
        assert self.active is None
        if key != e.COMMAND:
            assert key in (e.BASE, e.SIZE)
            if key == e.BASE and self.bad_switch and value > BASE0:
                return
            self.reg[key] = value
            return
        assert value == 1 and self.reg[e.SIZE] == e.ARENA_BYTES
        slot = (self.reg[e.BASE]-BASE0)//e.ARENA_BYTES
        bo = self.slots[slot]
        assert bo.ready and not bo.freed and bo.result is None
        assert self.reg[e.START_COUNT] == self.reg[e.DONE_COUNT]
        self.active, bo.ready = bo, False
        self.starts.append(slot)
        self.reg[e.START_COUNT] = (self.reg[e.START_COUNT]+1) & 0xffffffff
        self.reg[e.STATUS] = e.BUSY

    def read(self, key):
        if self.active and key == e.STATUS and not self.hold:
            bo = self.active
            assert bo.data[:e.INPUT_BYTES].tobytes() == bo.packet
            bo.result = np.array([*scores(bo.packet[0]),18], dtype='<i4')
            self.reg[e.STATUS] = e.COMPLETED
            self.reg[e.DONE_COUNT] = (self.reg[e.DONE_COUNT]+1) & 0xffffffff
            self.active = None
        return self.reg[key]


def scores(i):
    return np.arange(19, dtype=np.int32) + i


class Prep:
    fn = True

    def __init__(self, board):
        self.board = board
        self.routes = {}

    def write(self, image, dst):
        b = self.board
        n = (image if isinstance(image,bytes) else image.getvalue())[0]
        assert dst.nbytes == e.INPUT_BYTES
        if b.active:
            assert not np.shares_memory(dst, b.active.data)
            if b.on_prepare:
                b.on_prepare()
        if n == 255:
            raise ValueError("synthetic decode failure")
        dst[:] = n


def fake_import(name, _):
    assert name == '_packed18'
    return SimpleNamespace(loader=SimpleNamespace(exec_module=lambda m: None))


def make(root, board, dual=True):
    fake = {"pynq": SimpleNamespace(allocate=board.allocate),
            "pyxrt": SimpleNamespace(xclBOSyncDirection=SimpleNamespace(
                XCL_BO_SYNC_BO_TO_DEVICE=0, XCL_BO_SYNC_BO_FROM_DEVICE=1))}
    packed = SimpleNamespace(PackedStem=lambda *args: Prep(board))
    with patch.dict(sys.modules, fake), patch.object(e, '_load_native', return_value=(None, None)), \
         patch.object(e.importlib.util,'spec_from_file_location',fake_import), \
         patch.object(e.importlib.util,'module_from_spec',return_value=packed):
        return e.Engine20(root, board, direct=True, dual=dual, pixel_lut=np.zeros((3,256),np.int8),
                          program_sha256=PLAN_HASH, params_sha256=hashlib.sha256(PARAMS).hexdigest())


@contextlib.contextmanager
def raises(kind, message):
    try:
        yield
    except kind as ex:
        assert message in str(ex), ex
    else:
        raise AssertionError("missing expected error: "+message)


def test_batches(root):
    for n in (1, 2, 3, 64, 128):
        b = Board()
        dev = make(root, b)
        assert b.boots == 2
        def try_concurrent():
            with raises(RuntimeError, 'Concurrent'):
                dev.predict(b'!')
            with raises(RuntimeError, 'active'):
                dev.close()
        b.on_prepare = try_concurrent
        images = [bytes([i]) if i%2 else io.BytesIO(bytes([i])) for i in range(n)]
        serial = [dev.predict(img)[0] for img in images]
        stage, d1 = dev.resident(images)
        dual, d2 = dev.resident_dual(images)
        assert d1 > 0 and d2 > 0
        for i in range(n):
            np.testing.assert_array_equal(serial[i], scores(i))
            for batch in (stage,dual):
                np.testing.assert_array_equal(batch[i][0], serial[i])
                assert batch[i][1]['latency_ms'] > 0
            assert dual[i][1]['slot'] == i%2 and dual[i][1]['copy_ms'] == 0
        assert b.starts == [0]*(2*n) + [i%2 for i in range(n)]
        assert b.hidden == n-1 and b.flushes == b.reads == 3*n
        # Continue from either slot; one START for a single image.
        np.testing.assert_array_equal(dev.predict(b'c')[0],scores(99))
        assert b.starts[-1] == (n-1)%2
        with raises(TypeError,'Each input'):
            dev.resident_dual([b'1',None])
        assert b.reads == 3*n+1
        dev.close()
        dev.close()
        assert all(x.freed for x in b.slots)
    b = Board()
    dev = make(root,b,dual=False)
    assert b.boots == 1
    with raises(RuntimeError,'dual=True'):
        dev.resident_dual([b'a'])
    assert len(dev.resident([b'a',b'b'])[0]) == 2
    dev.close()


def test_faults(root):
    for mode in ('decode', 'flush', 'switch'):
        b = Board()
        dev = make(root, b)
        if mode == 'decode':
            with raises(ValueError, 'decode'):
                dev.resident_dual([b'a',bytes([255])])
        else:
            b.fail_flush = mode == 'flush'
            b.bad_switch = mode == 'switch'
            with raises(OSError if b.fail_flush else RuntimeError, mode):
                dev.resident_dual([b'a',b'b'])
        assert dev.poisoned and b.active is None and b.reads == 1 and len(b.starts) == 1
        dev.close()
    b = Board()
    b.alias = True
    try:
        make(root, b)
    except RuntimeError as exc:
        assert "overlapping" in str(exc)
        exc.engine20.close()
    else:
        raise AssertionError("overlapping physical allocations accepted")
    assert not b.boots and all(x.freed for x in b.slots)
    b = Board()
    dev = make(root, b)
    b.hold = True
    dev.timeout = 1e-6
    with raises(TimeoutError, 'timeout'):
        dev.resident_dual([b'a', b'b'])
    with raises(RuntimeError, 'busy'):
        dev.close()
    assert dev in e._PINNED and not any(x.freed for x in b.slots)
    b.hold = False
    dev.close()
    assert all(x.freed for x in b.slots)


def test_evidence(root):
    # Exercise the exact board reporting path, with fake inputs and MMIO.
    def dump(path, obj):
        path.write_text(json.dumps(obj, allow_nan=False), encoding='utf8')
    import run20
    def reader(_,row):
        return io.BytesIO(bytes([int(row["label"])]))
    b = Board()
    dev = make(root,b)
    pair = [(dict(path=str(i),source_path=str(i),label=i,class_name=str(i)), scores(i)) for i in range(8)]
    # Synthetic clock readings are not throughput measurements.
    with contextlib.redirect_stdout(io.StringIO()):
        summary = run20.evaluate(dev,None,pair,[7,3,1,6],root,125.0,'stream',17,read_image=reader)
    dev.close()
    summary.update(direct=True,restored=True)
    dump(root/'summary.json',summary)
    assert audit(root)['passed']
    path = root/'dual.json'
    data = json.loads(path.read_bytes())
    data['frames'][1]['scores'][3] += 1
    dump(path,data)
    with raises(ValueError,'dual mismatch'):
        audit(root)


if __name__ == '__main__':
    if not __debug__:
        raise RuntimeError("Run without -O")
    with tempfile.TemporaryDirectory() as scratch:
        root = Path(scratch)
        model(root)
        for plan,data in [(PLAN_HASH,"0"*64), ("1"*64,hashlib.sha256(PARAMS).hexdigest())]:
            try:
                e.read_pacb(root,program_sha256=plan,params_sha256=data)
            except ValueError:
                continue
            raise AssertionError("incompatible digest accepted")
        test_batches(root)
        test_faults(root)
        test_evidence(root)
        assert not e._PINNED
    print('PASS synthetic only: serial/staged/dual, 1/2/3/64/128 frames, exclusive access, '
          'cache sync, all scores, fail-closed handling and audit negative test')
