// s2 文件流。原 s1、kv_runner.cpp、板端 SDK 不改动。仅替换有界调度和 CRC 计算。
// 输出按输入编号交给 Python。只有调用线程拥有 Runner。PC 验证模式无法加载板卡。
#include <algorithm>
#include <chrono>
#include <cmath>
#include <condition_variable>
#include <cstdint>
#include <cstring>
#include <exception>
#include <mutex>
#include <stdexcept>
#include <thread>
#include <vector>
#ifdef KQ_HOST_ONLY
#include "test_stub.hpp"
#else
#include "../kv_runner.cpp"
#include <arm_acle.h>
#include <cerrno>
#include <unistd.h>
#include <sys/stat.h>
#include <sys/auxv.h>
#include <asm/hwcap.h>
#include <time.h>
#include <zlib.h>
#if !defined(__aarch64__) || !defined(__ARM_FEATURE_CRC32) || __BYTE_ORDER__ != __ORDER_LITTLE_ENDIAN__
#error "Kv260 build needs little-endian AArch64 and the IEEE CRC32 extension"
#endif
#endif

namespace {
using PrepFn=int(*)(const uint8_t*,size_t,const int8_t*,size_t,int8_t*,size_t);
using NotifyFn=int(*)(size_t,int,double);
constexpr size_t qMaxInput=2u<<20, qMaxDepth=16, qFields=21;
constexpr size_t qLeadBytes=220000;

#ifndef KQ_HOST_ONLY
uint64_t qStamp(){
    timespec ts{};
    if(::clock_gettime(CLOCK_MONOTONIC,&ts))throw std::runtime_error("clock read failed");
    return static_cast<uint64_t>(ts.tv_sec)*1000000000ull + ts.tv_nsec;
}
uint64_t qSize(int fd){
    struct stat st{};
    require(::fstat(fd,&st)==0 && S_ISREG(st.st_mode) && st.st_size>0,"invalid archive file");
    return static_cast<uint64_t>(st.st_size);
}
void qRead(int fd,uint8_t* target,size_t size,uint64_t offset){
    size_t pos=0;
    while(pos<size){
        const ssize_t n=::pread(fd,target+pos,size-pos,static_cast<off_t>(offset+pos));
        if(n<0 && errno==EINTR)continue;
        require(n>0,"incomplete payload");
        pos+=static_cast<size_t>(n);
    }
}
bool qHasCRC(){return (::getauxval(AT_HWCAP)&HWCAP_CRC32)!=0;}
uint32_t qReference(const uint8_t* data,size_t bytes){
    return static_cast<uint32_t>(::crc32(0,data,static_cast<uInt>(bytes)));
}
#endif

// ZIP/zlib 的 IEEE 多项式。不是 CRC32C。memcpy 避免未对齐访问或类型别名问题。
uint32_t qArm(const uint8_t* p,size_t n){
    uint32_t value=~uint32_t{0};
    for(;n>=8;p+=8,n-=8){
        uint64_t word;
        std::memcpy(&word,p,sizeof(word));
        value=__crc32d(value,word);
    }
    if(n>=4){
        uint32_t tail;
        std::memcpy(&tail,p,sizeof(tail));
        value=__crc32w(value,tail);
        p+=4;n-=4;
    }
    for(size_t k=0;k<n;k++)value=__crc32b(value,p[k]);
    return ~value;
}

size_t qCheck(int fd,const uint64_t* idx,size_t elements){
    require(idx && elements>=3 && elements%3==0 && elements<=1760*3,"invalid index geometry");
    const auto limit=qSize(fd);
    size_t capacity=0;
    for(size_t i=0;i<elements;i+=3){
        const auto offset=idx[i],size=idx[i+1],crc=idx[i+2];
        require(offset<=limit&&size<=limit-offset&&size>=54&&size<=qMaxInput&&crc<=UINT32_MAX,
                "invalid offset, size or CRC");
        capacity=std::max(capacity,static_cast<size_t>(size));
    }
    return capacity;
}

struct QSlot {
    enum State{FREE,FILLING,READY};
    State state=FREE;
    size_t number=0;
    std::vector<int8_t> image;
    QSlot():image(kInput){}
};
struct QPool {
    std::mutex mutex;
    std::condition_variable changed;
    std::vector<QSlot> slots;
    size_t retired=0;
    bool stop=false;
    std::exception_ptr fault;
    explicit QPool(size_t depth):slots(depth){}
    void cancel(std::exception_ptr err){
        {std::lock_guard<std::mutex> guard(mutex);stop=true;if(!fault)fault=err;}
        changed.notify_all();
    }
    // retired 是连续归还的张数。尚未归还的 [retired, retired+depth) 与槽号一一对应。
    // FIFO 允许填满窗口。自适应策略只给较大载荷更多提前量，工作者仍优先近帧。
    size_t candidate(const uint64_t* index,size_t count,bool adaptive) const {
        const size_t end=std::min(count,retired+slots.size());
        for(size_t i=retired;i<end;++i){
            if(slots[i%slots.size()].state!=QSlot::FREE)continue;
            if(adaptive && i-retired>(index[3*i+1]+qLeadBytes-1)/qLeadBytes)continue;
            return i;
        }
        return count;
    }
};

void qFill(int fd,QSlot& item,std::vector<uint8_t>& buffer,const uint64_t* row,
           bool use_hw,PrepFn prepare,const int8_t* lut,uint64_t* t){
    const auto size=static_cast<size_t>(row[1]);
    t[0]=qStamp();
    qRead(fd,buffer.data(),size,row[0]);
    t[1]=qStamp();
    const auto checksum=use_hw?qArm(buffer.data(),size):qReference(buffer.data(),size);
    require(checksum==row[2],"CRC differs");
    t[2]=qStamp();t[18]=checksum;
    require(prepare(buffer.data(),size,lut,768,item.image.data(),kInput)==1,"unsupported input image");
    t[3]=qStamp();
}

void qInfer(Context* ctx,QSlot& item,size_t i,int8_t* out,uint64_t* t,NotifyFn notify){
    t[4]=qStamp();
    require(kr_run(ctx,item.image.data(),kInput,out,kOutput,t+8,6)==0,"device call failed");
    t[5]=qStamp();
    const int label=static_cast<int>(std::max_element(out,out+kOutput)-out);
    double sum=0;
    for(size_t k=0;k<kOutput;++k)sum+=std::exp((int(out[k])-int(out[label]))*.5);
    t[6]=qStamp();
    require(notify(i,label,1.0/sum)==0,"host callback failed");
    t[7]=qStamp();
}

void qLoop(int fd,const uint64_t* index,size_t count,size_t capacity,int workers,size_t depth,
           bool use_hw,bool adaptive,PrepFn prepare,const int8_t* lut,Context* ctx,
           NotifyFn notify,int8_t* output,uint64_t* times){
    QPool pool(depth);
    auto producer=[&](int worker){
        try{
            // 每个生产者只有一块原图缓冲，深度只影响 256²×3 的量化图槽数。
            std::vector<uint8_t> raw(capacity);
            while(true){
                size_t i=count;
                {
                    std::unique_lock<std::mutex> lock(pool.mutex);
                    pool.changed.wait(lock,[&]{
                        if(pool.stop || pool.retired==count)return true;
                        i=pool.candidate(index,count,adaptive);
                        return i<count;
                    });
                    if(pool.stop || pool.retired==count)return;
                    auto& slot=pool.slots[i%depth];
                    require(slot.state==QSlot::FREE,"slot ownership");
                    slot.state=QSlot::FILLING;slot.number=i;
                    auto* t=times+i*qFields;
                    t[14]=static_cast<uint64_t>(worker);
                    t[15]=i-pool.retired;
                    t[16]=qStamp();
                    t[17]=pool.retired;
                }
                auto& slot=pool.slots[i%depth];
                auto* t=times+i*qFields;
                qFill(fd,slot,raw,index+3*i,use_hw,prepare,lut,t);
                {
                    std::lock_guard<std::mutex> lock(pool.mutex);
                    if(pool.stop)return;
                    require(slot.number==i && slot.state==QSlot::FILLING,"lost input slot");
                    t[19]=qStamp();slot.state=QSlot::READY;
                }
                pool.changed.notify_all();
            }
        }catch(...){pool.cancel(std::current_exception());}
    };
    std::thread a,b;
    try{
        a=std::thread(producer,0);
        if(workers==2)b=std::thread(producer,1);
        for(size_t i=0;i<count;++i){
            auto& slot=pool.slots[i%depth];
            {
                std::unique_lock<std::mutex> lock(pool.mutex);
                pool.changed.wait(lock,[&]{return pool.stop||slot.state==QSlot::READY;});
                if(pool.stop)break;
                require(slot.number==i && pool.retired==i,"out of order");
            }
            auto* t=times+i*qFields;
            qInfer(ctx,slot,i,output+i*kOutput,t,notify);
            {
                std::lock_guard<std::mutex> lock(pool.mutex);
                t[20]=qStamp();
                slot.state=QSlot::FREE;++pool.retired;
            }
            pool.changed.notify_all();
        }
    }catch(...){pool.cancel(std::current_exception());}
    if(a.joinable())a.join();
    if(b.joinable())b.join();
    if(pool.fault)std::rethrow_exception(pool.fault);
    require(pool.retired==count,"stream incomplete");
}
} // namespace

extern "C" {
uint32_t kq_abi()noexcept{
#ifdef KQ_HOST_ONLY
    return 0u;
#else
    return 0x26030021u;
#endif
}
int kq_has_crc32()noexcept{return qHasCRC()?1:0;}

// 计时前逐图读取，分别求 zlib 和 ARM CRC。两列写出并与 ZIP 记录核对，禁止失败后回退。
int kq_crc(int fd,const uint64_t* index,size_t elements,uint32_t* pairs,size_t n,
           char* msg,size_t cap)noexcept{
    try{
        const size_t size=qCheck(fd,index,elements);
        require(pairs && n==2*(elements/3) && qHasCRC(),"CRC audit parameters");
        constexpr uint8_t check[]={49,50,51,52,53,54,55,56,57};
        require(qArm(check,9)==0xcbf43926u,"CRC check vector");
        uint8_t tails[48]={};
        for(size_t i=0;i<48;i++)tails[i]=static_cast<uint8_t>(i*13+1);
        for(size_t size0=0;size0<40;size0++)
            require(qReference(tails+1,size0)==qArm(tails+1,size0),"CRC tail check");
        std::vector<uint8_t> raw(size);
        for(size_t i=0;i<elements/3;++i){
            const auto* row=index+i*3;
            qRead(fd,raw.data(),row[1],row[0]);
            pairs[2*i]=qReference(raw.data(),row[1]);
            pairs[2*i+1]=qArm(raw.data(),row[1]);
            require(pairs[2*i]==row[2] && pairs[2*i+1]==row[2],"CRC audit failed");
        }
        return 0;
    }catch(const std::exception& e){error(msg,cap,e.what());}
     catch(...){error(msg,cap,"CRC audit error");}
    return -1;
}

int kq_stream(int fd,const uint64_t* index,size_t elements,int workers,size_t depth,
              int use_hw,int adaptive,PrepFn prepare,const int8_t* lut,size_t lut_n,
              Context* ctx,NotifyFn notify,int8_t* scores,size_t nout,uint64_t* times,
              size_t nt,char* msg,size_t cap)noexcept{
    try{
        const size_t capacity=qCheck(fd,index,elements),count=elements/3;
        require((workers==1||workers==2)&&depth>=2&&depth<=qMaxDepth&&
                (use_hw==0||(use_hw==1&&qHasCRC()))&&(adaptive==0||adaptive==1)&&
                prepare && lut && lut_n==768 && ctx && notify && scores && times &&
                nout==kOutput*count && nt==qFields*count,"bad stream parameters");
        qLoop(fd,index,count,capacity,workers,depth,use_hw!=0,adaptive!=0,prepare,lut,
              ctx,notify,scores,times);
        return 0;
    }catch(const std::exception& e){error(msg,cap,e.what());}
     catch(...){error(msg,cap,"stream error");}
    return -1;
}
}
