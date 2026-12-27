"""用逐图枚举核对 S7 顺序敏感性和相邻位置统计。"""
import unittest
import json
from statistics import median
from xml.etree import ElementTree
import numpy as np
import order_study as o
import study as s


class Tests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        groups=s.read(s.HERE/'audit/study.json')['groups']
        cls.meta,cls.rows=s.summarize(['s7_full'+str(i) for i in groups],*s.reference())
        cls.q=o.compute(cls.meta,cls.rows)
        cls.x=np.asarray([[sum(t[:6]) for t in r[7:9]] for r in cls.rows]).reshape(-1,o.N,2)
        cls.ids=np.asarray([r[3] for r in cls.rows]).reshape(-1,o.N)
        large=np.asarray([r[6]>o.THRESHOLD for r in cls.rows]).reshape(-1,o.N)
        cls.gaps=o.signed_separation(large)

    def test_boundary(self):
        g=o.signed_separation(np.array([[0,0,1,0,1,0],[0]*6,[0,0,0,0,0,1]],dtype=bool))
        self.assertEqual(g.tolist(),[[-2,-1,0,1,0,1],[o.FAR]*6,[-5,-4,-3,-2,-1,0]])
        for p in [np.ones(5,dtype=bool), np.ones((2,5))]:
            with self.assertRaises(ValueError):
                o.signed_separation(p)
        bad=self.ids.copy()
        bad[0,0]=bad[0,1]
        with self.assertRaises(ValueError):
            o.matched_baseline(self.x,bad,self.gaps,8)
        bad=self.ids.copy()
        i=np.flatnonzero(self.gaps[0]==0)[0]
        j=np.flatnonzero(self.gaps[0]!=0)[0]
        bad[0,i],bad[0,j]=bad[0,j],bad[0,i]
        with self.assertRaises(ValueError):
            o.matched_baseline(self.x,bad,self.gaps,8)

    def test_nearest(self):
        for distances in self.gaps:
            large=list(map(int,np.flatnonzero(distances==0)))
            slow=[i-min(large,key=lambda j:abs(i-j)) for i in range(len(distances))]
            self.assertEqual(distances.tolist(),slow)

    def test_omit(self):
        kept=[]
        for item in self.q['ordering']:
            if not item['block'].startswith('skip_'):continue
            use=[int(i)-1 for i in item['selected'].split()]
            x=self.x[use].reshape(-1,2)
            kept.append((x>o.CAP).sum(axis=0))
            self.assertEqual(item['a_n'],len(self.rows)-o.N)
        self.assertEqual(len(kept),self.q['trials'])
        self.assertTrue(np.array_equal(np.sum(kept,axis=0),(len(kept)-1)*np.sum(self.x>o.CAP,axis=(0,1))))

    def test_recover(self):
        for radius in o.RADII:
            lookup={}
            for i,j in zip(*np.where(abs(self.gaps)>radius)):
                lookup.setdefault(self.ids[i,j],[]).append((i,*self.x[i,j]))
            for group in (-1,1,2):
                if radius<abs(group):continue
                samples=[]
                result=o.lookup(self.q,f'{group:+d}',radius)
                for i,j in zip(*np.where(self.gaps==group)):
                    image=self.ids[i,j]
                    if image not in lookup:continue
                    self.assertNotIn(i,[k[0] for k in lookup[image]])
                    samples.append([(self.x[i,j,c]-median([k[c+1] for k in lookup[image]]))/1000 for c in range(2)])
                self.assertEqual(result['matched'],len(samples))
                for j,label in enumerate(('a','b')):
                    self.assertAlmostEqual(median([v[j] for v in samples]),result[label+'_diff_med_us'],7)

    def test_output(self):
        self.assertEqual(self.q,s.read(s.HERE/'audit/stability.json'))
        svg=o.svg(self.q)
        self.assertNotIn('<script',svg)
        self.assertEqual(ElementTree.fromstring(svg).get('viewBox'),'0 0 1020 641')
        self.assertEqual(svg.strip(),(s.HERE/'nearby.svg').read_text(encoding='utf8').strip())


if __name__=='__main__':
    unittest.main()
