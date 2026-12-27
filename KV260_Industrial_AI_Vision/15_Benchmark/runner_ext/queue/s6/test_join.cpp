// PC 主机 zlib ABI 与所有非空片段长度测试。两个 zlib 入口分开编译。
#define KQ_HOST_ONLY
#ifdef MODERN_ZLIB
#define ZLIB_VERNUM 0x12c0
extern "C" unsigned long crc32_combine_gen(long);
extern "C" unsigned long crc32_combine_op(unsigned long,unsigned long,unsigned long);
#endif
#include "crc_join.hpp"
#include <iostream>
#include <vector>
#include <random>
#include <stdexcept>
#include <algorithm>
extern "C" unsigned long crc32(unsigned long,const unsigned char*,unsigned);
extern "C" const char* zlibVersion();
void check(bool ok){
    if(!ok)throw std::runtime_error("contradiction with zlib");
}

int main(){
    JoinTable table;
    uint32_t result=0;
    check(!table.combine(0,0,12,result));
    table.prepare();
    check(!table.combine(0,0,0,result));
    check(!table.combine(0,0,JoinTable::maxBytes+1,result));
    std::mt19937 rand(26021);
    for(size_t bytes=1;bytes<=JoinTable::maxBytes;bytes++){
        uint32_t left=rand(),right=rand();
        check(table.combine(left,right,bytes,result));
        check(result==crc32_combine(left,right,long(bytes)));
    }
    // 以原始数据直接计算 CRC 和所有前缀，独立检查标准拼接与预计算两条路径。
    std::vector<uint8_t> raw(JoinTable::maxBytes+131);
    for(auto& bytes:raw)bytes=static_cast<uint8_t>(rand());
    size_t checks=0;
    for(size_t n=1;n<=JoinTable::maxBytes;n=std::min(JoinTable::maxBytes,2*n)){
        for(size_t offset:{1u,3u,7u,8u,17u,130u}){
            auto a=crc32(0,raw.data(),static_cast<unsigned>(offset));
            auto b=crc32(0,raw.data()+offset,static_cast<unsigned>(n));
            auto full=crc32(0,raw.data(),static_cast<unsigned>(offset+n));
            uint64_t test[]={a,b,n,full};
            check(ks6_verify_join(test,4)==1);
            test[3]^=0x40u;
            check(ks6_verify_join(test,4)==0);
            ++checks;
        }
        if(n==JoinTable::maxBytes)break;
    }
    uint64_t bad[4]={};
    check(ks6_verify_join(nullptr,4)<0 && ks6_verify_join(bad,3)<0 && ks6_verify_join(bad,0)<0 &&
          ks6_verify_join(bad,4)<0 && ks6_verify_join(bad,4u*65536u+4u)<0);
    bad[2]=JoinTable::maxBytes+1;
    check(ks6_verify_join(bad,4)<0);
    std::cout<<"S6_ZLIB_OK "<<zlibVersion()<<" path="<<ks6_combiner()
             <<" bytes=1.."<<JoinTable::maxBytes<<" raw="<<checks<<" negative="<<checks+9
             <<" table="<<JoinTable::bytes<<'\n';
}
