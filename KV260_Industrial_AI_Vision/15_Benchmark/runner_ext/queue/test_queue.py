"""离线复核队列，使用板测小样本副本做负测试。不访问设备，不改动原始档案。"""
import unittest
import copy
import audit_queue as q


class QueueAudit(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.base=q.BENCH/'s2_sm'
        cls.s=q.read(cls.base/'summary.json')
        cls.recs={r['mode']:r for r in cls.s['passes']}
        cls.frames={k:q.read_rows(cls.base/(k+'_1/frames.csv')) for k in cls.recs}

    def test_profile(self):
        self.assertEqual(q.profile('z1d2'),(False,1,False,2))
        self.assertEqual(q.profile('h2a16'),(True,2,True,16))
        for key in ('h1a1','z2d17','q1d8','z3a4','h2a十二','h2a12x'):
            with self.assertRaises(ValueError):
                q.profile(key)

    def test_occupancy(self):
        self.assertEqual(q.active([(1,7),(2,5),(3,4),(7,8)],0,10,3),[3,4,2,1])
        with self.assertRaises(ValueError):
            q.active([(0,2),(1,3)],0,3,1)
        with self.assertRaises(ValueError):
            q.active([(2,4)],0,3,1)

    def inspect(self,mode,changes=None):
        item=self.recs[mode]
        frames=self.frames[mode]
        if changes:
            frames=[*frames]
            for i,values in changes:
                frames[i]={**frames[i],**values}
        return q.timeseries(frames,mode,item['start_ns'],item['end_ns'])

    def test_all_real_callbacks(self):
        for mode in self.recs:
            data=self.inspect(mode)
            self.assertEqual(sum(data['period_ns'].values()),data['wall_ns'])
            self.assertEqual(sum(data['occupied_ns']),data['wall_ns'])
            self.assertEqual(sum(data['in_flight_ns']),data['wall_ns'])
            self.assertEqual(sum(data['worker_counts']),self.s['count'])
            self.assertEqual(sum(data['claim_histogram']),self.s['count'])

    def test_reject_reordering(self):
        for key,value in (('retired',2),('lead',11),('worker',2),('slot',12),
                          ('claim_ns',1),('ready_ns',1),('released_ns',1),('max_lead',16),
                          ('ordered_hold_ms',1e9),('gap_ms',0),('dispatch_ms',-1)):
            with self.assertRaises(ValueError):
                self.inspect('h2a12',[(2,{key:value})])

    def test_crc_source(self):
        ref=q.direct_reference()
        order=q.random.Random(26021).sample(range(1760),64)
        geometry=q.sizes(ref[1],ref[2])
        crc=q.audit_crc(self.base,self.s['crc'],order,ref[2],geometry)
        self.assertEqual(len(crc),len(order))
        order.reverse()
        with self.assertRaises(ValueError):
            q.audit_crc(self.base,self.s['crc'],order,ref[2],geometry)

    def test_source_digest(self):
        ref=q.direct_reference()
        q.audit_model(self.s,ref)
        for bad in ('source_sha256','driver_sha256','ref_sha256','zip_sha256'):
            with self.assertRaises(ValueError):
                q.audit_model({**self.s,bad:'0'*64},ref)
        altered=copy.deepcopy(self.s)
        altered['model']['input_fix']=4
        with self.assertRaises(ValueError):
            q.audit_model(altered,ref)

    def test_pooled_all_trials(self):
        files=list(q.AUDIT.glob('s2*.json'))
        self.assertTrue(files)
        for path in files:
            study=q.read(path)
            self.assertEqual(study['scores'],study['images']*study['trials']*len(study['pooled'])*19)
            for mode,v in study['pooled'].items():
                self.assertAlmostEqual(sum(v['period_ms'].values()),1000./v['fps'])
                self.assertAlmostEqual(v['occupancy']['in_flight']['mean'],
                                       v['stages']['response_ms']['mean']*v['fps']/1000.)
                self.assertAlmostEqual(v['stages']['ready_wait_ms']['mean'],
                                       sum(v['stages'][k]['mean'] for k in
                                           ('prep_to_ready_ms','ordered_hold_ms','dispatch_ms')))
                self.assertLess(v['lead_max'],q.profile(mode)[-1])


if __name__=='__main__':
    unittest.main(verbosity=2)
