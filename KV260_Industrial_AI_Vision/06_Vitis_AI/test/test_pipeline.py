"""检验小样本时间轴边界，以及正确、交叠冲突和非法复用。"""
import json
from pathlib import Path
import sys
import unittest

HERE=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(HERE/'tools'))
from check_pipeline import frame,spans,active_times,MODES


class PipelineTests(unittest.TestCase):
    def test_int_ns(self):
        row=dict(start_ns=101,end_ns=119,read_ms=.000002,preprocess_ms=.000003,queue_ms=.000003,
                postprocess_ms=.000004,response_ms=.000018,after_read_ms=.000016,
                copy_ms=.000002,copy_in_ms=.000001,copy_out_ms=.000001,
                model_ms=.000003,submit_ms=.000002,wait_ms=.000001)
        self.assertEqual(frame(row),(101,103,106,109,115,119))
        for bad in [dict(wait_ms=.000002),dict(queue_ms=-.00001),dict(end_ns=118),
                    dict(preprocess_ms=.000009),dict(read_ms=float('inf'))]:
            with self.assertRaises(ValueError):
                frame(dict(row,**bad))

    def test_three_in_flight(self):
        rows=[(0,1,4,4,9,11),(5,6,9,11,16,17),(9,11,13,17,20,22)]
        self.assertEqual(spans(rows,'process'),(12,6))
        self.assertEqual(active_times(rows,26),[4,10,10,2])
        with self.assertRaises(ValueError):
            spans(rows,'serial')
        with self.assertRaises(ValueError):
            active_times(rows,21)
        with self.assertRaises(ValueError):
            active_times([rows[0]]*4,11)

    def test_slot_safety(self):
        rows=[(0,1,3,3,8,10),(4,5,6,10,16,18)]
        self.assertEqual(spans(rows,'thread'),(5,2))
        with self.assertRaisesRegex(ValueError,'提前覆盖'):
            spans(rows+[(7,8,10,19,25,27)],'process')
        with self.assertRaisesRegex(ValueError,'重入'):
            spans([rows[0],(4,6,7,9,16,18)],'process')

    def test_report(self):
        records=json.loads((HERE/'reports/pipeline_audit.json').read_text(encoding='utf8'))
        for key,report in records.items():
            n=1760 if key=='dpu_pipe_full' else 64
            repeats=2 if n==1760 else 4
            self.assertEqual(report['correct_per_pass'],1587 if n==1760 else 55)
            self.assertEqual(report['runner_calls'],5+3*n*repeats)
            self.assertEqual(len(report['passes']),3*repeats)
            for p in report['passes']:
                self.assertEqual(p['scores_verified'],n*19)
                self.assertEqual(p['raw_scores_sha256'],report['expected_raw_sha256'])
                self.assertEqual(sum(p['active_frame_ns']),p['wall_ns'])
            self.assertEqual(set(report['pooled']),set(MODES))
            for mode,row in report['pooled'].items():
                self.assertAlmostEqual(row['cycle_ms'],row['gap_per_frame_ms']+row['bookend_ms']+
                    row['wrapper_ms']+row['stages']['postprocess_ms']['mean'])
                self.assertAlmostEqual(sum(i*t for i,t in enumerate(row['inflight_fraction'])),row['inflight_mean'])
                self.assertAlmostEqual(row['inflight_mean'],row['stages']['response_ms']['mean']/row['cycle_ms'])
                if mode=='serial':
                    self.assertEqual(row['inflight_fraction'][2:],[0.,0.])
                    self.assertEqual(row['overlap_ms'],0.)


if __name__=='__main__':
    unittest.main(verbosity=2)
