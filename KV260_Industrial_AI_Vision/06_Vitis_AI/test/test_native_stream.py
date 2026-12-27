"""复核 s1 对错误事件、越界、乱序和并列输出的处理。"""
from pathlib import Path
import sys
import unittest
import struct
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'tools'))
import check_native_stream as s
from native_geometry import bmp


def row(a,d,e,prev):
    marks=(a,a+1,a+2,d,e,e+10,e+11,e+14,e+15)
    result=dict(zip(s.ANCHORS,marks))
    result.update({k:(y-x)/1e6 for k,x,y in zip(s.TIMES,marks,marks[1:])})
    result.update(response_ms=(e+14-a)/1e6,gap_ms=(e+14-prev)/1e6)
    result.update({k:t/1e6 for k,t in zip(s.NATIVE,(1,1,4,1,1,1))})
    return result


class NativeStream(unittest.TestCase):
    def test_packed_geometry(self):
        header=struct.pack('<2sIII',b'BM',54+16,0,54)
        info=struct.pack('<IiiHHI',40,5,-2,1,8,0)
        valid=header+info+b'\0'*(70-len(header)-len(info))
        self.assertEqual(bmp(valid),[5,2,70])
        for invalid in (valid[:12],valid[:-1],valid+b'\0',b'ZZ'+valid[2:],
                        valid[:28]+b'\x18'+valid[29:]):
            with self.assertRaises(ValueError):
                bmp(invalid)

    def test_published_before_return(self):
        a=row(1,5,6,0)
        marks,bounds=s.trace(a,0)
        self.assertEqual(marks,(1,2,3,5,6,16,17,20,21))
        self.assertEqual(bounds,(8,9,5))
        for changes in ({'gap_ms':22e-6},{'callback_exit_ns':19},{'response_ms':20e-6},
                        {'call_end_ns':11},{'sync_out_ms':1},{'read_ms':float('nan')}):
            with self.assertRaises(ValueError):
                s.trace({**a,**changes},0)
        with self.assertRaises(ValueError):
            s.timeline([a],'sync',0,20)

    def test_ordered_consumer(self):
        # 偶数槽中第一张准备慢于第二张，两个生产者可以并发，结果还须按输入顺序交付。
        a=row(1,17,18,0)
        b=row(3,8,35,32)
        out=s.timeline([a,b],'two',0,55)
        self.assertEqual(out['front_finished_early'],1)
        self.assertEqual(out['producer_overlap_ns'],5)
        self.assertEqual(out['dispatch_ns'],2)
        self.assertEqual(out['after_last_ns'],6)
        self.assertEqual(out['occupancy_ns'],[7,19,29,0])
        for mode in ('sync','one'):
            with self.assertRaises(ValueError):
                s.timeline([a,b],mode,0,55)
        with self.assertRaises(ValueError):
            s.timeline([a,row(18,26,32,32)],'two',0,55)
        with self.assertRaises(ValueError):
            s.timeline([a,b,row(32,40,51,49)],'two',0,70)

    def test_data_starvation(self):
        a=row(1,5,6,0)
        b=row(6,30,34,20)
        out=s.timeline([a,b],'one',0,50)
        self.assertEqual(out['not_ready_pairs'],1)
        self.assertEqual(out['not_ready_ns'],9)
        self.assertEqual(out['dispatch_ns'],4)
        self.assertEqual(out['vart_lo_ns'],5)
        self.assertEqual(out['vart_hi_ns'],5)
        with self.assertRaises(ValueError):
            s.timeline([a,b],'sync',0,50)

    def test_prediction_exact(self):
        ref=[dict(path='a',label='0')]
        row0=dict(index=0,prediction=0,confidence=1/19,**ref[0])
        row0.update({'score_'+str(k):0 for k in range(19)})
        expected=s.np.zeros((1,19),dtype=s.np.int8)
        info=dict(images=1,correct=1,exact=19,confidence_max_abs=1e-8)
        r=s.confirm_scores([row0],[0],ref,expected,info)
        self.assertEqual(r['ties'],1)
        for bad in ({'score_0':256},{'prediction':18},{'confidence':0.1},{'path':'b'},{'label':'1'}):
            with self.assertRaises(ValueError):
                s.confirm_scores([{**row0,**bad}],[0],ref,expected,info)

    def test_archived_repeats(self):
        ev=s.read(s.REPORT/'native_stream_audit.json')
        self.assertEqual(s.sha(s.GEOMETRY),s.GEOMETRY_SHA)
        for group,(n,trials,seed) in s.RUNS.items():
            study=ev[group]
            self.assertEqual(study['seed'],seed)
            self.assertEqual(sum(p['checked'] for p in study['passes']),n*trials*3*19)
            for mode in s.MODES:
                rec=study['modes'][mode]
                self.assertAlmostEqual(sum(rec['period_ms'].values())*rec['wall_fps'],1000.)
                self.assertAlmostEqual(rec['slots_busy'],rec['wall_fps']*rec['stages']['response_ms']['mean']/1000)
        f=ev['ns_full1']['modes']
        self.assertEqual(f['one']['gaps_above_10ms']['common'],f['two']['gaps_above_10ms']['common'])
        self.assertEqual(len(f['one']['gaps_above_10ms']['common']),15)


if __name__=='__main__':
    unittest.main(verbosity=2)
