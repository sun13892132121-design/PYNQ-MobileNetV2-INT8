"""Vitis AI 3.0 CPU 环境。脚本仅接收锁定的 128 张训练图，不使用测试集选参。"""
import os,sys,hashlib,time,json,argparse
from pathlib import Path

T0=time.monotonic()
def info(*fields):
    print('PTQ',round(time.monotonic()-T0,2),*fields,flush=True)

def read_conf():
    a=argparse.ArgumentParser()
    a.add_argument('stage',choices=['calib','test'])
    a.add_argument('--count',type=int,default=128)
    a.add_argument('--batch',type=int,default=4)
    a.add_argument('--policy',choices=['preserve','cle','preserve_corr'],default='preserve')
    a.add_argument('--threads',type=int,choices=[1,2],default=1)
    a.add_argument('--extra-validation',type=int,default=0,help='仅在 test 时增加同一训练清单上的量化自检数')
    return a.parse_args()

def sha(data):return hashlib.sha256(data).hexdigest()

def verify_data():
    manifest=json.loads(Path('calibration_train_128.json').read_text())
    expected='7242cae75abd555bb1a644a40ce11639a39ea9949a13e1c46a7c6360f387bae5'
    if sha(Path('state.pt').read_bytes())!=expected or manifest['original_state_sha256']!=expected:
        raise ValueError('wrong company state dict')
    if manifest['split']!='train' or len(manifest['labels'])!=128:
        raise ValueError('training images only')
    g=np.load('calibration_train_128.npy',allow_pickle=False)
    if g.dtype!=np.uint8 or g.shape!=(128,256,256) or sha(g.tobytes())!='8e8ff241fc4fd7b7627298e5161bf36cfae98918b7282637f85b4a3ba1b30a2d':
        raise ValueError('training calibration data mismatch')
    a=np.arange(256,dtype=np.float32)[None,:]/np.float32(255.0)
    lut=(a-np.array([.485,.456,.406],np.float32)[:,None])/np.array([.229,.224,.225],np.float32)[:,None]
    # 单通道查表后按 NCHW 连续存放，标定与 PS 驱动使用同一个数值约定。
    x=np.ascontiguousarray(lut[:,g].transpose(1,0,2,3))
    if sha(x.astype('<f4',copy=False).tobytes())!='cc56d8455258bcdbfccc3168c419ab4cd145128b9449dcc267ddab5ee2bb8ff8':
        raise ValueError('preprocessing differs from host golden')
    return torch.from_numpy(x),manifest['labels']

def forward(qm,x):
    with torch.no_grad():out=qm(x)
    if tuple(out.size())!=(len(x),19) or not bool(torch.isfinite(out).all()):raise ValueError('invalid model output')
    return out.detach().cpu().numpy()

if __name__=='__main__':
    cfg=read_conf()
    if not 1<=cfg.count<=128 or not 1<=cfg.batch<=16 or not 0<=cfg.extra_validation<=127:
        raise ValueError('sample or batch count outside supported bounds')
    info('start',vars(cfg))
    import numpy as np
    import torch
    import torchvision
    info('torch',torch.__version__,'torchvision',torchvision.__version__,'numpy',np.__version__)
    torch.set_num_threads(cfg.threads)
    torch.set_num_interop_threads(1)
    torch.manual_seed(26021)
    np.random.seed(26021)
    # 官方量化器的缺省 CLE 路线会替换 ReLU6。preserve 路线保留原激活，另设对照选项。
    import pytorch_nndct
    from pytorch_nndct.apis import torch_quantizer
    from nndct_shared.utils import option_util,NndctOption
    option_util.set_option_value('nndct_equalization',cfg.policy=='cle')
    option_util.set_option_value('nndct_param_corr',cfg.policy in ('preserve_corr','cle'))
    info('pytorch_nndct',pytorch_nndct.__version__,'equalization',NndctOption.nndct_equalization.value,
         'bias_correction',NndctOption.nndct_param_corr.value)
    x,labels=verify_data()
    info('preprocessing pass')
    try:model=torchvision.models.mobilenet_v2(weights=None)
    except TypeError:model=torchvision.models.mobilenet_v2(pretrained=False)
    model.classifier[1]=torch.nn.Linear(1280,19)
    source='state.pt'
    if Path('correction.json').is_file():
        correction=json.loads(Path('correction.json').read_text())
        if (cfg.stage!='test' or cfg.policy!='preserve' or not correction['train_only'] or correction['uses_labels'] or
                correction['original_model_sha256']!=sha(Path('state.pt').read_bytes()) or
                correction['original_quant_sha256']!=sha(Path('out/quant/quant_info.json').read_bytes()) or
                correction['corrected_state_sha256']!=sha(Path('corrected_state.pt').read_bytes()) or
                correction['parameters']['max_lsb']>1):
            raise ValueError('incorrect correction provenance')
        source='corrected_state.pt'
        Path('out/correction.json').write_text(json.dumps(correction,indent=2))
        info('correction checkpoint',correction['corrected_state_sha256'],correction['parameters'])
    state=torch.load(source,map_location='cpu')
    if len(state)!=314:raise ValueError('unexpected weight layout')
    model.load_state_dict(state,strict=True)
    model.cpu().eval()
    info('weights strict 314, parameters',sum(v.numel() for v in model.parameters()))
    folder=Path('out/quant')
    folder.mkdir(exist_ok=True,parents=True)
    # 量化图和硬件部署图的输入形状均为 [1,3,256,256]。批量仅用于收集统计量。
    if cfg.stage=='calib':
        fp=forward(model,x[:1])[0]
        info('float first train top1',int(fp.argmax()),'label',labels[0])
        (folder/'fp32_first.json').write_text(json.dumps(fp.tolist()))
    q=torch_quantizer(cfg.stage,model,(x[:1].clone(),),device=torch.device('cpu'),bitwidth=8,output_dir=str(folder))
    qm=q.quant_model.eval()
    info('quantized model ready')
    if cfg.stage=='calib':
        total=0
        for i in range(0,cfg.count,cfg.batch):
            batch=x[i:min(i+cfg.batch,cfg.count)].clone()
            y=forward(qm,batch)
            total+=int(np.sum(y.argmax(1)==np.asarray(labels[i:i+len(batch)])))
            info('train calibration',i+len(batch),'of',cfg.count,'running predictions',total)
        q.export_quant_config()
        print('CALIB_CONFIG',str(folder/'quant_info.json'),flush=True)
        if not (folder/'quant_info.json').is_file():raise RuntimeError('missing quant_info')
        (folder/'ptq.json').write_text(json.dumps(dict(vars(cfg),nndct=pytorch_nndct.__version__,
            torch=torch.__version__,torchvision=torchvision.__version__,train_only=True),indent=2))
    else:
        prior=json.loads((folder/'ptq.json').read_text())
        if prior['policy']!=cfg.policy or prior['count']!=cfg.count:raise ValueError('mismatched PTQ policy')
        predictions=[]
        for i in range(cfg.extra_validation+1):
            # 逐图推理，最后一次 forward 保持 batch=1 方可导出部署图。
            y=forward(qm,x[i:i+1].clone())[0]
            predictions.append(dict(train_index_in_calibration=i,label=labels[i],predicted=int(y.argmax()),logits=y.tolist()))
            info('quant test on train',i,'predicted',int(y.argmax()),'label',labels[i])
        (folder/'sanity_train.json').write_text(json.dumps(predictions,indent=2))
        if source=='corrected_state.pt':
            predicted=np.load('train_preview_raw.npy',allow_pickle=False)
            if predicted.shape!=(128,19) or predicted.dtype!=np.int8:raise ValueError('preview data')
            actual=np.asarray([r['logits'] for r in predictions])
            test_fp=json.loads(Path('correction.json').read_text())['output_fix']
            diffs=actual*(2**test_fp)-predicted[:len(predictions)]
            info('official NNDCT versus host preview',int((diffs==0).sum()),'of',diffs.size,'max absolute difference',abs(diffs).max())
            if np.any(diffs):raise RuntimeError('VAI export differs from host preview')
        q.export_xmodel(output_dir=str(folder),deploy_check=False)
        if not list(folder.glob('*.xmodel')):raise RuntimeError('missing quantized XIR')
    info('complete',cfg.stage)

