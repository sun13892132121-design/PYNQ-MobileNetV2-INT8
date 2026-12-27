// 在 PC 上压测相同队列，模拟固定长度分类头和原始文件。没有 FPGA 实测含义。
#define KQ_HOST_ONLY
#include "stream_s2.cpp"
#include <iostream>
#include <numeric>
#include <stdexcept>

namespace {
size_t delivered=0,fail_at=SIZE_MAX;
int prep(const uint8_t* p,size_t n,const int8_t*,size_t z,int8_t* q,size_t count){
    if(n<54 || z!=768 || count!=kInput || p[0]>=19)return -1;
    q[0]=static_cast<int8_t>(p[0]);
    if(p[0]%5==0)std::this_thread::yield();
    return 1;
}
int bad_prep(const uint8_t*,size_t,const int8_t*,size_t,int8_t*,size_t){return 0;}
int receive(size_t order,int label,double score){
    if(order!=delivered || int(order%19)!=label || score<.98 || order==fail_at)return -1;
    ++delivered;
    return 0;
}
}
int main(){
    char errorText[256]={};
    std::vector<uint64_t> idx;
    constexpr size_t count=162;
    for(size_t i=0;i<count;++i){
        const size_t size=i==12?441579:61+i*7,begin=file_data.size();
        file_data.resize(begin+size,i%19);
        idx.insert(idx.end(),{begin,size,qReference(file_data.data()+begin,size)});
    }
    std::vector<uint32_t> pairs(count*2);
    require(!kq_abi() && kq_has_crc32(),"host test uses different ABI");
    require(!kq_crc(71,idx.data(),idx.size(),pairs.data(),pairs.size(),errorText,sizeof(errorText)),errorText);
    int8_t table[768]={};
    Context ctx;
    std::vector<int8_t> scores(count*19);
    std::vector<uint64_t> timing(count*qFields);
    auto run=[&](int workers,int depth,int hw,int adaptive,PrepFn fn=prep){
        delivered=0;errorText[0]=0;
        return kq_stream(71,idx.data(),idx.size(),workers,depth,hw,adaptive,fn,table,768,
                         &ctx,receive,scores.data(),scores.size(),timing.data(),timing.size(),errorText,sizeof(errorText));
    };
    size_t passes=0;
    for(int workers:{1,2})for(int depth:{2,3,4,5,8,12,16})for(int hw:{0,1})for(int policy:{0,1}){
        const int result=run(workers,depth,hw,policy);
        require(result==0,errorText);require(delivered==count,"incomplete delivery");
        ++passes;
        for(size_t i=0;i<count;i++){
            const auto* t=timing.data()+qFields*i;
            require(t[14]<unsigned(workers) && t[15]<unsigned(depth) && t[15]+t[17]==i,"worker bookkeeping");
            require(!policy || t[15]<=((idx[3*i+1]+qLeadBytes-1)/qLeadBytes),"wrong lead");
            require(t[18]==idx[3*i+2] && scores[i*19+(i%19)]==7,"incorrect score or CRC");
            require(t[16]<=t[0] && t[3]<=t[19] && t[19]<=t[4] && t[7]<=t[20],"invalid clock");
            if(i)require(t[4]>=timing[(i-1)*qFields+20],"consumer overlapped");
            if(i>=unsigned(depth))require(t[16]>=timing[(i-depth)*qFields+20],"early reuse");
        }
    }
    require(run(2,1,1,1) && run(3,4,0,0) && run(1,17,0,0),"parameter test");
    idx[2]^=1;
    require(run(2,12,1,1) && std::strstr(errorText,"CRC differs"),"bad CRC accepted");
    idx[2]^=1;
    idx[0]=UINT64_MAX;
    require(run(2,12,1,1) && std::strstr(errorText,"invalid offset"),"bad span accepted");
    idx[0]=0;
    fail_at=16;
    require(run(2,12,1,1) && std::strstr(errorText,"host callback failed"),"host abort ignored");
    fail_at=SIZE_MAX;
    require(run(2,12,1,1,bad_prep) && std::strstr(errorText,"unsupported input"),"bad input accepted");
    supported=false;
    require(run(1,2,1,0) && !run(1,2,0,0),"CRC feature check");
    std::cout<<"PC_QUEUE_OK "<<passes<<" configurations, "<<passes*count<<" ordered callbacks, 8 negative checks\n";
}
