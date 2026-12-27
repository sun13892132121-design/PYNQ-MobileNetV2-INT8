// S7 对比首条带保留与大图全条带动态分配。两组均复用 S6 分段校验表。
// 映射只改变 CPU 读取路径。CRC 仍要接触每一个字节，DPU 的同步与复制也完整保留。
#include "../stream_s2.cpp"
#include <array>
#ifndef KQ_HOST_ONLY
#include <sys/mman.h>
#endif
#include "crc_join.hpp"

extern "C" int ks5_part(const uint8_t*,size_t,const int8_t*,size_t,int8_t*,size_t,unsigned,unsigned,unsigned,uint64_t*);

namespace {
constexpr size_t SDepth=12, SExtra=66, SMapMax=(256u<<20);
constexpr size_t SPrimary=2, SConsumer=3;
enum SField:size_t {
    ARRIVAL,OPENED,DUE,EPOCH,OFFER,PIECES,FUSED,KERNEL_END,MERGE_START,VERIFIED,JOBS
};
enum SHelper:size_t {CLAIM,WHO_PLUS_ONE,START,FINISH,OFFSET_CRC,SIZE_CRC,VALUE_CRC,HCOUNT};
static_assert(JOBS+8*size_t(HCOUNT)==SExtra,"unexpected helper layout");
enum Plan:int { REUSE=0,DYNAMIC=1 };

class SArchive {
    const uint8_t *base=nullptr;
    size_t bytes;
public:
    SArchive(const SArchive&)=delete;
    SArchive& operator=(const SArchive&)=delete;
    SArchive(int fd):bytes(qSize(fd)){
        require(bytes>0&&bytes<=SMapMax,"archive size not supported");
#ifdef KQ_HOST_ONLY
        base=file_data.data();
#else
        // 非预取的普通文件私有只读映射。映射建立和撤销都在整轮墙钟内。
        void* addr=::mmap(nullptr,bytes,PROT_READ,MAP_PRIVATE,fd,0);
        require(addr!=MAP_FAILED,"read-only file mapping failed");
        if(addr==nullptr){
            ::munmap(addr,bytes);
            throw std::runtime_error("empty file mapping");
        }
        base=static_cast<const uint8_t*>(addr);
#endif
    }
    const uint8_t* source(size_t offset,size_t n)const{
        require(offset<=bytes&&n<=bytes-offset,"archive bounds");
        require(base!=nullptr,"no mapping");
        return base+offset;
    }
    void close(){
#ifndef KQ_HOST_ONLY
        if(base){
            const auto status=::munmap(const_cast<uint8_t*>(base),bytes);
            base=nullptr;
            require(status==0,"unmap failed");
        }
#endif
    }
    ~SArchive(){
#ifndef KQ_HOST_ONLY
        if(base)::munmap(const_cast<uint8_t*>(base),bytes);
#endif
    }
};

struct SSlot:QSlot {
    size_t source=0;
    // next 为 0 表示尚未发布或已全部领取。大图动态模式首次发布 next==parts，
    // 表示 0 号条带可领，发放后从 1 持续递增，最后变回 0。
    unsigned parts=0,next=0,remaining=0;
};
struct STask {size_t i;unsigned part;};

struct SPool {
    std::mutex mutex;
    std::condition_variable cv;
    std::array<SSlot,SDepth> slots;
    std::array<bool,SPrimary> busy{{false,false}};
    size_t parked=0,retired=0;
    bool stop=false;
    std::exception_ptr error;
    uint64_t epoch=0;
    const uint64_t* index;
    const size_t count;
    const unsigned rate;
    const int plan;
    const JoinTable& join;
    uint64_t *timings,*extra;
    SPool(const uint64_t* rows,size_t n,unsigned hz,int p,const JoinTable& table,uint64_t* times,uint64_t* metadata)
       :index(rows),count(n),rate(hz),plan(p),join(table),timings(times),extra(metadata) {
    }
    void cancel(std::exception_ptr err){
        {
            std::lock_guard<std::mutex> lock(mutex);
            stop=true;
            if(!error)error=err;
        }
        cv.notify_all();
    }
    uint64_t tick(size_t i) const {
        return epoch+(rate?(UINT64_C(1000000000)*i)/rate:0);
    }
    unsigned strips(size_t size)const{
        if(size<=qLeadBytes)return 2;
        return 8;
    }
    // 上锁后调用。工作者 2 仅分担大图。工作者 3 是消费者，只能协作队首当前帧。
    bool helper(size_t worker,size_t i,STask& task){
        auto& s=slots[i%SDepth];
        if(!s.next || (worker>=SPrimary&&s.parts<=2) ||
           (worker==SConsumer&&i!=retired))return false;
        require(s.state==QSlot::FILLING && s.number==i && s.remaining &&
                s.next<=s.parts && s.parts<=8,"bad stripe assignment");
        const unsigned part=s.next==s.parts?0u:s.next;
        require(part || (plan==DYNAMIC && s.parts==8),"unreserved first stripe");
        s.next=part+1==s.parts?0u:part+1;
        auto* entry=extra+i*SExtra+JOBS+part*HCOUNT;
        entry[CLAIM]=qStamp();
        entry[WHO_PLUS_ONE]=worker+1;
        task={i,part};
        return true;
    }
    bool take(size_t worker,STask& task) {
        std::unique_lock<std::mutex> lock(mutex);
        for(;;){
            if(stop||retired==count)return false;
            const uint64_t now=qStamp();
            uint64_t wake=UINT64_MAX;
            const size_t last=std::min(count,retired+SDepth);
            for(size_t i=retired;i<last;i++){
                auto& s=slots[i%SDepth];
                if(helper(worker,i,task))return true;
                if(worker>=SPrimary||busy[worker]||s.state!=QSlot::FREE)continue;
                const uint64_t arrival=tick(i);
                if(now<arrival){wake=std::min(wake,arrival);continue;}
                const size_t size=index[3*i+1];
                const size_t limit=std::min(SDepth-1,(size+qLeadBytes-1)/qLeadBytes);
                if(i-retired>limit)continue;
                const uint64_t gate=i>limit?timings[(i-limit-1)*qFields+20]:epoch;
                const uint64_t due=std::max(gate,arrival);
                if(now<due){wake=std::min(wake,due);continue;}
                require(!s.remaining&&!s.next&&gate>=epoch,"slot retained");
                busy[worker]=true;
                s.number=i;s.state=QSlot::FILLING;s.source=worker;
                s.parts=s.remaining=strips(size);
                auto* t=timings+i*qFields;
                auto* m=extra+i*SExtra;
                t[14]=worker;t[15]=i-retired;t[16]=qStamp();t[17]=retired;
                m[ARRIVAL]=arrival;m[OPENED]=gate;m[DUE]=due;m[EPOCH]=epoch;m[PIECES]=s.parts;
                if(plan==REUSE||s.parts<=2){
                    m[JOBS+CLAIM]=t[16];m[JOBS+WHO_PLUS_ONE]=worker+1;
                }
                m[FUSED]=s.parts<=2?0:2;
                task={i,8};return true; // 8 表示领取整帧索引。条带编号只能是 0 到 7。
            }
            if(wake==UINT64_MAX)cv.wait(lock);
            else{
                const uint64_t now2=qStamp();
                if(wake>now2)cv.wait_for(lock,std::chrono::nanoseconds(wake-now2));
            }
        }
    }
    void done(size_t i) {
        std::unique_lock<std::mutex> lock(mutex);
        if(stop)return;
        auto& s=slots[i%SDepth];
        require(s.number==i&&s.state==QSlot::FILLING&&s.remaining,"stripe owner lost");
        if(--s.remaining)return;
        auto* m=extra+i*SExtra;
        auto* t=timings+i*qFields;
        require(!s.next&&m[PIECES]==s.parts,"incomplete frame");
        // 最后一方已取得其他条带的发布，其他帧可继续调度。在 CRC 通过之前状态始终为 FILLING。
        lock.unlock();
        uint64_t latest=0;
        std::array<size_t,8> sequence{};
        for(unsigned k=0;k<s.parts;k++){
            const auto end=m[JOBS+k*HCOUNT+FINISH];
            require(end!=0,"incomplete stripe");
            latest=std::max(latest,end);
            sequence[k]=JOBS+k*HCOUNT;
        }
        m[KERNEL_END]=latest;
        if(m[FUSED]){
            m[MERGE_START]=qStamp();
            // 按实际文件段升序拼接。底向上 BMP 的条带编号与原始字节顺序相反。
            // 仅接收 [0,n) 的无重无漏分段，不能将乱序的完成时间用作拼接顺序。
            for(unsigned j=1;j<s.parts;j++){
                const size_t pos=sequence[j];
                unsigned u=j;
                while(u>0&&m[sequence[u-1]+OFFSET_CRC]>m[pos+OFFSET_CRC]){
                    sequence[u]=sequence[u-1];--u;
                }
                sequence[u]=pos;
            }
            size_t cursor=0;
            uint32_t combined=0;
            const size_t n=index[3*i+1];
            for(unsigned j=0;j<s.parts;j++){
                const auto* part=m+sequence[j];
                const auto bytes=part[SIZE_CRC];
                require(part[OFFSET_CRC]==cursor && bytes>0 && bytes<=n-cursor &&
                        part[VALUE_CRC]<=UINT32_MAX,"non-contiguous CRC segments");
                const auto digest=static_cast<uint32_t>(part[VALUE_CRC]);
                if(j==0)combined=digest;
                else require(join.combine(combined,digest,bytes,combined),"unsupported CRC range");
                cursor+=static_cast<size_t>(bytes);
            }
            require(cursor==n && combined==index[3*i+2],"CRC differs");
            t[18]=combined;
            m[VERIFIED]=qStamp();
            t[3]=m[VERIFIED];
        }else{
            m[VERIFIED]=t[2];
            t[3]=latest;
        }
        lock.lock();
        if(stop)return;
        t[19]=qStamp();s.state=QSlot::READY;
        busy[s.source]=false;
        lock.unlock();
        cv.notify_all();
    }
};

void runScheduled(int fd,const uint64_t* index,size_t count,unsigned rate,int policy,
                  const int8_t* lut,Context* ctx,NotifyFn notify,
                  int8_t* output,uint64_t* times,uint64_t* metadata,uint64_t* events){
    SArchive archive(fd);
    events[1]=qStamp();
    JoinTable table;
    table.prepare();
    events[2]=qStamp();
    SPool pool(index,count,rate,policy,table,times,metadata);
    const size_t nthreads=3;
    auto work=[&](STask job){
        const size_t i=job.i;
        auto& slot=pool.slots[i%SDepth];
        const auto* row=index+3*i;
        const size_t n=row[1];
        auto* t=times+i*qFields;
        auto* m=metadata+i*SExtra;
        if(job.part==8)t[0]=qStamp();
        const uint8_t* pixels=archive.source(row[0],n);
        if(job.part==8){
            t[1]=qStamp();
            const bool shared=policy==DYNAMIC&&n>qLeadBytes;
            if(!m[FUSED]){
                const auto crc=qArm(pixels,n);
                require(crc==row[2],"CRC differs");
                t[2]=qStamp();t[18]=crc;
            }else t[2]=t[1]; // 串行 CRC 为零，实际终点必须查 VERIFIED。
            {
                std::lock_guard<std::mutex> lock(pool.mutex);
                if(pool.stop)return;
                require(slot.remaining==slot.parts&&!slot.next,"duplicate offer");
                m[OFFER]=qStamp();
                slot.next=shared?slot.parts:1u;
            }
            pool.cv.notify_all();
            // 共享发布之后不再解引用原槽。工人重新从头领取，避免已通知而未运行时占用条带。
            if(shared)return;
            job.part=0;
        }
        auto* task=m+JOBS+job.part*HCOUNT;
        task[START]=qStamp();
        require(ks5_part(pixels,n,lut,768,slot.image.data(),kInput,job.part,slot.parts,
                         static_cast<unsigned>(m[FUSED]),task+OFFSET_CRC)==1,"stripe preparation failed");
        task[FINISH]=qStamp();
        pool.done(i);
    };
    auto input=[&](size_t worker){
        try{
            {
                std::unique_lock<std::mutex> lock(pool.mutex);
                ++pool.parked;
                pool.cv.notify_all();
                pool.cv.wait(lock,[&]{return pool.stop||pool.epoch!=0;});
                if(pool.stop)return;
            }
            STask job{};
            while(pool.take(worker,job))work(job);
        }catch(...){pool.cancel(std::current_exception());}
    };
    std::array<std::thread,3> threads;
    try{
        for(size_t j=0;j<nthreads;j++)threads[j]=std::thread(input,j);
        {
            std::unique_lock<std::mutex> lock(pool.mutex);
            pool.cv.wait(lock,[&]{return pool.stop||pool.parked==nthreads;});
            pool.epoch=qStamp();
        }
        pool.cv.notify_all();
        for(size_t i=0;i<count;i++){
            auto& s=pool.slots[i%SDepth];
            {
                std::unique_lock<std::mutex> lock(pool.mutex);
                // 只在必须等待当前帧时协作，随时允许输入线程抢先领取。无保留条带。
                while(!pool.stop&&s.state!=QSlot::READY){
                    STask job{};
                    if(pool.helper(SConsumer,i,job)){
                        lock.unlock();
                        work(job);
                        lock.lock();
                    }else pool.cv.wait(lock);
                }
                if(pool.stop)break;
                require(s.number==i&&pool.retired==i&&!s.remaining,"frame order");
            }
            qInfer(ctx,s,i,output+i*kOutput,times+i*qFields,notify);
            {
                std::lock_guard<std::mutex> lock(pool.mutex);
                times[i*qFields+20]=qStamp();
                s.state=QSlot::FREE;
                ++pool.retired;
            }
            pool.cv.notify_all();
        }
    }catch(...){pool.cancel(std::current_exception());}
    events[3]=qStamp();
    for(auto& thread:threads)if(thread.joinable())thread.join();
    events[4]=qStamp();
    if(pool.error)std::rethrow_exception(pool.error);
    require(pool.retired==count,"scheduled stream incomplete");
    events[5]=qStamp();
    archive.close();
    events[6]=qStamp();
}
} // namespace

extern "C" {
uint32_t ks7_abi()noexcept {
#ifdef KQ_HOST_ONLY
    return 0u;
#else
    return 0x26070066u;
#endif
}
int ks7_stream(int fd,const uint64_t* index,size_t elements,unsigned rate,int policy,
               PrepFn prepare,const int8_t* lut,size_t lut_n,Context* ctx,NotifyFn notify,
               int8_t* output,size_t nout,uint64_t* times,size_t nt,
               uint64_t* extra,size_t ne,uint64_t* events,size_t slots,char* msg,size_t cap)noexcept {
    try{
        const auto entered=qStamp();
        qCheck(fd,index,elements);
        const size_t count=elements/3;
        require(qHasCRC() && (!rate||(rate>=25&&rate<=500)) &&
                policy>=REUSE && policy<=DYNAMIC && events && slots==8 && prepare && lut && lut_n==768 &&
                ctx && notify && output && nout==count*kOutput &&
                times && nt==qFields*count && extra && ne==SExtra*count,"bad s7 arguments");
        std::fill_n(extra,ne,0u);
        events[0]=entered;
        runScheduled(fd,index,count,rate,policy,lut,ctx,notify,output,times,extra,events);
        events[7]=qStamp();
        return 0;
    }catch(const std::exception& e){error(msg,cap,e.what());}
     catch(...){error(msg,cap,"s7 error");}
    return -1;
}
}
