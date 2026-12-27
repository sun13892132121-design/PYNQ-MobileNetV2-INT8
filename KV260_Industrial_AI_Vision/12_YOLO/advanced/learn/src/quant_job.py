"""PTQ entry point. Run only inside the isolated Vitis AI 3.0 PyTorch CPU VM."""
import argparse, hashlib, json, sys, time
from pathlib import Path

import numpy as np
import torch
from graph import load_core,expected_output_shapes,output_names

START=time.monotonic()
def info(*args):
    print('KVI_YOLO',round(time.monotonic()-START,2),*args,flush=True)


# 〔原第 14 行〕离线 CPU 执行入口。校准和推理测试使用不同进程，每次都复核工作目录中文件的摘要，
# 防止换错参数、脚本或输入。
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
    # 〔原第 25 行〕输入储存为连续 NHWC 的 uint8 矩阵。一个作业有 count 张训练图和 1
    # 张留出的公开测试图，绝不能把最后一张加入统计更新。
    size=config['size']
    inputs=np.load('input.npy',allow_pickle=False)
    count=config['calibration_count']
    assert inputs.dtype==np.uint8 and inputs.shape==(count+1,size,size,3)
    # 〔原第 29 行〕NNDCT 的 PyTorch 模型使用 NCHW float32。将 0…255 像素除以 255，不能提前按 DPU
    # 输入 fix 再量化一次。
    x=torch.from_numpy(inputs.transpose(0,3,1,2).copy()).float()/255.
    model,meta=load_core('.',config['activation'])
    expect=expected_output_shapes(meta,size)
    names=output_names(meta)
    info('start',mode,sys.version.split()[0],torch.__version__,np.__version__,meta['family'],x.shape)
    # 〔原第 34 行〕每次前向后检查头数、各尺度尺寸和有限值。对 NumPy 输出用 copy 固定快照，
    # 避免下次运行时共享缓冲覆盖。
    def checked(net,batch):
        with torch.no_grad():ret=net(batch)
        if not isinstance(ret,(tuple,list)):raise ValueError('expected multiple outputs')
        if [tuple(t.shape) for t in ret]!=expect:raise ValueError('unexpected output shape')
        if not all(bool(torch.isfinite(t).all()) for t in ret):raise ValueError('non-finite output')
        return [t.detach().cpu().numpy().copy() for t in ret]
    # 〔原第 40 行〕正式校准前用第一张训练图运行浮点模型，记录输出头形状和值域，
    # 可区分结构错误和量化后异常。
    if mode=='calib':
        first=checked(model,x[:1])
        info('fp32 outputs',[(list(t.shape),float(t.min()),float(t.max())) for t in first])
    from pytorch_nndct.apis import torch_quantizer
    from nndct_shared.utils import option_util
    # Disable cross-layer equalization for the first route to preserve the supplied graph.
    # 〔原第 46 行〕关闭跨层均衡，将实验变量限制在当前量化策略、分支和激活上。默认行为依赖 Vitis AI
    # 版本，必须把版本和选项一同归档。
    option_util.set_option_value('nndct_equalization',False)
    # 〔原第 47 行〕初始化 8 位量化器。x[:1] 只提供 batch 1 的示例输入形状，
    # 量化配置来自下面循环处理的全部校准图。
    qt=torch_quantizer(mode,model,(x[:1].clone(),),bitwidth=8,device=torch.device('cpu'),output_dir=str(folder))
    qnet=qt.quant_model.eval()
    info('quantized graph ready')
    # 〔原第 50 行〕calib 阶段遍历训练图，观察激活并导出 quant_info.json。没有配置档就停止，
    # 不能直接切换到测试模式。
    if mode=='calib':
        for i in range(count):
            y=checked(qnet,x[i:i+1].clone())
            info('calib',i+1,'of',count,config['images'][i]['id'])
        qt.export_quant_config()
        if not (folder/'quant_info.json').exists():raise RuntimeError('missing calibration stats')
    elif mode=='test':
        # Last image was excluded from calibration. Keep a reference for board output validation.
        # 〔原第 58 行〕test 阶段取留出图，按 p8/p16/p32 或 box8/cls8 等名字保存全部浮点参考。VAI 输出
        # XIR 图后还必须编译成目标 DPU 指令。
        y=checked(qnet,x[count:count+1].clone())
        np.savez_compressed('out/reference.npz',**dict(zip(names,y)))
        info('test',config['images'][-1]['id'],[(name,float(a.min()),float(a.max())) for name,a in zip(names,y)])
        # 〔原第 61 行〕这里只生成量化 xmodel，尚未得到板端可直接部署的已编译文件。显式 gate 补充逻辑见
        # 06_Vitis_AI 的独立导出源码。
        qt.export_xmodel(output_dir=str(folder),deploy_check=False)
        if not list(folder.glob('*.xmodel')):raise RuntimeError('missing xmodel')
    info('done',mode)


if __name__=='__main__':
    cli=argparse.ArgumentParser(description=__doc__)
    cli.add_argument('mode',choices=['calib','test'])
    run(cli.parse_args().mode)
