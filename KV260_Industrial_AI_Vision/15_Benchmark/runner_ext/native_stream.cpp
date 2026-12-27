// 独立的 K26 文件源吞吐实验。始终为 batch 1，在 ARM 只保留两张的活动缓存。
// 与 r1 共用同一个翻译单元中的 Context 和 C ABI，避免借用对象跨 .so 的布局差异。
// 构建本文件时不能再单独链接 kv_runner.cpp。官方固件、模型与系统库均不修改。
#include "kv_runner.cpp"
#include <unistd.h>
#include <sys/stat.h>
#include <zlib.h>
#include <cmath>
#include <condition_variable>
#include <mutex>
#include <thread>
#include <cerrno>
#include <time.h>

namespace {
using Prep = int (*)(const uint8_t*,size_t,const int8_t*,size_t,int8_t*,size_t);
// 这段原型与 kv_preprocess.c 完全相同。预处理只读归一化表，每个线程独占自己的图片和行缓存。
using OnFrame = int (*)(size_t,int,double);
constexpr size_t kMaxBlob=2u<<20;
constexpr size_t kFields=14;
uint64_t stamp() {
    timespec ts{};
    if (::clock_gettime(CLOCK_MONOTONIC,&ts)) throw std::runtime_error("clock error");
    return static_cast<uint64_t>(ts.tv_sec)*1000000000ull + ts.tv_nsec;
}
struct Frame {
    explicit Frame(size_t cap):blob(cap),image(kInput){}
    std::vector<uint8_t> blob;
    std::vector<int8_t> image;
};
// pread 传入的是文件偏移，由 Python 按 ZIP 的中央目录和本地文件头交叉校验。
// 文件描述符没有共享 seek 指针。每帧都校验 CRC，不依赖文件名充当格式判据。
void prepare(Frame& s,int fd,const uint64_t* row,Prep fn,const int8_t* lut,uint64_t* t) {
    const auto size=static_cast<size_t>(row[1]);
    size_t pos=0;
    t[0]=stamp();
    while(pos<size) {
        ssize_t n=::pread(fd,s.blob.data()+pos,size-pos,static_cast<off_t>(row[0]+pos));
        if(n<0 && errno==EINTR)continue;
        require(n>0,"incomplete frame");
        pos+=static_cast<size_t>(n);
    }
    t[1]=stamp();
    require(::crc32(0,s.blob.data(),static_cast<uInt>(size))==row[2],"CRC differs");
    t[2]=stamp();
    require(fn(s.blob.data(),size,lut,768,s.image.data(),kInput)==1,"not an eligible 8-bit BMP");
    t[3]=stamp();
}
void forward(Context* ctx,Frame& frame,size_t i,int8_t* out,uint64_t* t,OnFrame notify) {
    // 消费者是唯一的 VART 调用者。计时包含输入复制、缓存交接、执行、输出交接与读回。
    t[4]=stamp();
    require(kr_run(ctx,frame.image.data(),kInput,out,kOutput,t+8,6)==0,"device call failed");
    t[5]=stamp();
    // 最高分并列时取首个，与 NumPy argmax 保持一致。fix=1，减去最大值避免 exp 溢出。
    int idx=static_cast<int>(std::max_element(out,out+kOutput)-out);
    double sum=0;
    for(size_t k=0;k<kOutput;++k)sum+=std::exp((int(out[k])-int(out[idx]))*.5);
    t[6]=stamp();
    require(notify(i,idx,1.0/sum)==0,"host callback failed");
    t[7]=stamp();
}
struct Queue {
    std::mutex lock;
    std::condition_variable changed;
    // 每个槽的代号从 EMPTY 到 FILLING 到 READY，最后在提交完成后才回 EMPTY。
    // 生产者 1 个时交替填两槽，2 个时分别只填奇偶槽。由消费者保证输出顺序。
    enum State {EMPTY,FILLING,READY};
    State state[2]={EMPTY,EMPTY};
    size_t number[2]{};
    bool stop=false;
    std::exception_ptr fault;
    void abort(std::exception_ptr err) {
        {std::lock_guard<std::mutex> guard(lock);stop=true;if(!fault)fault=err;}
        changed.notify_all();
    }
};
void loop(int fd,const uint64_t* index,size_t count,int workers,Prep fn,const int8_t* lut,
          Context* ctx,OnFrame notify,int8_t* scores,uint64_t* times) {
    struct stat st{};
    require(::fstat(fd,&st)==0 && S_ISREG(st.st_mode) && st.st_size>0,"not a file");
    size_t cap=0;
    for(size_t i=0;i<count;++i) {
        const auto* r=index+3*i;
        require(r[0]<=uint64_t(st.st_size) && r[1]<=uint64_t(st.st_size)-r[0] &&
                r[1]>=54 && r[1]<=kMaxBlob && r[2]<=UINT32_MAX,"invalid offset, size or CRC");
        cap=std::max(cap,static_cast<size_t>(r[1]));
    }
    std::vector<Frame> slots;
    slots.reserve(2);
    slots.emplace_back(cap);
    if(workers==0) {
        for(size_t i=0;i<count;++i){
            prepare(slots[0],fd,index+3*i,fn,lut,times+i*kFields);
            forward(ctx,slots[0],i,scores+i*kOutput,times+i*kFields,notify);
        }
        return;
    }
    slots.emplace_back(cap);
    Queue q;
    auto producer=[&](size_t job) {
        try {
            for (size_t i=job;i<count;i+=static_cast<size_t>(workers)) {
                size_t slot=i%2;
                {
                    std::unique_lock<std::mutex> g(q.lock);
                    q.changed.wait(g,[&]{return q.stop||q.state[slot]==Queue::EMPTY;});
                    if(q.stop)return;
                    q.state[slot]=Queue::FILLING;
                }
                prepare(slots[slot],fd,index+3*i,fn,lut,times+i*kFields);
                {
                    std::lock_guard<std::mutex> g(q.lock);
                    if(q.stop)return;
                    q.number[slot]=i;
                    q.state[slot]=Queue::READY;
                }
                q.changed.notify_all();
            }
        }catch(...){q.abort(std::current_exception());}
    };
    std::thread a,b;
    try {
        a=std::thread(producer,0);
        if(workers==2)b=std::thread(producer,1);
        for (size_t i=0;i<count;++i) {
            size_t slot=i%2;
            {
                std::unique_lock<std::mutex> g(q.lock);
                q.changed.wait(g,[&]{return q.stop||q.state[slot]==Queue::READY;});
                if(q.stop)break;
                require(q.number[slot]==i,"out of order");
            }
            forward(ctx,slots[slot],i,scores+i*kOutput,times+i*kFields,notify);
            {
                std::lock_guard<std::mutex> g(q.lock);
                q.state[slot]=Queue::EMPTY;
            }
            q.changed.notify_all();
        }
    }catch(...){q.abort(std::current_exception());}
    // 异常路径先唤醒阻塞线程，再 join。回到 Python 后释放 FD 和 VART 对象才安全。
    if(a.joinable())a.join();
    if(b.joinable())b.join();
    if(q.fault)std::rethrow_exception(q.fault);
}
} // namespace
extern "C" uint32_t ks_abi() {return 0x26030012u;}
extern "C" int ks_stream(int fd,const uint64_t* index,size_t elements,int workers,
   Prep fn,const int8_t* lut,size_t lut_n,Context* ctx,OnFrame notify,
   int8_t* scores,size_t nout,uint64_t* times,size_t stamps,char* msg,size_t cap) noexcept {
    try {
        require(index && fn && lut && lut_n==768 && ctx && notify && scores && times &&
                elements>=3 && elements%3==0 && elements<=3*1760 &&
                nout==kOutput*(elements/3) && stamps==kFields*(elements/3) &&
                workers>=0 && workers<=2,"invalid batch geometry");
        loop(fd,index,elements/3,workers,fn,lut,ctx,notify,scores,times);
        return 0;
    } catch(const std::exception& e){error(msg,cap,e.what());}
      catch(...){error(msg,cap,"unexpected stream error");}
    return -1;
}
