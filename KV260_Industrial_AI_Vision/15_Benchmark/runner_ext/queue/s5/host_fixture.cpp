// 仅测试主机 C ABI、回调时间戳和错误传递，不能打开或伪装真实设备。
#define KQ_HOST_ONLY
#include <algorithm>
#include <chrono>
#include <cstdint>
#include <cstring>
#include <thread>
#include <stdexcept>
#include <vector>
#define kr_run fixture_run
#include "../test_stub.hpp"
#undef kr_run

namespace {
int kr_run(Context* ctx,const int8_t* src,size_t n,int8_t* dst,size_t m,uint64_t* ticks,size_t len) {
    if(!src || src[0]<0 || src[0]>=19 || src[n-1]!=src[0])return -1;
    const auto t=qStamp();
    const auto rc=fixture_run(ctx,src,n,dst,m,ticks,len);
    std::this_thread::yield();
    while(qStamp()-t<2000)std::this_thread::yield();
    ticks[2]=qStamp()-t;
    return rc;
}
} // namespace
#include "stream_s5.cpp"

extern "C" {
uint64_t pc_clock(){return qStamp();}
Context* pc_data(const uint8_t* bytes,size_t n){
    static Context dummy;
    if(!bytes || !n || n>(4u<<20))return nullptr;
    file_data.assign(bytes,bytes+n);
    return &dummy;
}
int pc_prep(const uint8_t* p,size_t n,const int8_t*,size_t z,int8_t* q,size_t cap){
    if(!p || n<54 || p[0]>=19 || !q || z!=768 || cap!=kInput)return -1;
    std::memset(q,p[0],cap);
    return 1;
}
int ks5_part(const uint8_t* p,size_t n,const int8_t*,size_t z,int8_t* q,size_t cap,unsigned part,unsigned parts,unsigned kind,uint64_t* receipt){
    if(!p || n<54 || p[0]>=19 || !q || z!=768 || cap!=kInput || parts<2 || parts>8 || part>=parts)return -1;
    if(kind){const auto start=n*part/parts,end=n*(part+1)/parts;
        receipt[0]=start;receipt[1]=end-start;receipt[2]=qReference(p+start,end-start);}
    const size_t a=256*part/parts*768,b=256*(part+1)/parts*768;
    std::memset(q+a,p[0],b-a);
    return 1;
}
}
