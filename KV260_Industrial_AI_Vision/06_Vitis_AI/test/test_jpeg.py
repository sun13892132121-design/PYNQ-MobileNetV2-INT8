"""复核解码分支、跨 Python 二进制传输与已经签名的 COCO 重放结果。"""
import io
import sys
import unittest
from pathlib import Path

import numpy as np
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'tools'))
import replay_coco_turbo as j


class Jpeg(unittest.TestCase):
    def test_signed_channels(self):
        a = np.array([[[0,255,127],[1,8,2]]],np.uint8)
        b = np.array([[[255,0,127],[1,9,2]]],np.uint8)
        count, delta = j.compare_images(a,b)
        self.assertEqual(count,[1,2,0])
        self.assertEqual(dict(delta),{-255:1,255:1,-1:1})
        with self.assertRaises(ValueError):
            j.compare_images(a,b[:,:1,:])

    def test_worker(self):
        from PIL import Image, features
        if not features.check_feature('libjpeg_turbo'):
            self.skipTest('此项请使用链接 libjpeg-turbo 的解释器执行')
        stream = io.BytesIO()
        Image.new('RGB',(17,15),(123,123,123)).save(stream,'JPEG',quality=96)
        blob = stream.getvalue()
        identity, images = j.decode_batch(Path(sys.executable), [blob]*8)
        self.assertEqual(len(images),8)
        self.assertEqual(identity['libjpeg_turbo'],features.version_feature('libjpeg_turbo'))
        for raw in images:
            self.assertTrue(np.array_equal(raw,np.full((15,17,3),123,np.uint8)))
        with self.assertRaises(ValueError):
            j.decode_batch(Path(sys.executable), [blob]*9)

    def test_decoder_summary(self):
        proof = j.read(j.REPORT/'jpeg_decode.json')
        self.assertEqual(proof['bytes'],128*320*320*3)
        self.assertNotEqual(proof['rebuilt_sha256'],proof['original_sha256'])
        self.assertEqual(len({r['image_id'] for r in proof['images']}),128)
        for name,key in (('before_resize','native_rgb_changed'),('letterbox','letterbox_rgb_changed'),
                         ('fixed','int8_changed')):
            counts = [r[key] for r in proof['images']]
            self.assertEqual([sum(t) for t in zip(*counts)],proof[name]['by_channel_rgb'])
            self.assertEqual(sum(sum(t)>0 for t in counts),proof[name]['changed_frames'])
            self.assertEqual(sum(sum(t) for t in counts),sum(proof[name]['difference_original_minus_rebuilt'].values()))
        self.assertEqual(proof['letterbox']['by_channel_rgb'],[0,731,0])
        self.assertEqual(proof['fixed']['by_channel_rgb'],[0,195,0])

    def test_each_board(self):
        proof = j.read(j.REPORT/'jpeg_decode.json')
        tasks = list(j.REPORT.glob('open_*_board_*_dpu_val128_*.json'))
        self.assertTrue(tasks)
        for item in tasks:
            data = j.read(item)
            check = j.read(item.with_name(item.name.replace('_board_','_turbo_')))
            self.assertEqual(check['codec_report_sha256'],j.sha(j.REPORT/'jpeg_decode.json'))
            self.assertEqual(check['input_sha256'],proof['rebuilt_sha256'])
            self.assertEqual(check['uncompiled_xir_sha256'],data['uncompiled_xir_sha256'])
            self.assertEqual(check['reference_heads_sha256'],data['board_audit']['heads_csv_sha256'])
            self.assertEqual(check['matched_rgb_bytes'],proof['bytes'])
            self.assertEqual(check['elements'],data['elements'])
            self.assertEqual(check['head_pairs'],data['expected_head_pairs'])
            for k in ('AP','AP50','AP75','detections'):
                self.assertEqual(check['metrics'][k],data['metrics']['kv260_'+k])


if __name__=='__main__':
    unittest.main(verbosity=2)
