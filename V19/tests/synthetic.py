"""Pure Python reference for small, generated pointwise-to-depthwise packets."""
from random import Random


def word(values):
    return sum((value & 255) << (8*i) for i,value in enumerate(values))


def rescale(acc, multiplier, shift, relu):
    # Signed fixed point, ties away from zero, clip to symmetric INT8.
    v = (abs(acc)*multiplier + (1 << (shift-1))) >> shift
    v = -v if acc < 0 else v
    return max(0 if relu else -127, min(127,v))


def generate(work):
    rng = Random(19323)
    inputs, outputs, tests = [], [], []
    # Height, width, input channels, output groups, stride, top/bottom padding,
    # input reuse, PW ReLU, DW ReLU. Packet 1 reuses the input of packet 0.
    cases = [(8,16,8,3,1,1,1,0,0,0), (8,16,8,2,2,1,0,1,1,1),
             (11,12,4,2,1,0,0,0,1,0), (9,8,16,8,2,0,0,0,0,1)]
    tag = 0
    for i, (h,w,cin,groups,stride,top,bottom,reuse,p_relu,d_relu) in enumerate(cases):
        plane, cout = h*w, 4*groups
        if not reuse:
            tag += 1
            feature = [[rng.randint(-25,25) for _ in range(plane)] for _ in range(cin)]
        p = [[rng.randint(-4,4) for _ in range(cin)] for _ in range(cout)]
        d = [[rng.randint(-3,3) for _ in range(9)] for _ in range(cout)]
        pb = [5*j-39 for j in range(cout)]
        db = [7*j-35 for j in range(cout)]
        pm = [1+j%3 for j in range(cout)]
        dm = [1+j%2 for j in range(cout)]
        ps = [3+j%2 for j in range(cout)]
        ds = [2+j%3 for j in range(cout)]
        flags = stride-1 + 2*top + 4*bottom + 8*d_relu
        tx = [0x50414331,12,plane*cin//4,groups*cin,cin,cout,h,w,h,w,1,1,p_relu,flags,reuse,tag]
        if not reuse:
            tx += [word(row[x:x+4]) for row in feature for x in range(0,plane,4)]
        for c in range(0,cout,4):
            tx += [word(p[j][k] for j in range(c,c+4)) for k in range(cin)]
        tx += pb+pm+ps
        for c in range(0,cout,4):
            tx += [word(d[j][k] for j in range(c,c+4)) for k in range(9)]
            tx += db[c:c+4] + dm[c:c+4] + ds[c:c+4]

        # Compute an independent non-streaming reference for both stages.
        pw = [[rescale(pb[c]+sum(p[c][k]*feature[k][x] for k in range(cin)),
                       pm[c],ps[c],p_relu) for x in range(plane)] for c in range(cout)]
        def depth(c,y,x):
            total = db[c]
            for k,coef in enumerate(d[c]):
                yy,xx = y+k//3-top,x+k%3-1
                if 0 <= yy < h and 0 <= xx < w:
                    total += coef*pw[c][yy*w+xx]
            return rescale(total,dm[c],ds[c],d_relu)
        ph,pw_width = h+top+bottom, w+3-stride
        rx = [word(depth(c,y,x) for c in range(start,start+4))
              for start in range(0,cout,4) for y in range(0,ph-2,stride)
              for x in range(0,pw_width-2,stride)]
        tests.append((i,len(tx),len(rx),stride,groups,plane*groups,ph*pw_width*groups))
        inputs.extend(tx)
        outputs.extend(rx)
    for name, data in [('pw_input',inputs),('dw_reference',outputs)]:
        (work/(name+'.hex')).write_text(''.join('%08x\n' % (x & 0xffffffff) for x in data),encoding='ascii')
    (work/'cases.svh').write_text('localparam integer NTX=%d, NRX=%d;\n' % (len(inputs),len(outputs)),encoding='ascii')
    (work/'tests.svh').write_text(''.join('replay('+','.join(map(str,row))+');\n' for row in tests),encoding='ascii')
