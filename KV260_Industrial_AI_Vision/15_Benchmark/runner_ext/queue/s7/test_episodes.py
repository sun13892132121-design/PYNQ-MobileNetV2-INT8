"""S7 有序等待核对。覆盖端点、零超限、伪造时间、非因果窗口与顺序等待。"""
import unittest
import csv
from dataclasses import replace
import episodes as ep
import study as s


class Cases(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.meta,cls.values=s.summarize(['s7_full1'],*s.reference())
        cls.first=cls.meta['series'][0]
        cls.part=cls.values[:1760]
        cls.rows=ep.run(cls.first,cls.part,'dynamic')
        cls.compared=ep.run(cls.first,cls.part,'reuse')
        with (s.HERE/cls.first['stats']['dynamic']['table']).open(encoding='utf-8-sig') as f:
            cls.raw=list(csv.DictReader(f))

    def test_flags(self):
        self.assertEqual(ep.spans([]),[])
        self.assertEqual(ep.spans([False]*17),[])
        self.assertEqual(ep.spans([True]),[(0,1)])
        self.assertEqual(ep.spans([True,False,True,True,False,True]),[(0,1),(2,4),(5,6)])
        self.assertFalse(replace(self.rows[0],received=self.rows[0].origin+ep.BUDGET).late)
        self.assertTrue(replace(self.rows[0],received=self.rows[0].origin+ep.BUDGET+1).late)

    def test_late(self):
        x,y=ep.split(self.rows,self.compared,self.first,'dynamic')
        self.assertEqual([(r['first'],r['last'],r['anchors']) for r in x],[(779,781,2),(1093,1097,1)])
        self.assertEqual([r['held_covers'] for r in x],[1,4])
        self.assertEqual([r['peer_late'] for r in x],[0,0])
        self.assertEqual(sum(q['context']=='within' for q in y),8)
        self.assertEqual(ep.split(self.compared,self.rows,self.first,'reuse'),([],[]))
        self.assertEqual(ep.walk(self.rows,1096),list(range(1093,1098)))

    def test_critical_order(self):
        for i,f in enumerate(self.rows):
            self.assertEqual(sum(f.span),f.latency)
            if f.span[4]:
                self.assertEqual(f.parent,i)
                self.assertEqual(self.rows[i-1].released-f.origin,f.span[4]+sum(f.span[:4]))
            elif f.span[0]:
                self.assertEqual(f.parent,f.gate_parent)
            else:
                self.assertEqual(f.anchor,f.pos)
        altered=self.rows.copy()
        altered[1094]=replace(altered[1094],parent=1095)
        with self.assertRaises(ValueError):
            ep.walk(altered,1096)

    def test_invalid(self):
        i=1094
        r=self.raw[i]
        self.assertGreater(int(r['window_ns']),int(r['origin_ns']))
        self.assertGreater(float(r['ordered_hold_ms']),0)
        for name in ('window_ns','epoch_ns','permit_ns','origin_ns','index','max_lead',
                     'ready_ns','call_start_ns','call_end_ns','end_ns','released_ns',
                     'kernel_end_ns','offer_ns','payload_bytes'):
            with self.subTest(k=name),self.assertRaises(ValueError):
                ep.frame(dict(r,**{name:str(int(r[name])+1)}),self.rows[:i],self.part[i],'dynamic')
        for name in ('source_backlog_ms','ordered_hold_ms','dispatch_ms','downstream_ms','origin_to_callback_ms'):
            with self.subTest(k=name),self.assertRaises(ValueError):
                ep.frame(dict(r,**{name:str(float(r[name])+.000001)}),self.rows[:i],self.part[i],'dynamic')
        with self.assertRaises(ValueError):
            ep.split(self.rows,self.compared[::-1],self.first,'dynamic')

    def test_endpoints(self):
        # 专门检查序列最后一张超限时没有下一张，首张超限时也没有上一张。
        sequence=self.compared.copy()
        for i in (0,len(sequence)-1):
            sequence[i]=replace(sequence[i],received=sequence[i].origin+ep.BUDGET+1)
        x,_=ep.split(sequence,self.compared,self.first,'reuse')
        self.assertEqual(len(x),2)
        self.assertIsNone(x[0]['prior_us'])
        self.assertIsNone(x[1]['next_us'])
        self.assertIsNone(x[1]['elapsed_to_next_us'])


if __name__=='__main__':
    unittest.main()
