// s3 将两个输入线程既用于准备不同图片，也允许它们分担同一帧的两段输出行。
// 若指定 rate，完整图像只在绝对节拍到达后才能读取。节拍来自模拟源，不能当作现场相机。
// 沿用 s2 的 21 个时间与校验字段和相同的单消费者 RunnerExt 调用，不改 s2。
#include "../stream_s2.cpp"
#include <array>

extern "C" int ks3_part(const uint8_t*,size_t,const int8_t*,size_t,int8_t*,size_t,unsigned);

namespace {
constexpr size_t SDepth=12, SExtra=11;
constexpr uint64_t SDelay=2000000;
enum SField: size_t {
    ARRIVAL, OPENED, DUE, PRIMARY_START, PRIMARY_DONE, SECOND_CLAIM,
    SECOND_OWNER_PLUS_ONE, SECOND_START, SECOND_DONE, OFFER, EPOCH
};
static_assert(EPOCH+1==SExtra,"incorrect event width");
enum Plan:int { ORIGINAL=0, STRIPE=1, DEFER=2 };

struct SSlot:QSlot {
    size_t source=0;
    bool second_offered=false;
    int remaining=0;
};

struct STask {
    size_t i;
    bool second;
};

struct SPool {
    std::mutex mutex;
    std::condition_variable cv;
    std::array<SSlot,SDepth> slots;
    // 原始字节在两方都完成后才可复用。对象在线程 join 后销毁，即使提前失败也不悬空。
    std::array<std::vector<uint8_t>,2> bytes;
    std::array<bool,2> busy{{false,false}};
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
        for(auto& b:bytes)b.resize(capacity);
    }
    void cancel(std::exception_ptr err){
        {
            std::lock_guard<std::mutex> lock(mutex);
            stop=true;
            if(!error)error=err;
        }
        cv.notify_all();
    }
    // 绝对时刻，禁止通过相对 sleep 逐帧累加误差。图像到达时刻之后才可读取。
    uint64_t tick(size_t i) const {
        return epoch+(rate?(UINT64_C(1000000000)*i)/rate:0);
    }
    // 调用时持锁。若当前没有可做的任务，按最早的绝对到达或归还事件阻塞。
    bool take(size_t worker,STask& job) {
        std::unique_lock<std::mutex> lock(mutex);
        for(;;){
            if(stop || retired==count)return false;
            const uint64_t now=qStamp();
            uint64_t wake=UINT64_MAX;
            const size_t last=std::min(count,retired+SDepth);
            for(size_t i=retired;i<last;i++){
                auto& s=slots[i%SDepth];
                auto* t=timings+i*qFields;
                auto* m=extra+i*SExtra;
                if(s.second_offered){
                    require(s.state==QSlot::FILLING && s.number==i && s.remaining>0,"bad second slot");
                    s.second_offered=false;
                    m[SECOND_CLAIM]=qStamp();
                    m[SECOND_OWNER_PLUS_ONE]=worker+1;
                    job={i,true};
                    return true;
                }
                if(busy[worker] || s.state!=QSlot::FREE)continue;
                const uint64_t source=tick(i);
                if(now<source){
                    wake=std::min(wake,source);
                    // 后续帧到达只会更晚。可继续查找已发布的条带。
                    continue;
                }
                const size_t size=index[3*i+1];
                const size_t limit=std::min(SDepth-1,(size+qLeadBytes-1)/qLeadBytes);
                if(i-retired>limit)continue;
                const uint64_t gate=i>limit?timings[(i-limit-1)*qFields+20]:epoch;
                // DEFER 仅为对照。推迟小图读取会让 read→callback 看起来更快，
                // 必须将推迟时间纳入从源到达开始的完整时延。
                const bool defer=(plan==DEFER && size<=qLeadBytes && i!=0);
                const uint64_t due=std::max(source,gate+(defer?SDelay:0));
                if(now<due){wake=std::min(wake,due);continue;}
                require(!s.remaining && gate>=epoch,"slot retained");
                busy[worker]=true;s.number=i;s.state=QSlot::FILLING;
                s.source=worker;s.remaining=plan==ORIGINAL?1:2;
                t[14]=worker;t[15]=i-retired;t[16]=qStamp();t[17]=retired;
                m[ARRIVAL]=source;m[OPENED]=gate;m[DUE]=due;m[EPOCH]=epoch;
                job={i,false};
                return true;
            }
            if(wake==UINT64_MAX)cv.wait(lock);
            else{
                const uint64_t current=qStamp();
                if(wake>current)cv.wait_for(lock,std::chrono::nanoseconds(wake-current));
            }
        }
    }
    void done(size_t i) {
        {
            std::lock_guard<std::mutex> lock(mutex);
            if(stop)return;
            auto& s=slots[i%SDepth];
            require(s.number==i && s.state==QSlot::FILLING && s.remaining>0,"stripe owner lost");
            if(--s.remaining==0){
                auto* m=extra+i*SExtra;
                auto* t=timings+i*qFields;
                require(!s.second_offered && m[PRIMARY_DONE] &&
                       (plan==ORIGINAL||m[SECOND_DONE]),"incomplete input");
                t[3]=std::max(m[PRIMARY_DONE],m[SECOND_DONE]);
                t[19]=qStamp();
                s.state=QSlot::READY;
                busy[s.source]=false;
            }
        }
        cv.notify_all();
    }
};

void runScheduled(int fd,const uint64_t* index,size_t count,size_t capacity,unsigned rate,int policy,
                  PrepFn prepare,const int8_t* lut,Context* ctx,NotifyFn notify,
                  int8_t* output,uint64_t* times,uint64_t* metadata){
    SPool pool(capacity,index,count,rate,policy,times,metadata);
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
            while(pool.take(worker,job)){
                const size_t i=job.i;
                auto& slot=pool.slots[i%SDepth];
                auto& raw=pool.bytes[slot.source];
                const uint64_t* row=index+3*i;
                auto* t=times+i*qFields;
                auto* m=metadata+i*SExtra;
                if(policy==ORIGINAL){
                    qFill(fd,slot,raw,row,true,prepare,lut,t);
                    m[PRIMARY_START]=t[2];
                    m[PRIMARY_DONE]=t[3];
                }else{
                    const size_t n=row[1];
                    if(!job.second){
                        t[0]=qStamp();
                        qRead(fd,raw.data(),n,row[0]);
                        t[1]=qStamp();
                        const uint32_t crc=qArm(raw.data(),n);
                        require(crc==row[2],"CRC differs");
                        t[2]=qStamp();t[18]=crc;
                        {
                            std::lock_guard<std::mutex> lock(pool.mutex);
                            if(pool.stop)return;
                            require(slot.remaining==2 && !slot.second_offered,"duplicate offer");
                            m[OFFER]=qStamp();
                            slot.second_offered=true;
                        }
                        pool.cv.notify_all();
                    }
                    m[job.second?SECOND_START:PRIMARY_START]=qStamp();
                    require(ks3_part(raw.data(),n,lut,768,slot.image.data(),kInput,
                                     job.second?1u:0u)==1,"stripe preparation failed");
                    m[job.second?SECOND_DONE:PRIMARY_DONE]=qStamp();
                }
                pool.done(i);
            }
        }catch(...){pool.cancel(std::current_exception());}
    };
    std::thread a,b;
    try{
        a=std::thread(input,0);b=std::thread(input,1);
        {
            std::unique_lock<std::mutex> lock(pool.mutex);
            pool.cv.wait(lock,[&]{return pool.stop||pool.parked==2;});
            pool.epoch=qStamp();
        }
        pool.cv.notify_all();
        for(size_t i=0;i<count;i++){
            auto& s=pool.slots[i%SDepth];
            {
                std::unique_lock<std::mutex> lock(pool.mutex);
                pool.cv.wait(lock,[&]{return pool.stop||s.state==QSlot::READY;});
                if(pool.stop)break;
                require(s.number==i && pool.retired==i && !s.remaining,"frame order");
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
    if(a.joinable())a.join();
    if(b.joinable())b.join();
    if(pool.error)std::rethrow_exception(pool.error);
    require(pool.retired==count,"scheduled stream incomplete");
}
} // namespace

extern "C" {
uint32_t ks3_abi()noexcept {
#ifdef KQ_HOST_ONLY
    return 0u;
#else
    return 0x26030032u;
#endif
}
int ks3_stream(int fd,const uint64_t* index,size_t elements,unsigned rate,int policy,
               PrepFn prepare,const int8_t* lut,size_t lut_n,Context* ctx,NotifyFn notify,
               int8_t* output,size_t nout,uint64_t* times,size_t nt,
               uint64_t* extra,size_t ne,char* msg,size_t cap)noexcept {
    try{
        const size_t capacity=qCheck(fd,index,elements),count=elements/3;
        require(qHasCRC() && (!rate||(rate>=25&&rate<=500)) &&
                policy>=ORIGINAL && policy<=DEFER && prepare && lut && lut_n==768 &&
                ctx && notify && output && nout==count*kOutput &&
                times && nt==qFields*count && extra && ne==SExtra*count,"bad s3 arguments");
        std::fill_n(extra,ne,0u);
        runScheduled(fd,index,count,capacity,rate,policy,prepare,lut,ctx,notify,output,times,extra);
        return 0;
    }catch(const std::exception& e){error(msg,cap,e.what());}
     catch(...){error(msg,cap,"s3 error");}
    return -1;
}
}
