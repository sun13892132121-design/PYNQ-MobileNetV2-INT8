"""六种单图输入的离线核验。原始图由 input_mix.py --zip 单独检查。"""
import csv
import json
import unittest
from unittest.mock import patch
import numpy as np
import input_mix as m


class Tests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.meta,cls.raw=m.process(None)
        cls.dim=np.asarray(cls.raw['dim'])
        cls.groups=m.cohorts(cls.dim)

    def test_projection(self):
        for item in self.meta['routes'].values():
            all_rows=item['groups']['all']
            for mix,key in ((0.,'small'),(1.,'big'),(45/1760,'all')):
                for field,value in m.projected(item,mix).items():
                    g=item['groups'][key]
                    if field.startswith('late'):
                        value*=g['n']
                    self.assertAlmostEqual(value,g[field],places=9)
            with self.assertRaises(ValueError):m.projected(item,-.1)
            with self.assertRaises(ValueError):m.projected(item,1.01)
            with self.assertRaises(ValueError):m.projected(item,float('nan'))

    def test_big(self):
        self.assertTrue(np.array_equal(self.groups['big'],self.dim[:,2]>m.THRESHOLD))
        for k,n in [('common',1597),('small',1715),('big',45),('big2',17)]:
            self.assertEqual(int(self.groups[k].sum()),n)
        for name in self.meta['order']:
            ticks=np.asarray(self.raw['measured_ticks'][name])
            stats=self.meta['routes'][name]
            for key,mask in self.groups.items():
                sample=ticks[mask]
                report=stats['groups'][key]
                self.assertEqual(len(sample),report['n'])
                self.assertEqual(int(sum(sample[:,5]>stats['budget']*m.UNIT)),report['late'])
                self.assertEqual(int(sum(sample[:,1]>stats['budget']*m.UNIT)),report['late_total'])
        dummy=np.array([[400,500,220000],[456,482,220001],[500,1000,500000],[500,1001,500001]])
        self.assertEqual(list(m.cohorts(dummy)['big']),[False,True,True,True])
        self.assertEqual(list(m.cohorts(dummy)['big2']),[False,False,False,True])

    def test_exact_pair(self):
        for before,after in m.PAIRS:
            old,new=[np.load(m.SOURCES/k/'logits.npy',allow_pickle=False) for k in (before,after)]
            self.assertEqual(old.shape,(1,m.N,19))
            self.assertEqual(old.tobytes(),new.tobytes())
            arr=[]
            for tag in (before,after):
                with (m.SOURCES/tag/'results.csv').open(encoding='utf-8-sig') as f:
                    arr.append([float(row['e2e_ms']) for row in csv.DictReader(f)])
            saved=[r for r in self.meta['paired'] if r['before']==before]
            self.assertEqual(len(saved),len(self.groups))
            for row in saved:
                mask=self.groups[row['group']]
                d=[round(3.e6*(a-b)) for a,b,c in zip(*arr,mask) if c]
                self.assertEqual(sum(int(x>0) for x in d),row['latency_faster'])
                self.assertEqual(sum(int(x<0) for x in d),row['latency_slower'])
                self.assertEqual(sum(int(x==0) for x in d),row['latency_equal'])
                self.assertAlmostEqual(sum(d)/(m.UNIT*len(d)),row['latency_mean'],places=9)
                self.assertAlmostEqual(float(np.median(d))/m.UNIT,row['latency_median'],places=9)

    def test_source(self):
        ref,geom=m.reference()
        original=m.FILES['d16n_full']
        with patch.dict(m.FILES,{'d16n_full':original[:-1]+('0'*64,)}):
            with self.assertRaises(ValueError):m.load('d16n_full',ref)
        with patch.dict(m.RTL,{'d16n_full':'native'}):
            with self.assertRaises(ValueError):m.load('d16n_full',ref)
        with patch.dict(m.DPU,{'dpu_neon_full':'direct'}):
            with self.assertRaises(ValueError):m.load('dpu_neon_full',ref)
        dims=self.dim.copy()
        dims[0,-1]+=4
        with self.assertRaises(ValueError):m.dimensions(ref,dims,None)

    def test_archive(self):
        script=(m.HERE/'input_mix.html').read_text(encoding='utf-8')
        source=json.loads(script.split('id="input">',1)[1].split('</script>',1)[0])
        self.assertEqual(source,{**self.meta,**self.raw})
        self.assertNotIn('test/',script)
        self.assertNotIn('http:',script)
        self.assertNotIn('https:',script)
        cols=0
        for text in m.article(self.meta,self.raw).splitlines():
            if text.startswith('|'):
                if not cols:cols=text.count('|')
                self.assertEqual(text.count('|'),cols)
            else:cols=0


if __name__=='__main__':
    unittest.main()
