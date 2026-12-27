"""Create only the approved VART runners, sample Linux CMA, close before return. No inference."""
from pathlib import Path
import argparse,json,time,uuid
from dpu_runtime import DpuRunner
from research_runtime import HERE


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--model',choices=['v5s','v8n'],required=True)
    args=p.parse_args()
    where=HERE/'results'/('probe_'+args.model+'_'+uuid.uuid4().hex[:8])
    where.mkdir(parents=True,exist_ok=False)
    t0=time.perf_counter()
    runner=DpuRunner(args.model)
    try:
        startup_ms=1000.*(time.perf_counter()-t0)
    finally:
        runner.close()
    info=dict(runner.info,startup_ms=startup_ms)
    (where/'probe.json').write_text(json.dumps(info,indent=2),encoding='utf-8')
    print('PROBE_DONE',args.model,'time ms',round(startup_ms,3),'CMA change bytes',
          info['memory_log'][0]['CmaFree']-info['memory_log'][-1]['CmaFree'],where,flush=True)


if __name__=='__main__':main()
