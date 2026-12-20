"""Group pointwise output channels, keeping one input tile per DMA transaction."""
import numpy as np


def tile_shape(height, width, ci, groups):
    # Activation BRAM: 128 KiB. One returned word per pixel per output group.
    limit = min(131072 // ci, 32768 // groups)
    if width > limit:
        raise ValueError('Input row exceeds the tile buffer')
    return min(height, limit // width), width


class GroupedPointwise:
    def __init__(self, plan, params, transport):
        super().__init__(plan, params, transport)
        self.batches = {}
        for op in plan['ops']:
            if op['kind'] != 'Conv' or op['weight_shape'][2:] != [1, 1]:
                continue
            key = op['id']
            co, ci = op['weight_shape'][:2]
            if op['groups'] != 1 or op['stride'] != [1, 1] or any(op['pads']) or co % 4:
                raise ValueError('Unsupported pointwise shape: ' + key)
            capacity = min(8, 8192 // ci)
            batches = []
            for first in range(0, co, 4 * capacity):
                stop = min(co, first + 4 * capacity)
                parts = [self.fixed[key, c] for c in range(first, stop, 4)]
                weights = np.concatenate([w for w, _ in parts])
                # All biases first, then all multipliers and all shifts.
                coefficients = np.stack([t.reshape(3, 4) for _, t in parts], axis=1)
                batches.append((first, len(parts), (weights, coefficients.flatten())))
            self.batches[key] = batches

    def node(self, op, args):
        key = op['id']
        if key not in self.batches:
            return super().node(op, args)
        a = args[0]
        ci, height, width = a.shape
        co = op['weight_shape'][0]
        out = np.empty((co, height, width), np.int8)
        for first, groups, fixed in self.batches[key]:
            step, _ = tile_shape(height, width, ci, groups)
            for y in range(0, height, step):
                tile = a[:, y:y+step, :]
                rows = tile.shape[1]
                tx = self.pack(10 if width%4==0 and ci%4==0 else 0, tile, fixed, cin=ci, cout=4*groups,
                               ih=rows, iw=width, oh=rows, ow=width,
                               relu=op.get('activation') == 'relu6')
                result = self.call(tx, rows * width * groups)
                self.unweave(result.ctypes.data,out.ctypes.data+(first*height+y)*width,
                             groups,rows*width,height*width)
        return out
