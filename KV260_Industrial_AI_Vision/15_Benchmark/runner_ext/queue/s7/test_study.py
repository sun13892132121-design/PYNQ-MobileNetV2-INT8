"""对照和调度时标的故障测试。仅读取已返回的短测，不调用 FPGA。"""
import csv
import random
import unittest
import study as s


class Tests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.ref,cls.geom=s.reference()
        cls.raw,cls.proof=s.load_run('s7_sm',cls.ref,cls.geom)
        cls.state,cls.detail=s.summarize(['s7_sm'],cls.ref,cls.geom)

    def test_limit(self):
        target=s.EIGHT
        stats=s.buckets([target,target+1,target,target+1],[target,target,target+1,target+1])
        self.assertEqual(set(stats),{'recovered','both_inside','new_late','both_late'})
        self.assertEqual(list(stats.values()),[1,1,1,1])
        with self.assertRaises(ValueError):
            s.buckets([0,0],[0])

    def test_reuse(self):
        with self.assertRaises(ValueError):
            s.summarize(['s7_sm','s7_sm'],self.ref,self.geom)
        case,tables=self.raw[0]
        self.assertEqual(len(tables['reuse']),64)
        self.assertEqual(len(tables['dynamic']),64)
        self.assertEqual(self.state['summary']['total']['stats']['reuse']['large']['n'],2)
        self.assertEqual(case['paired']['full']['counts'],
                         self.proof['pairs']['reuse_to_dynamic_250']['budgets']['8'])
        with self.assertRaises(ValueError):
            s.paired(tables['reuse'],tables['dynamic'][::-1])

    def test_large(self):
        case,tables=self.raw[0]
        for mode in s.PLANS:
            for i,row in enumerate(tables[mode]):
                if row.length>220000:
                    self.assertLessEqual(row.offer_to_first,row.offer_to_zero)
                    self.assertGreaterEqual(row.elapsed,max(row.stages))
                else:
                    self.assertFalse(row.zero_changed)
                self.assertEqual(sum(row.stages),row.elapsed)
                self.assertEqual(row.receipt-row.arrival,row.elapsed)
                q=s.decode(self.detail[i])
                self.assertEqual(row.elapsed/1.e6,q[mode+'_ms'])

    def test_mutation(self):
        plan='dynamic'
        csvfile=s.SOURCES/'s7_sm'/(plan+'_250_1')/'frames.csv'
        with csvfile.open(encoding='utf-8-sig') as f:
            rows=list(csv.DictReader(f))
        idx=next(i for i,row in enumerate(rows) if int(row['parts'])==8)
        row=rows[idx]
        key=self.raw[0][1][plan][idx].image_id
        args=(key,self.geom[key],idx,plan,int(row['epoch_ns']),tuple(map(int,self.ref[3][key])))
        original=s.translate(row,*args)
        self.assertEqual(original.index,idx)
        for k,x in [('index',idx+1),('score_2',1000),('part0_claim_ns',int(row['offer_ns'])-1),
                    ('kernel_end_ns',int(row['ready_ns'])+1),('end_ns',int(row['end_ns'])+5),
                    ('origin_ns',int(row['origin_ns'])-1),('part3_end_ns',int(row['end_ns'])+1),
                    ('origin_to_callback_ms','0.00'),('arrival_ns',int(row['arrival_ns'])-3)]:
            with self.subTest(col=k),self.assertRaises(ValueError):
                s.translate(dict(row,**{k:str(x)}),*args)

    def test_offline(self):
        doc=s.render(self.state,self.detail,save=False)
        self.assertNotIn('@@INPUT@@',doc)
        self.assertNotIn('http://',doc)
        self.assertNotIn('https://',doc)
        self.assertNotIn(self.ref[2][self.detail[0][3]]['path'],doc)
        self.assertEqual(s.flatten(self.state)[0]['plan'],'reuse')


if __name__=='__main__':
    unittest.main()
