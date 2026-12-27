"""人工时间戳验证相邻帧分解。无板卡访问。"""
from tail_analysis import partition
from unittest import TestCase,main


def record(delay=0, run=2, hold=0, dispatch=0, service=3):
    a=1
    t=a+delay
    stop=t+run
    claim=max(stop,a+hold)+dispatch
    row=dict(start_ns=t,prepared_ns=stop,end_ns=claim+service,origin_ns=a,
             call_start_ns=claim,kernel_end_ns=stop,crc_ns=t,verified_ns=t,
             merge_start_ns=0,offer_ns=t,parts=2,parallel_peak=2)
    for i in (0,1):
        row[f'part{i}_worker']=i
        row[f'part{i}_claim_ns']=row[f'part{i}_start_ns']=t
        row[f'part{i}_end_ns']=stop
    row={k:v*1_000_000 if k.endswith('_ns') else v for k,v in row.items()}
    return [row],0,int((a+hold)*1_000_000)


class Test(TestCase):
    def test_components(self):
        for delay,run,hold,dispatch,target in (
            (1,2,5,0,'ok'),(0,6,5,0,'self'),(0,7,8,0,'both'),
            (0,2,6,0,'previous'),(5,2,2,0,'before'),(0,2,3,3,'dispatch')):
            e=partition(*record(delay,run,hold,dispatch))
            self.assertEqual(e['late'],target)
            self.assertEqual(e['saturation'],2)
            self.assertEqual(e['ordered'],max(0,hold-delay-run)*1_000_000)

    def test_bad_end(self):
        r,i,t=record()
        r[0]['kernel_end_ns']+=1
        with self.assertRaises(ValueError):
            partition(r,i,t)

    def test_bad_order(self):
        r,i,t=record()
        with self.assertRaises(ValueError):
            partition(r,i,t+9_000_000)


if __name__=='__main__':
    main(verbosity=2)
