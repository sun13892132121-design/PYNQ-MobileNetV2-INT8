// s4 只读取已核对的 ZIP 普通文件。与 s3 相同的准入时钟、队列深度和回调顺序。
// 映射只改变 CPU 读取路径。CRC 仍要接触每一个字节，DPU 的同步与复制也完整保留。
#include "../stream_s2.cpp"
#include <array>
#ifndef KQ_HOST_ONLY
#include <sys/mman.h>
#endif

extern "C" int ks4_part(const uint8_t*,size_t,const int8_t*,size_t,int8_t*,size_t,unsigned,unsigned);

namespace {
constexpr size_t SDepth=12, SExtra=20, SMapMax=(256u<<20);
constexpr size_t SPrimary=2, SConsumer=3;
enum SField:size_t {
    ARRIVAL,OPENED,DUE,EPOCH,OFFER,PIECES,PRIMARY_START,PRIMARY_DONE,HELPERS
};
enum SHelper:size_t {CLAIM,WHO_PLUS_ONE,START,FINISH,HCOUNT};
static_assert(HELPERS+3*size_t(HCOUNT)==SExtra,"unexpected helper layout");
enum Plan:int { PAIR=0,MAPPED=1,TRIPLE=2,ASSIST=3 };

class SArchive {
    const uint8_t *base=nullptr;
    size_t bytes;
public:
    SArchive(const SArchive&)=delete;
    SArchive& operator=(const SArchive&)=delete;
    SArchive(int fd,int policy):bytes(qSize(fd)){
        require(bytes>0&&bytes<=SMapMax,"archive size not supported");
        if(policy==PAIR)return;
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
    const uint8_t* source(const std::vector<uint8_t>& target,size_t offset,size_t n)const{
        require(offset<=bytes&&n<=bytes-offset,"archive bounds");
        if(base)return base+offset;
        require(n<=target.size(),"reader buffer bounds");
        return target.data();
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
    // next==0 表示尚未通过 CRC，或全部条带已被领取。
    unsigned parts=0,next=0,remaining=0;
};
struct STask {size_t i;unsigned part;};

struct SPool {
    std::mutex mutex;
    std::condition_variable cv;
    std::array<SSlot,SDepth> slots;
    std::array<std::vector<uint8_t>,SPrimary> bytes;
    std::array<bool,SPrimary> busy{{false,false}};
    size_t parked=0,retired=0;
    bool stop=false;
    std::exception_ptr error;
    uint64_t epoch=0;
    const uint64_t* index;
    const size_t count;
    const unsigned rate;
    const int plan;
    uint64_t *timings,*extra;
    SPool(size_t capacity,const uint64_t* rows,size_t n,unsigned hz,int p,uint64_t* times,uint64_t* metadata)
       :index(rows),count(n),rate(hz),plan(p),timings(times),extra(metadata) {
        if(plan==PAIR)for(auto& b:bytes)b.resize(capacity);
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
        if(size<=qLeadBytes||plan<=MAPPED)return 2;
        return plan==TRIPLE?3u:4u;
    }
    // 上锁后调用。工作者 2 仅分担大图。工作者 3 是消费者，只能协作队首当前帧。
    bool helper(size_t worker,size_t i,STask& task){
        auto& s=slots[i%SDepth];
        if(!s.next || (worker>=SPrimary&&s.parts<=2) ||
           (worker==SConsumer&&(i!=retired||plan!=ASSIST)))return false;
        require(s.state==QSlot::FILLING && s.number==i && s.remaining &&
                s.next<s.parts && s.parts<=4,"bad stripe assignment");
        const unsigned part=s.next;
        if(++s.next==s.parts)s.next=0;
        auto* entry=extra+i*SExtra+HELPERS+(part-1)*HCOUNT;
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
                task={i,0};return true;
            }
            if(wake==UINT64_MAX)cv.wait(lock);
            else{
                const uint64_t now2=qStamp();
                if(wake>now2)cv.wait_for(lock,std::chrono::nanoseconds(wake-now2));
            }
        }
    }
    void done(size_t i) {
        {
            std::lock_guard<std::mutex> lock(mutex);
            if(stop)return;
            auto& s=slots[i%SDepth];
            require(s.number==i&&s.state==QSlot::FILLING&&s.remaining,"stripe owner lost");
            if(--s.remaining==0){
                auto* m=extra+i*SExtra;
                auto* t=timings+i*qFields;
                require(!s.next&&m[PRIMARY_DONE],"incomplete frame");
                t[3]=m[PRIMARY_DONE];
                for(unsigned k=1;k<s.parts;k++){
                    const auto end=m[HELPERS+(k-1)*HCOUNT+FINISH];
                    require(end!=0,"incomplete stripe");
                    t[3]=std::max(t[3],end);
                }
                t[19]=qStamp();
                s.state=QSlot::READY;
                busy[s.source]=false;
            }
        }
        cv.notify_all();
    }
};

void runScheduled(int fd,const uint64_t* index,size_t count,size_t capacity,unsigned rate,int policy,
                  const int8_t* lut,Context* ctx,NotifyFn notify,
                  int8_t* output,uint64_t* times,uint64_t* metadata){
    SArchive archive(fd,policy);
    SPool pool(capacity,index,count,rate,policy,times,metadata);
    const size_t nthreads=policy>=TRIPLE?3:2;
    auto work=[&](STask job){
        const size_t i=job.i;
        auto& slot=pool.slots[i%SDepth];
        auto& buf=pool.bytes[slot.source];
        const auto* row=index+3*i;
        const size_t n=row[1];
        auto* t=times+i*qFields;
        auto* m=metadata+i*SExtra;
        if(job.part==0){
            t[0]=qStamp();
            if(policy==PAIR)qRead(fd,buf.data(),n,row[0]);
        }
        const uint8_t* pixels=archive.source(buf,row[0],n);
        if(job.part==0){
            t[1]=qStamp();
            const auto crc=qArm(pixels,n);
            require(crc==row[2],"CRC differs");
            t[2]=qStamp();t[18]=crc;
            {
                std::lock_guard<std::mutex> lock(pool.mutex);
                if(pool.stop)return;
                require(slot.remaining==slot.parts&&!slot.next,"duplicate offer");
                m[OFFER]=qStamp();
                slot.next=1;
            }
            pool.cv.notify_all();
        }
        const size_t lo=job.part?HELPERS+(job.part-1)*HCOUNT+START:size_t(PRIMARY_START);
        m[lo]=qStamp();
        require(ks4_part(pixels,n,lut,768,slot.image.data(),kInput,job.part,slot.parts)==1,
                "stripe preparation failed");
        m[lo+1]=qStamp();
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
    for(auto& thread:threads)if(thread.joinable())thread.join();
    if(pool.error)std::rethrow_exception(pool.error);
    require(pool.retired==count,"scheduled stream incomplete");
    archive.close();
}
} // namespace

extern "C" {
uint32_t ks4_abi()noexcept {
#ifdef KQ_HOST_ONLY
    return 0u;
#else
    return 0x26040020u;
#endif
}
int ks4_stream(int fd,const uint64_t* index,size_t elements,unsigned rate,int policy,
               PrepFn prepare,const int8_t* lut,size_t lut_n,Context* ctx,NotifyFn notify,
               int8_t* output,size_t nout,uint64_t* times,size_t nt,
               uint64_t* extra,size_t ne,char* msg,size_t cap)noexcept {
    try{
        const size_t capacity=qCheck(fd,index,elements),count=elements/3;
        require(qHasCRC() && (!rate||(rate>=25&&rate<=500)) &&
                policy>=PAIR && policy<=ASSIST && prepare && lut && lut_n==768 &&
                ctx && notify && output && nout==count*kOutput &&
                times && nt==qFields*count && extra && ne==SExtra*count,"bad s4 arguments");
        std::fill_n(extra,ne,0u);
        runScheduled(fd,index,count,capacity,rate,policy,lut,ctx,notify,output,times,extra);
        return 0;
    }catch(const std::exception& e){error(msg,cap,e.what());}
     catch(...){error(msg,cap,"s4 error");}
    return -1;
}
}
