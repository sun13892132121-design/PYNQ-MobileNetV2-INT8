"""Create only the approved VART runners, sample Linux CMA, close before return. No inference."""
from pathlib import Path
import argparse,json,time,uuid
from dpu_runtime import DpuRunner
from research_runtime import HERE


# 〔原第 8 行〕预检入口只创建和释放指定模型的所有运行器，不运行测试图，也不替换硬件应用。
# 用于先确认兼容性和连续内存余量。
def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--model',choices=['v5s','v8n'],required=True)
    args=p.parse_args()
    # 〔原第 12 行〕每次预检使用新目录，便于复查机器资源状态。项目硬件锁由 DpuRunner 获取，
    # 已有任务运行时拒绝抢占。
    where=HERE/'results'/('probe_'+args.model+'_'+uuid.uuid4().hex[:8])
    where.mkdir(parents=True,exist_ok=False)
    t0=time.perf_counter()
    # 〔原第 15 行〕运行器创建将读取 XIR 配置、核对实板信息和逐段分配内存。
    # 即使后续记录步骤失败也必须进入清理分支。
    runner=DpuRunner(args.model)
    try:
        startup_ms=1000.*(time.perf_counter()-t0)
    finally:
        runner.close()
    # 〔原第 20 行〕持久化启动时间和各阶段 CmaFree。前后差值包含驱动分配和同时存在的其他系统活动，
    # 禁止当作准确的片上 BRAM 占用。
    info=dict(runner.info,startup_ms=startup_ms)
    (where/'probe.json').write_text(json.dumps(info,indent=2),encoding='utf-8')
    print('PROBE_DONE',args.model,'time ms',round(startup_ms,3),'CMA change bytes',
          info['memory_log'][0]['CmaFree']-info['memory_log'][-1]['CmaFree'],where,flush=True)


if __name__=='__main__':main()
