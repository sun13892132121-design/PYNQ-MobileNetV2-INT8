"""独立验证时序边界，包含恶意时标、同槽提前使用和短记录回归。"""
import sys
import unittest
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'tools'))
import check_runner_ext as x


def row(start, d, e):
    # 电子时标以 ns 记录，各相减结果按源文件约定转成 ms。
    a,b,c,f = start,start+2,start+7,e+2
    stamps = a,b,c,d,e,f
    r = dict(zip(x.ANCHORS,stamps))
    r.update({key:(right-left)/1e6 for key,left,right in zip(x.PYTHON,stamps,stamps[1:])})
    r.update(response_ms=(f-a)/1e6,after_read_ms=(f-b)/1e6)
    r.update({key:dur/1e6 for key,dur in zip(x.NATIVE,[1,1,6,1,1,1])})
    return r


class RunnerAudit(unittest.TestCase):
    def test_geometry(self):
        # 穷举短整数区间所有可能的起点，对照分段几何法。允许预取起点早于上一帧提交。
        cases=0
        for a in range(-4,8):
            for b in range(a,11):
                for duration in range(1,8):
                    for left in range(5):
                        for right in range(left,10):
                            actual = [len(set(range(a,b)) & set(range(s,s+duration)))
                                      for s in range(left,right+1)]
                            self.assertEqual(x.overlap_bounds(a,b,left,right,duration),(min(actual),max(actual)))
                            cases+=1
        self.assertGreater(cases,30000)

    def test_bad_timer(self):
        r = row(0,10,26)
        marks,interval = x.trace(r)
        self.assertEqual(marks, (0,2,7,10,26,28))
        self.assertEqual(interval,(12,17,7))
        for changes in ({'submit_ms':1.},{'read_end_ns':8},{'post_ms':float('nan')}):
            with self.assertRaises(ValueError):
                x.trace({**r,**changes})

    def test_buffer_guard(self):
        a = row(0,10,26)
        b = row(10,30,46)
        c = row(30,50,66)
        valid = x.timing([a,b,c], 'prefetch', 70)
        self.assertEqual(valid['front_host_overlap_ns'],14)
        self.assertEqual(valid['intervals_ns'][3],0)
        self.assertGreater(valid['intervals_ns'][2],0)
        with self.assertRaises(ValueError):
            x.timing([a,b,c], 'view', 70)
        with self.assertRaises(ValueError):
            x.timing([a,b,row(27,50,66)], 'prefetch', 70)

    def test_repeated_board_data(self):
        doc = x.read(x.REPORT/'runner_ext_audit.json')
        self.assertEqual(len(doc['build']['matched_header_sha256']), 4)
        for job,total in (('ext_full1',200640),('ext_sm1',3648)):
            s=doc[job]
            self.assertEqual(sum(rec['checked'] for rec in s['passes']),total)
            self.assertEqual(sum(m['scores'] for m in s['modes'].values()),total)
            self.assertEqual(len({p['raw_sha256'] for p in s['passes']}),1)
            for name, m in s['modes'].items():
                self.assertAlmostEqual(1000/m['fps'],m['cycle_ms'])
                self.assertAlmostEqual(m['U14_mJ']*m['U14_fpj'],1000)
                self.assertAlmostEqual(sum(m['occupancy']),1)
                if name!='prefetch':
                    self.assertEqual(m['vart_overlap_pct_bounds'],[0,0])
                else:
                    lower,upper=m['vart_overlap_pct_bounds']
                    self.assertTrue(0<lower<upper<=m['overlap_pct'])
        raw = doc['reference']['raw_sha256']
        self.assertTrue(all(x['raw_sha256']==raw for x in doc['ext_full1']['passes']))


if __name__=='__main__':
    unittest.main(verbosity=2)
