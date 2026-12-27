"""Optional Windows host resource guard. Wait for idle capacity, only lower this process's priority."""
import os,time
import psutil


# 〔原第 6 行〕只读查询当前可用内存与正在运行的 Vivado、仿真进程工作集。采样仅用于调度，不终止、
# 不改变其他项目进程。
def sample():
    available=psutil.virtual_memory().available>>20
    vivado=[]
    for p in psutil.process_iter(['name','memory_info']):
        name=(p.info.get('name') or '').lower()
        mem=p.info.get('memory_info')
        if name.startswith(('vivado','xvlog','xsim')) and mem is not None:
            vivado.append((name,mem.rss>>20))
    return available,vivado


# 〔原第 17 行〕重型实验在循环内也检查余量。达到边界时停在可恢复节点，
# 避免在硬件实现同时进行时耗尽内存。
def check(limit=2560):
    available=psutil.virtual_memory().available>>20
    if available<limit:
        raise RuntimeError(f'host memory budget reached ({available} MiB available), release experiment')


# 〔原第 23 行〕要求连续一段时间满足可用内存阈值。单次短暂空闲可能由换页造成，
# 不能作为可长期运行的充分依据。
def wait_ready(limit=3500,window=30,timeout=600):
    # No effect on unrelated processes or the system power plan.
    if os.name=='nt':
        try:psutil.Process().nice(psutil.BELOW_NORMAL_PRIORITY_CLASS)
        except psutil.Error:pass
    start=time.monotonic()
    elapsed=0.
    good_since=None
    while elapsed<=timeout:
        # 〔原第 32 行〕使用单调钟计算等待时间和稳定窗口。资源再次低于门限时重置起点，超时后明确报错。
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
