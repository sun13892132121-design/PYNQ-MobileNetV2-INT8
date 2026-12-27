// Windows 测试夹具，无法访问真实板。用两个普通软件算法测试字节顺序和循环尾部。
// 只有真实 ARM 编译版本的 kq_crc 能验证硬件指令。
#pragma once
#if !defined(KQ_HOST_ONLY)
#error "This stub is only for the PC test."
#endif
namespace {
using Timer=std::chrono::steady_clock;
struct Context{};
constexpr size_t kInput=256*256*3, kOutput=19;
std::vector<uint8_t> file_data;
bool supported=true;
void error(char* msg,size_t cap,const char* why){
    if(msg&&cap){auto n=std::min(cap-1,std::strlen(why));std::memcpy(msg,why,n);msg[n]=0;}
}
void require(bool ok,const char* why){if(!ok)throw std::runtime_error(why);}
uint64_t qStamp(){
    return std::chrono::duration_cast<std::chrono::nanoseconds>(Timer::now().time_since_epoch()).count();
}
uint64_t qSize(int fd){require(fd==71,"bad fd");return file_data.size();}
void qRead(int fd,uint8_t* dst,size_t size,uint64_t offset){
    require(offset<=qSize(fd)&&size<=qSize(fd)-offset,"bad read");
    std::memcpy(dst,file_data.data()+offset,size);
}
bool qHasCRC(){return supported;}
uint32_t qReference(const uint8_t* data,size_t n){
    static const auto table=[](){
        std::vector<uint32_t> t(256);
        for(uint32_t i=0;i<256;i++){
            uint32_t c=i;
            for(int k=0;k<8;k++)c=(c>>1)^((c&1u)?0xedb88320u:0u);
            t[i]=c;
        }
        return t;
    }();
    uint32_t c=~0u;
    while(n--)c=table[(c^*data++)&255u]^(c>>8);
    return ~c;
}
uint32_t __crc32b(uint32_t c,uint8_t v){
    c^=v;
    for(int i=0;i<8;i++)c=(c>>1)^((0u-(c&1u))&0xedb88320u);
    return c;
}
uint32_t __crc32w(uint32_t c,uint32_t v){
    for(int i=0;i<4;i++,v>>=8)c=__crc32b(c,v&255u);
    return c;
}
uint32_t __crc32d(uint32_t c,uint64_t v){return __crc32w(__crc32w(c,v&UINT32_MAX),v>>32);}
int kr_run(Context*,const int8_t* image,size_t n,int8_t* out,size_t m,uint64_t* stages,size_t count){
    require(n==kInput && m==kOutput && count==6,"invalid mock tensor");
    std::fill(out,out+m,-8);
    out[int(*image)]=7;
    std::fill(stages,stages+6,0);
    return 0;
}
}
