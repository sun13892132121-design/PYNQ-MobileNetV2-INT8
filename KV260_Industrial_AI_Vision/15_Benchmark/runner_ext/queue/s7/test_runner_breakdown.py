"""S7 主机调用与多个时间口径的离线测试，不执行任何硬件访问。"""
import csv
import unittest
import numpy as np
import runner_breakdown as m
import study as s


class Tests(unittest.TestCase):
    def test_nanoseconds(self):
        self.assertEqual(m.exact('0.000001'),1)
        self.assertEqual(m.exact('1.234567'),1234567)
        self.assertEqual(m.exact('2e-6'),2)
        for v in ['a','-1','NaN','Inf','2.9999999','0.00000001']:
            with self.subTest(value=v),self.assertRaises(ValueError):
                m.exact(v)

    def test_boundary(self):
        a,b=m.PERIOD,m.GOAL
        values=np.array([[a,b],[a+1,b],[a,b+1],[a+1,b+1]],dtype='int64')
        flags=m.classify(values)
        self.assertEqual(flags,dict(n=4,host_gt4=2,late_gt8=2,both=1,host_only=1,response_only=1,neither=1))

    def test_input(self):
        path=s.SOURCES/'s7_full1/dynamic_250_1/frames.csv'
        with path.open(encoding='utf-8-sig') as f:
            row=next(csv.DictReader(f))
        data=m.unpack(row,0)
        self.assertEqual(sum(data[:7]),data[-2])
        for k in list(m.KEYS)+['host_call','origin_to_callback']:
            with self.subTest(k=k),self.assertRaises(ValueError):
                m.unpack(dict(row,**{k+'_ms':'888'}),0)
        for key in ('end_ns','origin_ns','call_start_ns','call_end_ns','index'):
            with self.subTest(k=key),self.assertRaises(ValueError):
                m.unpack(dict(row,**{key:str(int(row[key])+1)}),0)

    def test_all(self):
        report,events=m.sources()
        for k,v in report['pooled'].items():
            self.assertEqual(v['totals']['n'],report['trials']*1760)
            self.assertEqual(sum(r['mode']==k and r['response_gt8'] for r in events),v['totals']['late_gt8'])
            self.assertAlmostEqual(sum(v['shares'][factor] for factor in ('copy_sync','other','submit_wait')),100,9)
            self.assertAlmostEqual(v['shares']['host_call'],100,9)
        self.assertEqual(report['input_bytes'],196608)
        self.assertEqual(report['output_bytes'],19)


if __name__=='__main__':
    unittest.main()
