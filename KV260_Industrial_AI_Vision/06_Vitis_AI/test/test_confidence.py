"""置信度复核的离线回归测试。仅有 NumPy 和标准库依赖，无需开发板。"""
import sys
import unittest
from pathlib import Path
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
import fit_confidence as fit
import evaluate_confidence as audit


class Confidence(unittest.TestCase):
    def test_exact_optimum(self):
        # 19 类等距二层 logits。第一类出现 3/4，其余概率分给另外 18 类。
        z = np.zeros((4, 19), dtype=np.float64)
        z[:,0] = 2*np.log(54.)
        y = np.asarray([0,0,0,1])
        t, regime = fit.find_temperature(z,y)
        self.assertEqual((t,regime), (2.,'interior'))
        np.testing.assert_allclose(fit.probs(z,t)[:,0],.75)
        self.assertAlmostEqual(audit.measure(z,y,t)['ece_10'],0.)
        self.assertEqual(fit.find_temperature(z,np.zeros(4,int)), (1/32,'lower'))
        self.assertEqual(fit.find_temperature(z,np.ones(4,int)), (32,'upper'))

    def test_ties_flat_and_infeasible(self):
        z = np.zeros((4,19))
        ties = fit.top_ties(z)
        self.assertTrue(ties.all())
        self.assertEqual(fit.find_temperature(z,np.ones(4,int)),(1.,'flat'))
        self.assertFalse(fit.budget_rule(fit.probs(z,1),ties,10)['enabled'])
        zero = audit.review_row(z,np.ones(4,int),~ties,'ties',900000,'scaled')
        self.assertEqual(zero['review'],4)
        self.assertIsNone(zero['auto_accuracy'])

    def test_budget_rounding(self):
        p = np.zeros((10,19))
        p[:,0] = [.45,.5,.5,.55,.6,.7,.75,.8,.85,.9]
        p[:,1:] = (1-p[:,0,None])/18
        rule = fit.budget_rule(p,np.zeros(10,bool),20)
        self.assertEqual(rule['threshold_ppm'],500000)
        self.assertEqual(rule['val_auto'],9)

    def test_saturation(self):
        raw = np.full((2,19),-128,dtype=np.int8)
        raw[:,0] = 127
        z = fit.logits(raw,1)
        self.assertEqual(z[0,0]-z[0,1],127.5)
        y = np.asarray([0,16])
        nll = fit.nll(z,y,1/32)
        self.assertTrue(np.isfinite(nll).all())
        self.assertEqual(nll[1],4080.)
        result = audit.measure(z,y,1/32)
        self.assertEqual(result['reliability'][-1]['n'],2)
        self.assertEqual(result['brier'],1.)
        self.assertEqual(result['ece_10'],.5)
        with self.assertRaises(ValueError):
            fit.logits(raw.astype(np.uint8),1)
        with self.assertRaises(ValueError):
            fit.logits(raw,0)
        with self.assertRaises(ValueError):
            fit.probs(z,0)

    def test_class16_keeps_original_label(self):
        z = np.eye(19)[[16,16,2,3,3]]
        y = np.array([0,16,16,1,3])
        row = audit.review_row(z,y,np.ones(5,bool),'all',0,'raw')
        self.assertEqual((row['auto_errors'],row['auto_non16_pred16'],row['auto_16_pred_non16']),(3,1,1))

    def test_frozen_scope(self):
        self.assertEqual(fit.digest(fit.FROZEN.read_bytes()), audit.LOCK)
        record=fit.read(fit.FROZEN)
        self.assertEqual(record['val_manifest_sha256'], fit.VAL_MANIFEST)
        self.assertEqual(record['review_budget_pct'],list(fit.BUDGETS))
        self.assertEqual(record['fixed_pct'],list(fit.FIXED))

    def test_aggregate(self):
        import csv
        report = fit.read(audit.REPORTS/'confidence_test.json')
        self.assertEqual(report['frozen_val_sha256'], audit.LOCK)
        with (audit.REPORTS/'confidence_by_label.csv').open(encoding='utf-8-sig') as f:
            rows = list(csv.DictReader(f))
        for name, data in report['evaluations'].items():
            self.assertEqual(data['scaled']['correct'], data['raw']['correct'])
            for setting in data['policies']:
                selected = [r for r in rows if r['model'] == name and
                            all(r[k] == setting[k] for k in ('policy','scale'))]
                self.assertEqual(sorted(int(r['true_label']) for r in selected),list(range(19)))
                for key in ('auto','review','auto_errors','review_errors','auto_non16_pred16','auto_16_pred_non16'):
                    self.assertEqual(sum(int(r[key]) for r in selected), setting[key])
                self.assertEqual(setting['auto']+setting['review'],1760)
                self.assertEqual(setting['auto_errors']+setting['review_errors'],1760-data['raw']['correct'])


if __name__ == '__main__':
    unittest.main(verbosity=2)
