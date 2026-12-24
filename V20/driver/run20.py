"""Benchmark core. Caller provides a fresh engine, images and integer references."""
import csv, json, math
import numpy as np


def require(value, why):
    if not value:
        raise ValueError(why)


def write(path, obj):
    with path.open("x",encoding="utf8") as f:
        json.dump(obj,f,allow_nan=False)


def evaluate(dev,z,images,selected,out,mhz,kind,seed,*,read_image):
    """Use a fresh engine, two warm-ups, and a caller-provided image reader."""
    require(len(images)>=2 and 0<len(selected)<=len(images), "invalid batch")
    require(kind in ("sample", "full", "stream") and mhz>0, "invalid test")
    require(all(0<=i<len(images) for i in selected), "bad index")
    from time import perf_counter as clock
    warm=[]; rows=[]; mat=np.zeros((19,19),np.int32)
    # For the resident throughput probe only, prepare encoded images in RAM,
    # record all the answers first, then compare outside the measured interval.
    stream=kind=='stream'
    buffers = [read_image(z,images[i][0]) for i in selected] if stream else []
    def assess(i, scores, d, buf, n):
        row,gold=images[i]
        y=int(row['label']);pred=int(scores.argmax())
        if scores.shape!=(19,) or scores.dtype!=np.int32 or not np.array_equal(scores,gold):
            write(out/'mismatches.json',[dict(path=row['path'],reference=gold.tolist(),
                                             actual=scores.tolist(),counters=d)])
            raise RuntimeError('Integer mismatch: '+row['path'])
        if n<=0:
            warm.append(dict(path=row['path'], ms=d['elapsed_ms'],exact=True))
            return
        ms=d.pop('elapsed_ms')
        require(d['frame']==n+2 and math.isfinite(ms) and ms>0, 'Sequence or timer failed')
        mat[y,pred]+=1
        preview=''
        record=dict(path=row['path'], source=row['source_path'], label=y, class_name=row['class_name'],
                    prediction=pred, reference_prediction=int(gold.argmax()),correct=int(pred==y),
                    prediction_equal=1, exact_scores=19, ms=ms, graph_ms=ms-d['preprocess_ms'],
                    pl_ms=d['cycles']/(1000*mhz),preview=preview,**d)
        record.update({f'logit_{j}':int(v) for j,v in enumerate(scores)})
        rows.append(record)
        if n==1 or n%100==0 or n==len(selected) or (kind=='sample' and n<=20):
            print(f'{n}/{len(selected)}  {ms:.3f} ms  PL {record["pl_ms"]:.3f} ms  19/19',flush=True)
    for i in [0,1]:
        b=read_image(z,images[i][0])
        assess(i,*dev.predict(b),b,i-1)
    if stream:
        start=clock()
        results=[dev.predict(b) for b in buffers]
        duration=clock()-start
        for n,(i,r) in enumerate(zip(selected,results),1):assess(i,*r,None,n)
    else:
        for n,i in enumerate(selected,1):
            b=read_image(z,images[i][0])
            assess(i,*dev.predict(b),b,n)
    require(len(rows)==len(selected),'short run')
    with (out/'predictions.csv').open('x',encoding='utf-8-sig',newline='') as f:
        writer=csv.DictWriter(f,fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    np.savetxt(out/'confusion_matrix.csv',mat,delimiter=',',fmt='%d')
    write(out/'mismatches.json',[])
    vals=sorted(r['ms'] for r in rows)
    n=len(rows)
    summary=dict(kind=kind,seed=seed,mhz=mhz,hardware_id='0x00200113',images=n,correct=int(mat.trace()),
        accuracy_pct=float(mat.trace())*100/n, exact_scores=19*n,score_count=19*n,mean_ms=sum(vals)/n,
        p95_ms=vals[math.ceil(.95*n)-1],p99_ms=vals[math.ceil(.99*n)-1],max_ms=max(vals),
        mean_parts={k:sum(r[k] for r in rows)/n for k in rows[0] if k.endswith('_ms')},
        preprocess=dev.preprocess_stats(),warmup=warm,packets=sum(r["packets"] for r in rows),passed=True)
    if stream:
        summary.update(wall_s=duration,serial_fps=n/duration)
        if dev._direct is not None:
            # Use the same order, encoded data and timing boundaries in both
            # probes. Score validation and file writes stay outside each timer.
            probes = (("overlap", dev.resident), ("dual", dev.resident_dual))
            for round_id, (name, method) in enumerate(probes, 1):
                data,elapsed=method(buffers)
                require(len(data)==n and math.isfinite(elapsed) and elapsed>0, "incomplete probe")
                obs=[]
                for j,((scores,stats),i) in enumerate(zip(data,selected)):
                    require(stats["frame"]==round_id*n+j+3 and scores.shape==(19,) and
                            scores.dtype==np.int32 and np.array_equal(scores,images[i][1]) and
                            np.array_equal(scores,results[j][0]),
                            f"{name} frame {j} did not match reference or serial run")
                    require(stats["slot"]==(j%2 if name=="dual" else 0), "wrong input arena")
                    obs.append(dict(index=j,frame=stats["frame"],scores=scores.tolist(),
                             slot=stats["slot"],latency_ms=stats["latency_ms"],copy_ms=stats["copy_ms"],
                             next_preprocess_ms=stats["following_ms"],next_flush_ms=stats["next_flush_ms"],
                             guard_ms=stats["guard_ms"],preprocess_ms=stats["preprocess_ms"],
                             flush_ms=stats["flush_ms"],readback_ms=stats["readback_ms"],
                             cycles=stats["cycles"],wait_ms=stats["wait_ms"],packets=stats["packets"],
                             read_words=stats["read_words"],write_words=stats["write_words"]))
                lat=sorted(r["latency_ms"] for r in obs)
                summary[name]=dict(images=n,exact_scores=n*19,wall_s=elapsed,fps=n/elapsed,
                    first_ms=obs[0]["latency_ms"],mean_latency_ms=sum(lat)/n,
                    p95_latency_ms=lat[math.ceil(n*.95)-1],max_latency_ms=lat[-1],
                    copy_ms_total=sum(r["copy_ms"] for r in obs),
                    gain_pct=100*(duration/elapsed-1))
                if name=="dual":
                    summary[name]["gain_vs_overlap_pct"]=100*(summary["overlap"]["wall_s"]/elapsed-1)
                write(out/(name+".json"),dict(summary=summary[name],frames=obs))
                print(name.upper(),summary[name],flush=True)
    return summary
