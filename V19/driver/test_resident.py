"""No board. Exercise look-ahead, fence checks, ordering and exceptional drain via a simulated MMIO stub."""
import io,threading
import numpy as np
import engine19 as e
class Buffer(np.ndarray):
    def sync(self,direction,size,offset):
        assert not self.hw.busy
        assert (direction,size,offset) in [(0,(e.INPUT_BYTES+63)&~63,0),(1,128,0x41000)]
    def freebuffer(self): self.released=True
class Board:
    def __init__(self,a):
        self.a=a
        self.reg={e.VERSION:e.HW_ID,e.BASE:0x100000,e.SIZE:e.ARENA_BYTES,e.STATUS:0,
                  e.START_COUNT:0,e.DONE_COUNT:0,e.FAULT:0}
        self.reg.update({o:1 for o in e.COUNTERS.values()})
        self.busy=False
    def write(self,k,v):
        assert not self.busy
        if k==e.COMMAND:
            assert v==1
            self.reg[e.START_COUNT]+=1
            self.first=int(self.a[0])
            self.busy=True
            self.reg[e.STATUS]=e.BUSY
        else:self.reg[k]=v
    def read(self,k):
        if self.busy and k==e.STATUS:
            assert np.all(self.a[:e.INPUT_BYTES]==self.first)
            result=np.frombuffer(self.a,dtype='<i4',count=20,offset=0x41000)
            result[:19]=np.arange(19)+self.first
            result[19]=18
            self.reg[e.DONE_COUNT]+=1
            self.reg[e.STATUS]=e.COMPLETED
            self.busy=False
        return self.reg[k]
class Prep:
    def __init__(self,board):self.hw=board;self.busy=0
    def write(self,blob,a):
        n=blob.getvalue()[0]
        if self.hw.busy:
            self.busy+=1
            assert not np.shares_memory(a,self.hw.a)
        if n==255:raise ValueError('intentional decoder failure')
        a[:e.INPUT_BYTES]=n
def make():
    dev=e.Engine19.__new__(e.Engine19)
    dev._arena=a=np.zeros(e.ARENA_BYTES,np.uint8).view(Buffer)
    a.bo=a
    dev.mmio=a.hw=Board(a)
    dev._to=0;dev._from=1;dev._out=0x41000;dev.timeout=3.
    dev.closed=dev.poisoned=False
    dev._base=0x100000;dev._sequence=0
    dev.expected={'packets':1,'read_words':1,'write_words':1}
    dev._direct=Prep(a.hw)
    dev._lock=threading.Lock()
    return dev
def test():
    if not __debug__:
        raise RuntimeError("Run the test with Python assertions enabled")
    dev=make()
    try:dev.resident([io.BytesIO(b'a'),None])
    except TypeError:pass
    else:raise AssertionError
    assert dev.mmio.reg[e.START_COUNT]==0 and not dev.poisoned
    dev.close()
    for n in (1,2,64,128):
        dev=make()
        images=[io.BytesIO(bytes([i])) for i in range(n)]
        seq=[dev.predict(b)[0] for b in images]
        obs,duration=dev.resident(images)
        assert duration>0 and dev._direct.busy==n-1 and len(obs)==n
        for i,(s,d) in enumerate(obs):
            np.testing.assert_array_equal(s,seq[i])
            assert d['frame']==n+i+1 and d['latency_ms']>0
        dev.close()
        assert dev.mmio.a.released and dev.mmio.read(e.SIZE)==0
    dev=make()
    try:dev.resident([io.BytesIO(b'a'),io.BytesIO(bytes([255]))])
    except ValueError as error:assert str(error)=='intentional decoder failure'
    else:raise AssertionError
    assert dev.poisoned and not dev.mmio.busy and dev.mmio.reg[e.DONE_COUNT]==1
    dev.close()
    print("PASS mock MMIO, 1/2/64/128 frames, protected memory, order and decoder-failure drain")
if __name__=='__main__':test()
