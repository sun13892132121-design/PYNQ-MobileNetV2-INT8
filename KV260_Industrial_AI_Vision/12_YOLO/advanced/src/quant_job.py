"""PTQ entry point. Run only inside the isolated Vitis AI 3.0 PyTorch CPU VM."""
import argparse, hashlib, json, sys, time
from pathlib import Path

import numpy as np
import torch
from graph import load_core,expected_output_shapes,output_names

START=time.monotonic()
def info(*args):
    print('KVI_YOLO',round(time.monotonic()-START,2),*args,flush=True)


def run(mode):
    config=json.loads(Path('job.json').read_text(encoding='utf-8'))
    for f,h in config['digests'].items():
        if hashlib.sha256(Path(f).read_bytes()).hexdigest()!=h:
            raise RuntimeError('input checksum mismatch '+f)
    folder=Path('out/quant')
    folder.mkdir(exist_ok=True,parents=True)
    Path('out/job.json').write_text(json.dumps(config,indent=2))
    torch.set_num_threads(1)
    torch.set_num_interop_threads(1)
    torch.manual_seed(20261226)
    size=config['size']
    inputs=np.load('input.npy',allow_pickle=False)
    count=config['calibration_count']
    assert inputs.dtype==np.uint8 and inputs.shape==(count+1,size,size,3)
    x=torch.from_numpy(inputs.transpose(0,3,1,2).copy()).float()/255.
    model,meta=load_core('.',config['activation'])
    expect=expected_output_shapes(meta,size)
    names=output_names(meta)
    info('start',mode,sys.version.split()[0],torch.__version__,np.__version__,meta['family'],x.shape)
    def checked(net,batch):
        with torch.no_grad():ret=net(batch)
        if not isinstance(ret,(tuple,list)):raise ValueError('expected multiple outputs')
        if [tuple(t.shape) for t in ret]!=expect:raise ValueError('unexpected output shape')
        if not all(bool(torch.isfinite(t).all()) for t in ret):raise ValueError('non-finite output')
        return [t.detach().cpu().numpy().copy() for t in ret]
    if mode=='calib':
        first=checked(model,x[:1])
        info('fp32 outputs',[(list(t.shape),float(t.min()),float(t.max())) for t in first])
    from pytorch_nndct.apis import torch_quantizer
    from nndct_shared.utils import option_util
    # Disable cross-layer equalization for the first route to preserve the supplied graph.
    option_util.set_option_value('nndct_equalization',False)
    qt=torch_quantizer(mode,model,(x[:1].clone(),),bitwidth=8,device=torch.device('cpu'),output_dir=str(folder))
    qnet=qt.quant_model.eval()
    info('quantized graph ready')
    if mode=='calib':
        for i in range(count):
            y=checked(qnet,x[i:i+1].clone())
            info('calib',i+1,'of',count,config['images'][i]['id'])
        qt.export_quant_config()
        if not (folder/'quant_info.json').exists():raise RuntimeError('missing calibration stats')
    elif mode=='test':
        # Last image was excluded from calibration. Keep a reference for board output validation.
        y=checked(qnet,x[count:count+1].clone())
        np.savez_compressed('out/reference.npz',**dict(zip(names,y)))
        info('test',config['images'][-1]['id'],[(name,float(a.min()),float(a.max())) for name,a in zip(names,y)])
        qt.export_xmodel(output_dir=str(folder),deploy_check=False)
        if not list(folder.glob('*.xmodel')):raise RuntimeError('missing xmodel')
    info('done',mode)


if __name__=='__main__':
    cli=argparse.ArgumentParser(description=__doc__)
    cli.add_argument('mode',choices=['calib','test'])
    run(cli.parse_args().mode)
