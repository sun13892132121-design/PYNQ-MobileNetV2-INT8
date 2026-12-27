"""用原始单调时钟量化连续超时。只分析已测的实际帧，不改动执行顺序与截止时间。"""
from audit_s3 import HERE,BENCH,BASES,read,read_rows,sha,require,np,json


def classify(rows,budget=8000000):
    """按本帧开始前已知的有序消费约束，计算上一回调对下一帧的阻塞下界。"""
    prior=0
    rows_out=[]
    windows=[]
    run=None
    for i,r in enumerate(rows):
        origin=int(r['arrival_ns'])
        callback=int(r['end_ns'])
        begin=int(r['call_start_ns'])
        delivered=int(r['released_ns'])
        prep=int(r['prepared_ns'])
        prefix=max(0,prior-origin)
        local=begin-max(prior,origin)
        tail=callback-begin
        total=callback-origin
        require(r['origin_ns']==r['arrival_ns'] and min(prefix,local,tail)>=0 and
                prefix+local+tail==total and prior<=begin and prep<=begin,'节拍与回调分解')
        prior=delivered
        if total<=budget:
            run=None
            continue
        if run is None:
            run=dict(first=i,size_bytes=int(r['payload_bytes']),n=0,worst_ms=0)
            windows.append(run)
        run['n']+=1
        run['worst_ms']=max(run['worst_ms'],total/1e6)
        rows_out.append(dict(index=i,start=run['first'],bytes=int(r['payload_bytes']),
            predecessor_ms=prefix/1e6,other_before_call_ms=local/1e6,call_to_callback_ms=tail/1e6,
            total_ms=total/1e6,blocked=prefix+tail>budget,
            input_alone=int(r['prepared_ns'])-int(r['start_ns'])+tail>budget))
    return dict(count=len(rows_out),blocks=len(windows),longest=max([x['n'] for x in windows]+[0]),
                triggered_by_large=sum(x['size_bytes']>220000 for x in windows),
                big=sum(x['bytes']>220000 for x in rows_out),blocked=sum(x['blocked'] for x in rows_out),
                late_without_upstream_or_block_margins=sum(x['input_alone'] for x in rows_out),
                rows=rows_out,windows=windows)


def main():
    report=read(HERE/'audit/s3_full1.json')
    output={}
    for plan in BASES:
        mode=plan+'_250'
        traces=[]
        for row in report['passes']:
            if row['mode']!=mode:
                continue
            p=BENCH/'s3_full1'/(mode+'_'+str(row['trial']))/'frames.csv'
            require(sha(p)==row['csv_sha256'],'帧表摘要')
            traces.append(classify(read_rows(p)))
        count={k:sum(t[k] for t in traces) for k in ('count','blocks','triggered_by_large','big','blocked',
                                                      'late_without_upstream_or_block_margins')}
        count['longest']=max(x['longest'] for x in traces)
        require(count['count']==report['pooled'][mode]['over_ms']['8'],'总超时次数')
        output[mode]=dict(counts=count,trials=traces)
        print(mode,count)
    raw=(json.dumps(output,ensure_ascii=False,indent=2,allow_nan=False)+'\n').encode('utf8')
    output=HERE/'audit/late.json'
    if output.exists():require(output.read_bytes()==raw,'历史分析不同')
    else:output.write_bytes(raw)


if __name__=='__main__':
    main()
