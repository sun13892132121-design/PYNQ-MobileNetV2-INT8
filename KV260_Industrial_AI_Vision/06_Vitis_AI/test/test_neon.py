"""对独立输入核验执行合成 BMP、定点、摘要和计时负例。"""
from pathlib import Path
import sys
import unittest
import hashlib
import io
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'tools'))
import check_neon as n
import numpy as np
from PIL import Image


class Front(unittest.TestCase):
    def test_fixed_points(self):
        d,v=n.luts()
        self.assertEqual(d.dtype,np.int8)
        self.assertEqual(d.shape,(256,3))
        self.assertEqual(v.shape,(256,4))
        self.assertTrue((v[:,3]==0).all())
        self.assertEqual([d[i].tolist() for i in (0,133,255)],
                         [[-68,-65,-58],[5,9,16],[72,78,84]])
        self.assertEqual([v[i].tolist() for i in (0,133,255)],
                         [[-102,-98,-87,0],[8,14,25,0],[108,117,127,0]])
        expected=n.read(n.OUT)['replay']['lut_sha256']
        self.assertEqual(hashlib.sha256(d).hexdigest(),expected['dpu'])
        self.assertEqual(hashlib.sha256(v).hexdigest(),expected['v21'])

    def test_flat_boundaries(self):
        for w,h in ((1,1),(17,3),(387,123),(511,259)):
            with self.subTest(w=w,h=h):
                data=io.BytesIO()
                Image.new('L',(w,h),133).save(data,'BMP')
                raw=data.getvalue()
                outputs=n.frame(raw,[w,h,len(raw)],n.luts())
                d=outputs['dpu']
                v=outputs['v21']
                self.assertEqual(d.nbytes,196608)
                self.assertEqual(v.nbytes,264196)
                self.assertTrue((d==[5,9,16]).all())
                self.assertTrue((v[1:,1:]==[8,14,25,0]).all())
                self.assertFalse(v[0].any())
                self.assertFalse(v[:,0].any())
                with self.assertRaises(ValueError):
                    n.frame(raw,[w+1,h,len(raw)],n.luts())

    def test_timing_tamper(self):
        m=n.read(n.RUN/'summary.json')
        rows=n.read_rows(n.RUN/'timing.csv')
        sizes=[[int(r[k]) for k in ('width','height','bytes')] for r in rows[:1760]]
        actual=n.block(m,rows,sizes)
        self.assertEqual(actual['all']['dpu']['faster_in_both_runs'],1760)
        self.assertEqual(len(actual['all']['v21']['regressions']),8)
        self.assertTrue(all(r['size'][0]>384 for r in actual['all']['v21']['regressions']))
        for value in ['nan','-1','987954.123']:
            with self.subTest(value=value), self.assertRaises(ValueError):
                n.block(m,[dict(rows[0],dpu_new_ms=value)]+rows[1:],sizes)

    def test_compiled_metadata(self):
        m=n.read(n.RUN/'summary.json')
        n.check_lib(m)
        with self.assertRaises(ValueError):
            n.check_lib(dict(m,tag_hash='0'*64))


if __name__=='__main__':
    unittest.main(verbosity=2)

