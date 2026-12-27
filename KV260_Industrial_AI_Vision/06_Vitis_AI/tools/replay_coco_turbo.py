"""从 128 张公开 JPEG 开始的 PC 端对照。板端归档只作为事后校验，永远不作为 XIR 输入。"""
import argparse
import collections
import hashlib
import io
import json
import struct
import subprocess
from pathlib import Path
from replay_det_board import BASE, read, sha, require, gather, check, wait_ready, signed_hash

REPORT = BASE/'reports/public_detectors'
WORKER = Path(__file__).with_name('decode_jpeg_worker.py')


def save(p, summary):
    if p.exists():
        require(summary==read(p),'已有记录与当前重放不符，保留原件 '+p.name)
    else:
        with p.open('x',encoding='utf8',newline='\n') as f:
            json.dump(summary,f,indent=2,allow_nan=False,ensure_ascii=False)
            f.write('\n')


def decode_batch(interpreter, blobs):
    """当前 OpenCV 和另一 Pillow 分别位于 Python 3.10 和 3.9，子进程每批八张并在 30 秒内退出。"""
    import numpy as np
    require(0<len(blobs)<=8,'批量数')
    packet = struct.pack('<I',len(blobs)) + b''.join(struct.pack('<I',len(b))+b for b in blobs)
    # -E 忽略宿主 PYTHONPATH，保留本机用户安装的 Pillow，-B 不写入额外缓存。
    output = subprocess.run([str(interpreter),'-E','-B',str(WORKER)],input=packet,
                            stdout=subprocess.PIPE,check=True,timeout=30)
    stream = io.BytesIO(output.stdout)
    identity = json.loads(stream.readline(256).decode('ascii'))
    result = []
    for _ in blobs:
        w,h = struct.unpack('<II',stream.read(8))
        require(0<w<=2048 and 0<h<=2048,'异常尺寸')
        image = np.frombuffer(stream.read(w*h*3),dtype=np.uint8).reshape(h,w,3)
        result.append(image)
    require(stream.read()==b'','解码器尾部异常')
    return identity,result


def h256(a):
    return hashlib.sha256(a.tobytes('C')).hexdigest()


def compare_images(a,b):
    """按 RGB 顺序记录变化量。对宽精度有符号类型相减，防止 0-1 在 uint8 中绕回 255。"""
    import numpy as np
    require(a.shape==b.shape and a.ndim==3 and a.shape[2]==3,'比较对象应为同形 HWC 图像')
    d = a.astype(np.int16)-b.astype(np.int16)
    delta = d[d!=0]
    return [int(v) for v in np.count_nonzero(d,axis=(0,1))], collections.Counter(map(int,delta))


def source_images(interpreter, dataset):
    import numpy as np
    import cv2
    from PIL import Image,features
    from postprocess import letterbox,quantized
    require(interpreter.is_file() and dataset.n==128,'解释器或公开数据集不符')
    old_opt,old_ipp = cv2.useOptimized(),cv2.ipp.useIPP()
    q = lambda rgb:quantized(rgb,6)
    primary = np.empty((128,320,320,3),np.uint8)
    orig = np.empty_like(primary)
    inverses, cases = [], []
    raw_deltas, orig_deltas, fixed_deltas = (collections.Counter() for _ in range(3))
    id0 = None
    for start in range(0,128,8):
        check()
        blobs = [dataset.blob(i) for i in range(start,start+8)]
        token,pixels = decode_batch(interpreter,blobs)
        if id0 is None:
            id0=token
        require(token==id0,'同一批次解码器身份不一致')
        for j,(blob,rgb) in enumerate(zip(blobs,pixels)):
            i = start+j
            bgr = cv2.imdecode(np.frombuffer(blob,np.uint8),cv2.IMREAD_COLOR|cv2.IMREAD_IGNORE_ORIENTATION)
            require(bgr is not None and bgr.shape==rgb.shape,'解码尺寸不符')
            # 原始主机、关闭 IPP、关闭可选优化、同一解释器的 Pillow 四个对照。
            before,inv = letterbox(bgr,320)
            orig[i] = before
            inverses.append(inv)
            for optimize, ipp in ((True,False),(False,False)):
                try:
                    cv2.setUseOptimized(optimize)
                    cv2.ipp.setUseIPP(ipp)
                    control,_ = dataset.image(i,320)
                    require(np.array_equal(control,before),'OpenCV 优化开关改变了字节')
                finally:
                    cv2.setUseOptimized(old_opt)
                    cv2.ipp.setUseIPP(old_ipp)
            with Image.open(io.BytesIO(blob)) as im:
                other,_ = letterbox(np.asarray(im.convert('RGB'))[:,:,::-1],320)
            require(np.array_equal(other,before),'当前解释器的默认 Pillow 生成了不同的基线')
            # 只替换 JPEG 解码后得到的图。缩放、边框、通道顺序和量化仍是原程序。
            primary[i], inv2 = letterbox(np.ascontiguousarray(rgb[:,:,::-1]),320)
            require(inv==inv2,'几何还原参数不同')
            c0,d0 = compare_images(bgr[:,:,::-1],rgb)
            c1,d1 = compare_images(before,primary[i])
            c2,d2 = compare_images(q(before),q(primary[i]))
            raw_deltas.update(d0)
            orig_deltas.update(d1)
            fixed_deltas.update(d2)
            cases.append(dict(image_id=dataset.ids[i],native_rgb_changed=c0,letterbox_rgb_changed=c1,
                              int8_changed=c2,rebuilt_rgb_sha256=h256(primary[i])))
    jpeg = [s.rsplit('(ver ',1)[-1].rstrip(')').strip() for s in cv2.getBuildInformation().splitlines()
            if s.strip().startswith('JPEG:') and '(ver ' in s]
    require(len(jpeg)==1,'JPEG 版本记录异常')
    def summary(key,values):
        return dict(changed_frames=sum(sum(r[key])>0 for r in cases),
                    by_channel_rgb=[sum(r[key][i] for r in cases) for i in range(3)],
                    difference_original_minus_rebuilt={str(k):values[k] for k in sorted(values)})
    result=dict(split=dataset.summary(),worker_sha256=sha(WORKER),decoder=id0,
                host=dict(opencv=cv2.__version__,jpeg_version=jpeg[0],pillow=Image.__version__,
                          pillow_turbo=features.check_feature('libjpeg_turbo'),
                          optimized=old_opt,ipp=old_ipp,
                          unchanged_letterbox=['disable IPP','disable optional optimization','host Pillow RGB']),
                original_sha256=h256(orig), rebuilt_sha256=h256(primary),bytes=int(primary.size),
                before_resize=summary('native_rgb_changed',raw_deltas),
                letterbox=summary('letterbox_rgb_changed',orig_deltas),
                fixed=summary('int8_changed',fixed_deltas),images=cases)
    return result,primary,inverses


def replay(job,run,dataset,result,frames,inv):
    import numpy as np
    from detector_xir import DetectorXIR
    from postprocess import decode
    from benchmark_data import PRIV
    target,base,xir,archive,fp,rows,summary,proof,config = gather(job,run)
    known = read(target)
    before = read(REPORT/(job+'_coco.json'))
    require(known['passed'] and known['matches_nndct_on_host_reference'] and
            known['uncompiled_xir_sha256']==before['quantized_model_sha256']==sha(xir),'模型或独立硬件核对缺失')
    require(fp==6 and dataset.ids==[int(r['image_id']) for r in rows] and
            before['image_pixels_sha256']==result['original_sha256'],'固定输入约定变化')
    require(not set(r['id'] for r in config['images'][:-1]).intersection(dataset.ids),'校准集与评估集有交叉')
    spec_path = PRIV/'jobs'/proof['task']/'detector.json'
    require(sha(spec_path)==config['digests']['detector.json'],'检测头描述不同')
    spec = read(spec_path)
    dataset.validate_class_order(spec)
    net = DetectorXIR(xir,'cpu')
    positions = {key:v[1] for key,v in net.heads.items()}
    require(positions==summary['audit']['fix_points'],'定点位置不同')
    preds = []
    heads = elements = 0
    for i,r in enumerate(rows):
        check()
        # 这里的 frames 完全来自 PC 上 COCO JPEG，未使用 audit_rgb.npz 中的像素。
        require(h256(frames[i])==r['rgb_sha256'],'PC 解码后 RGB 与板端有差异 '+r['image_id'])
        tensors = net.infer(frames[i:i+1])
        for name,logits in tensors.items():
            raw,f32 = signed_hash(logits,positions[name])
            require(raw==r[name+'_int8'] and f32==r[name],'检测头摘要不匹配 '+name)
            heads += 1
            elements += int(logits.size)
        boxes = decode(list(tensors.values()),spec,inv[i],size=320,confidence=.001,iou=.7,limit=300)
        preds.extend(dataset.format(i,boxes))
    check(3000)
    directory = base/'turbo_replay'/run
    metrics = dataset.evaluate(preds,directory)
    for field in ('AP','AP50','AP75','detections'):
        require(metrics[field]==known['metrics']['kv260_'+field],'COCO 指标不匹配 '+field)
    # 最后对照板上保存的全部 RGB 原字节，杜绝仅比较首张或仅凭张数断言解码一致。
    with np.load(archive,allow_pickle=False) as z:
        require(np.array_equal(z['rgb'],frames),'像素归档与重建结果有差异')
    require(heads==known['expected_head_pairs'] and elements==known['elements'],'分数覆盖不完整')
    report = dict(job=job,run=run,source='COCO JPEG via local libjpeg-turbo, then host letterbox + XIR',
        compiled_sha256=proof['compiled_sha256'],uncompiled_xir_sha256=sha(xir),
        codec_report_sha256=sha(REPORT/'jpeg_decode.json'),input_sha256=result['rebuilt_sha256'],
        images=len(rows),matched_rgb_bytes=int(frames.size),head_pairs=heads,elements=elements,
        detections_sha256=sha(directory/'detections.json'),
        reference_heads_sha256=summary['audit']['heads_csv_sha256'],
        original_host_ap=before['metrics']['AP'],matched_kv260_metrics=True,metrics=metrics)
    save(REPORT/(job+'_turbo_'+run+'.json'),report)
    print('JPEG_XIR',job,'matched',heads,'head pairs,',elements,'elements, COCO AP',metrics['AP'],flush=True)


if __name__ == '__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('--jpeg-python',required=True,type=Path,help='已有且链接 libjpeg-turbo 的 Python 路径')
    parser.add_argument('--available-mib',type=int,default=3900,help='启动时最低可用内存，仅允许提高保护阈值')
    parser.add_argument('audit',nargs='+',help='已审计的量化任务名/实板记录名')
    args=parser.parse_args()
    wait_ready(limit=max(3900,args.available_mib),window=5,timeout=600)
    import cv2
    from detector_xir import configure
    from benchmark_data import TestSet
    cv2.setNumThreads(1)
    configure()
    ds = TestSet(128)
    evidence,rgb,inverses = source_images(args.jpeg_python,ds)
    save(REPORT/'jpeg_decode.json',evidence)
    print('JPEG source',evidence['before_resize'],'letterbox',evidence['letterbox'],'fixed',evidence['fixed'],flush=True)
    for key in args.audit:
        check(3100)
        job,run = key.split('/')
        replay(job,run,ds,evidence,rgb,inverses)
