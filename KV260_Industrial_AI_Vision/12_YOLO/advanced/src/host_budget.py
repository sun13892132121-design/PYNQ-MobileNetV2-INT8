"""Optional Windows host resource guard. Wait for idle capacity, only lower this process's priority."""
import os,time
import psutil


def sample():
    available=psutil.virtual_memory().available>>20
    vivado=[]
    for p in psutil.process_iter(['name','memory_info']):
        name=(p.info.get('name') or '').lower()
        mem=p.info.get('memory_info')
        if name.startswith(('vivado','xvlog','xsim')) and mem is not None:
            vivado.append((name,mem.rss>>20))
    return available,vivado


def check(limit=2560):
    available=psutil.virtual_memory().available>>20
    if available<limit:
        raise RuntimeError(f'host memory budget reached ({available} MiB available), release experiment')


def wait_ready(limit=3500,window=30,timeout=600):
    # No effect on unrelated processes or the system power plan.
    if os.name=='nt':
        try:psutil.Process().nice(psutil.BELOW_NORMAL_PRIORITY_CLASS)
        except psutil.Error:pass
    start=time.monotonic()
    elapsed=0.
    good_since=None
    while elapsed<=timeout:
        available,runs=sample()
        now=time.monotonic()
        elapsed=now-start
        if available<limit:
            good_since=None
        elif good_since is None:
            good_since=now
        kept=0. if good_since is None else now-good_since
        print('HOST_BUDGET',round(elapsed,1),'s',available,'MiB available',
              'Vivado RSS MiB',runs,'stable',round(kept,1),'s',flush=True)
        if kept>=window:return
        time.sleep(5)
    raise RuntimeError('host busy, no model was loaded')


if __name__=='__main__':wait_ready()
