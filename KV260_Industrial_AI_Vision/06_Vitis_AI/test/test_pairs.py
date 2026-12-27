"""固定命中、错误匹配、空标注和板测配对记录的离线校验。"""
from pathlib import Path
import sys
import csv
import unittest
import json
import hashlib

HERE=Path(__file__).resolve().parents[1]
REPORTS=HERE/'reports/public_detectors'
sys.path.insert(0,str(HERE/'tools'))
import paired_detections as paired


def read(p):
    return json.loads(p.read_text(encoding='utf8'))


class Pairs(unittest.TestCase):
    def test_narrow(self):
        entry=dict(image_id=2,aRng=[0,99],maxDet=100,
                   gtIds=[10,20,30],gtIgnore=[False,False,True],
                   dtScores=[.90,.80,.50,.25,.249999],
                   dtMatches=[[10,30,0,0,20]],dtIgnore=[[False,True,False,False,False]])
        # Boundary score .25 survives, crowd matches are ignored, and a row is kept for image 1.
        pair=paired.narrow([None,entry,dict(entry,aRng=[1,2])],[1,2],[0,99])
        self.assertEqual(pair,[dict(image=1,gt=[],hits=[],fp=0,ignored=0),
                               dict(image=2,gt=[10,20],hits=[10],fp=2,ignored=1)])
        bad=dict(entry,dtMatches=[[10,30,0,10,20]])
        with self.assertRaises(ValueError):
            paired.narrow([bad],[2],[0,99])

    def test_pair(self):
        row=dict(image=21,gt=[12,13,14,15,16],hits=[12,13,14],fp=1)
        later=dict(row,hits=[12,14,15],fp=0)
        merged=paired.one_pair(row,later)
        self.assertEqual(merged,dict(image=21,truth=5,both=2,recovered=1,lost=1,neither=1,
                                     fp_before=1,fp_after=0))
        for change in [dict(image=22),dict(gt=[12,13,14,15,17])]:
            with self.assertRaises(ValueError):
                paired.one_pair(row,dict(later,**change))

    def test_preserves_pairing(self):
        identical=dict(image=21,gt=[12,13,14],hits=[12,13],fp=1)
        rows=[paired.one_pair(identical,identical)]
        result=paired.estimate(rows,reps=300)
        self.assertEqual(result['bootstrap_recall_pp'],[0,0])
        self.assertEqual(result['bootstrap_fp_per_image'],[0,0])
        empty=dict(image=22,gt=[],hits=[],fp=0)
        rows.append(paired.one_pair(empty,dict(empty,fp=1)))
        x=paired.estimate(rows,reps=300)
        self.assertEqual(x['delta_recall_pp'],0)
        self.assertAlmostEqual(x['delta_fp_per_image'],.5)
        self.assertEqual(x['bootstrap_fp_per_image'],[0,1])
        self.assertEqual(x,paired.estimate(rows,reps=300))
        self.assertLess(x['valid_recall_resamples'],300)

    def test_archive(self):
        path=REPORTS/'paired.json'
        if not path.is_file():self.skipTest('尚无配对板测')
        out=read(path)
        self.assertEqual(out['score'],.25)
        self.assertEqual(out['bootstrap'],5000)
        self.assertGreater(len(out['pairs']),0)
        with open(REPORTS/'paired_frames.csv',encoding='utf-8-sig',newline='') as f:
            frames=list(csv.DictReader(f))
        self.assertEqual(len(frames),128*len(out['pairs']))
        for entry in out['pairs']:
            family={entry['before'],entry['after']}
            self.assertIn((entry['before'],entry['after']),paired.ORDER)
            frame_rows=[row for row in frames if row['before']==entry['before'] and row['after']==entry['after']]
            self.assertEqual(len(frame_rows),128)
            self.assertEqual(len({r['image'] for r in frame_rows}),128)
            for k,v in entry['counts'].items():
                self.assertEqual(sum(int(r[k]) for r in frame_rows),v)
            totals={}
            for name,digest in entry['sources'].items():
                source=REPORTS/name
                self.assertEqual(hashlib.sha256(source.read_bytes()).hexdigest(),digest)
                s=read(source)
                self.assertIn(s['job'],family)
                t=paired.validate(s)
                totals[s['job']]=next(row for row in t['rows'] if row['score']==out['score'])
            self.assertEqual(set(totals),family)
            old,new=totals[entry['before']],totals[entry['after']]
            z=entry['counts']
            self.assertEqual(old['true_positive'],z['both']+z['lost'])
            self.assertEqual(new['true_positive'],z['both']+z['recovered'])
            self.assertEqual(old['false_positive'],z['fp_before'])
            self.assertEqual(new['false_positive'],z['fp_after'])
            self.assertAlmostEqual(entry['delta_recall_pp'],(new['recall']-old['recall'])*100)
            self.assertEqual(entry['valid_recall_resamples'],5000)


if __name__=='__main__':
    unittest.main(verbosity=2)
