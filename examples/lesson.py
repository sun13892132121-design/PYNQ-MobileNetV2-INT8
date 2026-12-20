"""Synthetic examples. No device I/O, board measurements or trained parameters."""
import runpy
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def assess(label, reference, observed):
    if len(reference) != 19 or len(observed) != 19:
        raise ValueError("Expected 19 scores")
    top = max(range(19), key=observed.__getitem__)
    equal = sum(x == y for x, y in zip(reference, observed))
    return top, top == label, equal


def schedule(version):
    rewrite = runpy.run_path(str(ROOT / version / 'driver' / 'fused_pw_dw.py'))['execution_plan']
    pw = dict(id='pw', kind='Conv', groups=1, inputs=['in'], output='mid',
              input_shape=[2, 8, 8], output_shape=[4, 8, 8], weight_shape=[4, 2, 1, 1],
              input_scale=0.5, output_scale=0.25)
    dw = dict(id='dw', kind='Conv', groups=4, inputs=['mid'], output='out',
              input_shape=[4, 8, 8], output_shape=[4, 8, 8], weight_shape=[4, 1, 3, 3],
              input_scale=0.25, output_scale=0.25)
    chain = rewrite(dict(ops=[pw, dw], output='out'))['ops']
    skip = dict(id='add', kind='Add', inputs=['mid', 'out'], output='sum')
    fork = rewrite(dict(ops=[pw, dw, skip], output='sum'))['ops']
    if len(chain) != 1 or chain[0]['fused_pw']['id'] != 'pw' or len(fork) != 3:
        raise RuntimeError("Fusion rule changed")
    print(version, "single consumer: 2 -> 1, skip connection: 3 -> 3")


if __name__ == '__main__':
    ref = [0] * 19
    ref[0], ref[16], ref[7] = 8, 11, -3
    test = ref.copy()
    print("prediction, hit, equal scores:", assess(0, ref, test))
    test[7] -= 1
    print("after changing a low score:", assess(0, ref, test))
    for name in ('v15', 'v16'):
        schedule(name)
