"""纯 Python 调度单元测试。使用构造的时间序列，不把夹具作为板端结果。"""
import unittest
import copy
import audit_s3 as audit


def simulated(rate=250,plan='split',n=16):
    # 时间单位纳秒。固定节拍的测例没有输入积压。无节拍测例从可预取时刻计。
    epoch=8000000
    before=epoch
    frames=[]
    for i in range(n):
        source=epoch+(i*10**9//rate if rate else 0)
        gate=epoch if i<2 else frames[i-2]['released_ns']
        authorized=max(source,gate+(2000000 if plan=='defer' and i else 0))
        claim=max(authorized,before)+40
        start=claim+20
        origin=source if rate else gate
        crc=start+100000
        if plan=='base':
            offer=accept=lo2=hi2=0;helper=-1
            lo=crc;hi=crc+600000
        else:
            offer=crc+10000;accept=offer+20000
            lo=offer+1000;hi=lo+320000
            helper=1
            lo2=accept+100;hi2=lo2+310000
        pre=max(hi,hi2)
        pub=pre+3050000
        release=pub+1000
        overlap=max(0,min(hi,hi2)-max(lo,lo2))
        frames.append(dict(worker=0,payload_bytes=91078,claim_ns=claim,start_ns=start,crc_ns=crc,
           prepared_ns=pre,end_ns=pub,released_ns=release,origin_ns=origin,epoch_ns=epoch,
           primary_start_ns=lo,primary_end_ns=hi,offer_ns=offer,helper_claim_ns=accept,helper=helper,
           second_start_ns=lo2,second_end_ns=hi2,arrival_ns=source,window_ns=gate,permit_ns=authorized,
           deferred_ms=(authorized-max(gate,origin))/1e6,source_backlog_ms=max(0,gate-origin)/1e6,
           wake_ms=(claim-authorized)/1e6,claim_to_read_ms=(start-claim)/1e6,
           response_ms=(pub-start)/1e6,upstream_ms=(start-origin)/1e6,downstream_ms=(release-pub)/1e6,
           origin_to_callback_ms=(pub-origin)/1e6,origin_to_return_ms=(release-origin)/1e6,
           overlap_ms=overlap/1e6))
        before=release
    return frames,rate,plan,epoch-10000,before+30000


class Schedule(unittest.TestCase):
    def test_modes(self):
        for hz in (0,50,250,277,300):
            for plan in ('base','split','defer'):
                args=simulated(hz,plan)
                got=audit.concurrent(*args)
                self.assertEqual(got['parallel'],0 if plan=='base' else 16)
                self.assertEqual(sum(got['origin_busy_ns']),args[-1]-args[-2])

    def test_bad_gate_or_epoch(self):
        rows,rate,plan,start,end=simulated()
        for k in ('arrival_ns','epoch_ns','origin_ns','window_ns','permit_ns','claim_ns','start_ns'):
            changed=copy.deepcopy(rows)
            changed[2][k]-=1
            with self.subTest(k=k),self.assertRaises(ValueError):
                audit.concurrent(changed,rate,plan,start,end)

    def test_helper_order(self):
        rows,rate,plan,start,end=simulated()
        for k,v in (('helper',0),('helper',2),('helper_claim_ns',0),
                    ('second_start_ns',-1),('primary_end_ns',0),('second_end_ns',10**12)):
            changed=copy.deepcopy(rows)
            changed[0][k]=v
            with self.subTest(k=k),self.assertRaises(ValueError):
                audit.concurrent(changed,rate,plan,start,end)

    def test_all_costs_charged(self):
        rows,rate,plan,start,end=simulated(0,'defer')
        for k in ('upstream_ms','source_backlog_ms','downstream_ms','deferred_ms','wake_ms','claim_to_read_ms',
                  'response_ms','origin_to_return_ms','origin_to_callback_ms','overlap_ms'):
            changed=copy.deepcopy(rows)
            changed[7][k]+=0.001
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
        self.assertEqual(audit.P['primary']['reference'],'base')
        self.assertEqual(audit.P['primary']['candidate'],'split')
        self.assertEqual(audit.P['primary']['rate_hz'],250)


if __name__=='__main__':
    unittest.main(verbosity=2)
