"""单元测试使用构造的时标，独立验证协作行为和越界拒绝。"""
import unittest
import copy
import audit_s4 as audit


def simulated(rate=250,plan='assist',n=16):
    epoch=8000000
    before=epoch
    frames=[]
    for i in range(n):
        size=440001 if i%2==0 else 91078
        parts=2 if size<220000 else (2,2,3,4)[audit.BASES.index(plan)]
        lead=(size+219999)//220000
        source=epoch+(i*10**9//rate if rate else 0)
        gate=epoch if i<=lead else frames[i-1-lead]['released_ns']
        authorized=max(source,gate)
        claim=max(authorized,before)+40
        start=claim+20
        origin=source if rate else gate
        crc=start+100000
        offer=crc+10000
        lo=offer+1000
        hi=lo+320000
        pre=hi+1000*(parts-1)
        pub=pre+3050000
        release=pub+1000
        # 线程 j 相对最多迟 3 μs 开始，每个工作 320 μs。
        occupancy=(320000+1000*(parts-3))/1e6
        row=dict(worker=0,payload_bytes=size,claim_ns=claim,start_ns=start,crc_ns=crc,
           prepared_ns=pre,call_start_ns=pre+50,end_ns=pub,released_ns=release,origin_ns=origin,epoch_ns=epoch,
           primary_start_ns=lo,primary_end_ns=hi,offer_ns=offer,parts=parts,assisted=int(parts==4),
           distinct_workers=parts,parallel_peak=parts,arrival_ns=source,window_ns=gate,permit_ns=authorized,
           source_backlog_ms=max(0,gate-origin)/1e6,wake_ms=(claim-authorized)/1e6,claim_to_read_ms=(start-claim)/1e6,
           response_ms=(pub-start)/1e6,upstream_ms=(start-origin)/1e6,downstream_ms=(release-pub)/1e6,
           origin_to_callback_ms=(pub-origin)/1e6,origin_to_return_ms=(release-origin)/1e6,
           overlap_ms=occupancy,triple_ms=(occupancy-.002 if parts>=3 else 0),
           four_ms=(.317 if parts==4 else 0),stripe_busy_ms=(pre-lo)/1e6,stripe_work_ms=.32*parts)
        for j in (1,2,3):
            vals=(lo+1000*j-10,j,lo+j*1000,hi+j*1000) if j<parts else (0,-1,0,0)
            for k,v in zip(('claim_ns','worker','start_ns','end_ns'),vals):
                row[f'part{j}_{k}']=v
        frames.append(row)
        before=release
    return frames,rate,plan,epoch-10000,before+30000


class Schedule(unittest.TestCase):
    def test_modes(self):
        for hz in (0,125,250,280,300):
            for plan in audit.BASES:
                args=simulated(hz,plan)
                got=audit.concurrent(*args)
                self.assertEqual(got['parallel'],16)
                self.assertEqual(got['assisted'],8 if plan=='assist' else 0)
                self.assertEqual(sum(got['origin_busy_ns']),args[-1]-args[-2])
                self.assertEqual(got['parallel_peaks'][4],8 if plan=='assist' else 0)

    def test_bad_gate_or_epoch(self):
        rows,rate,plan,start,end=simulated()
        for k in ('arrival_ns','epoch_ns','origin_ns','window_ns','permit_ns','claim_ns','start_ns'):
            changed=copy.deepcopy(rows)
            changed[6][k]-=1
            with self.subTest(k=k),self.assertRaises(ValueError):
                audit.concurrent(changed,rate,plan,start,end)

    def test_helper_order(self):
        rows,rate,plan,start,end=simulated()
        for k,v in (('part2_worker',1),('part3_worker',4),('part3_claim_ns',0),('part1_claim_ns',10**11),
                    ('part2_start_ns',-1),('primary_end_ns',0),('part3_end_ns',10**12),
                    ('assisted',0),('parts',3),('parallel_peak',3),('offer_ns',0)):
            changed=copy.deepcopy(rows)
            changed[0][k]=v
            with self.subTest(k=k),self.assertRaises(ValueError):
                audit.concurrent(changed,rate,plan,start,end)

    def test_illegal_helper(self):
        rows,rate,plan,start,end=simulated()
        for k,v in (('part2_worker',2),('part1_worker',3),('part3_end_ns',76),('part3_claim_ns',42)):
            changed=copy.deepcopy(rows)
            changed[1][k]=v
            with self.subTest(k=k),self.assertRaises(ValueError):
                audit.concurrent(changed,rate,plan,start,end)

    def test_all_costs_charged(self):
        rows,rate,plan,start,end=simulated(0)
        for k in ('upstream_ms','source_backlog_ms','downstream_ms','wake_ms','claim_to_read_ms',
                  'response_ms','origin_to_return_ms','origin_to_callback_ms','overlap_ms','stripe_work_ms',
                  'stripe_busy_ms','triple_ms','four_ms'):
            changed=copy.deepcopy(rows)
            changed[8][k]+=0.001
            with self.subTest(k=k),self.assertRaises(ValueError):
                audit.concurrent(changed,rate,plan,start,end)

    def test_paired_order_and_budget(self):
        v=audit.np.array([5.,8.,10.,19.])
        w=audit.np.array([6.,9.,7.,12.])
        keys=('response_ms','front_ms','preprocess_ms','origin_to_callback_ms','upstream_ms','ready_wait_ms',
              'origin_to_return_ms','submit_wait_ms','gap_no_first','downstream_ms','host_call_ms')
        a={key:v for key in keys};b={key:w for key in keys}
        a['index']=b['index']=audit.np.arange(4)
        c=audit.paired(a,b)['budgets']['8']
        self.assertEqual(c,dict(both_late=1,new_late=1,both_inside=1,recovered=1))
        with self.assertRaises(ValueError):
            audit.paired(a,dict(b,index=audit.np.arange(4)[::-1]))

    def test_protocol(self):
        self.assertEqual(audit.sha(audit.HERE/'protocol.json'),audit.PROTOCOL)
        self.assertEqual(audit.P['primary']['reference'],'pair')
        self.assertEqual(audit.P['primary']['candidate'],'assist')
        self.assertEqual(audit.P['primary']['rate_hz'],250)


if __name__=='__main__':
    unittest.main(verbosity=2)
