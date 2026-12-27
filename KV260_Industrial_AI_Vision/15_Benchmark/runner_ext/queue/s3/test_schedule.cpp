// 只在 PC 运行。两个生产者在错序、延迟及异常时必须满足顺序和所有权约束。
// 该夹具不访问 VART，也不代表 ARM 上的准备速度。
#define KQ_HOST_ONLY
#include "stream_s3.cpp"
#include <atomic>
#include <iostream>
#include <random>
#include <string>

namespace {
std::atomic<int> fault_part{-1};
std::atomic<size_t> halves[2];
size_t countSeen,failConsumer;
std::vector<uint64_t> receipts;

int prep(const uint8_t* data,size_t n,const int8_t*,size_t cap,int8_t* dst,size_t bytes){
    if(!data || n<54 || cap!=768 || !dst || bytes!=kInput || data[0]>=19)return 0;
    std::memset(dst,int(data[0]),bytes);
    return 1;
}

int seen(size_t i,int label,double p){
    if(i!=countSeen||int(i%19)!=label||p<.98||i==failConsumer)return -1;
    if(i%53==16)std::this_thread::yield();
    receipts.push_back(qStamp());
    ++countSeen;
    return 0;
}

void check(const std::vector<uint64_t>& index,unsigned rate,int policy,
           const std::vector<uint64_t>& stamp,const std::vector<uint64_t>& event){
    const size_t n=index.size()/3;
    require(countSeen==n && receipts.size()==n,"callback missing");
    require(halves[0]==(policy?n:0) && halves[1]==(policy?n:0),"stripe count");
    const auto first=event[EPOCH];
    uint64_t last=first;
    for(size_t i=0;i<n;i++){
        auto* t=&stamp[i*qFields];
        auto* e=&event[i*SExtra];
        const size_t bytes=index[i*3+1];
        const size_t lead=std::min(SDepth-1,(bytes+qLeadBytes-1)/qLeadBytes);
        const uint64_t sched=first+(rate?(UINT64_C(1000000000)*i)/rate:0);
        const uint64_t open=i>lead?stamp[(i-lead-1)*qFields+20]:first;
        const uint64_t delay=policy==DEFER&&bytes<=qLeadBytes&&i!=0?SDelay:0;
        require(e[EPOCH]==first && e[ARRIVAL]==sched && e[OPENED]==open &&
                e[DUE]==std::max(sched,open+delay),"arrival or gate");
        require(t[15]<=lead && t[14]<2 && t[17]+t[15]==i,"claim");
        require(e[DUE]<=t[16] && t[16]<=t[0] && t[0]<=t[1] &&
                t[1]<=t[2] && t[2]<=e[PRIMARY_START] && e[PRIMARY_START]<=e[PRIMARY_DONE],"premature read");
        if(policy){
            require(e[OFFER]>=t[2] && e[OFFER]<=e[PRIMARY_START] &&
                    e[SECOND_CLAIM]>=e[OFFER] && e[SECOND_OWNER_PLUS_ONE]>=1 &&
                    e[SECOND_OWNER_PLUS_ONE]<=2 && e[SECOND_CLAIM]<=e[SECOND_START] &&
                    e[SECOND_START]<=e[SECOND_DONE],"secondary order");
        }else require(!e[OFFER] && !e[SECOND_DONE] && !e[SECOND_OWNER_PLUS_ONE],"unexpected secondary");
        require(t[3]==std::max(e[PRIMARY_DONE],e[SECOND_DONE]) && t[3]<=t[19] && t[19]<=t[4] &&
                last<=t[4] && t[4]<=t[5] && t[5]<=t[6] && t[6]<=receipts[i] &&
                receipts[i]<=t[7] && t[7]<=t[20],"consumer release");
        require(t[18]==index[3*i+2],"checksum");
        if(i>=SDepth)require(stamp[(i-SDepth)*qFields+20]<=t[16],"slot prematurely reused");
        last=t[20];
    }
}
} // namespace

extern "C" int ks3_part(const uint8_t* d,size_t n,const int8_t*,size_t bytes,
                         int8_t* target,size_t total,unsigned half){
    if(n<54 || half>1 || int(half)==fault_part || bytes!=768 || total!=kInput)return 0;
    if((d[0]+half)%9==2)std::this_thread::yield();
    const auto expected=d[0];
    for(size_t k=1;k<6;k++)if(d[k]!=expected)return -1;
    halves[half]++;
    std::memset(target+(kInput/2)*half,expected,kInput/2);
    return 1;
}

int main(){
    require(ks3_abi()==0 && kq_abi()==0,"fixture ABI must not access hardware");
    std::mt19937 gen(26021);
    size_t experiments=0,checks=0,frames=0,negative=0;
    std::vector<uint64_t> ix;
    auto fixtures=[&](size_t n,bool wide){
        file_data.clear();ix.clear();
        for(size_t i=0;i<n;i++){
            const size_t offset=file_data.size();
            const size_t bytes=(wide&&i%11==3)?220001+(gen()%4)*220000:54+gen()%357;
            file_data.resize(offset+bytes,uint8_t(i%19));
            const uint8_t* p=file_data.data()+offset;
            ix.insert(ix.end(),{uint64_t(offset),bytes,qReference(p,bytes)});
        }
    };
    auto trip=[&](unsigned hz,int mode,const char* must_fail=nullptr,size_t failAt=SIZE_MAX){
        Context ctx;
        const size_t n=ix.size()/3;
        std::vector<int8_t> scores(n*kOutput);
        std::vector<uint64_t> stamp(n*qFields,UINT64_MAX),extra(n*SExtra,UINT64_MAX);
        int8_t lut[768]={};
        char msg[128]={};
        countSeen=0;failConsumer=failAt;receipts.clear();
        halves[0]=0;halves[1]=0;
        int rc=ks3_stream(71,ix.data(),ix.size(),hz,mode,prep,lut,sizeof(lut),&ctx,seen,
                          scores.data(),scores.size(),stamp.data(),stamp.size(),extra.data(),extra.size(),msg,sizeof(msg));
        if(must_fail){
            require(rc<0 && std::strstr(msg,must_fail),"injected error was accepted");
            ++negative;return;
        }
        require(rc==0,msg);
        check(ix,hz,mode,stamp,extra);
        checks+=n*kOutput;frames+=n;++experiments;
    };
    for(size_t n:{1,2,11,12,13,47,257,1760}){
        fixtures(n,false);trip(0,ORIGINAL);trip(0,STRIPE);
    }
    for(int r=0;r<18;r++){
        fixtures(47,true);trip(0,ORIGINAL);trip(0,STRIPE);
    }
    fixtures(16,true);
    for(unsigned hz:{0,250,277,400}){
        trip(hz,ORIGINAL);trip(hz,STRIPE);trip(hz,DEFER);
    }
    trip(501,STRIPE,"bad s3");
    trip(23,ORIGINAL,"bad s3");
    trip(0,4,"bad s3");
    supported=false;trip(0,ORIGINAL,"bad s3");supported=true;
    const auto bytes=ix[1];ix[1]=UINT64_MAX;trip(250,ORIGINAL,"invalid offset");ix[1]=bytes;
    ix[8]^=1;trip(0,STRIPE,"CRC differs");trip(0,ORIGINAL,"CRC differs");ix[8]^=1;
    for(int half=0;half<2;half++){
        fault_part=half;trip(250,STRIPE,"stripe preparation failed");
    }
    fault_part=-1;
    trip(250,STRIPE,"host callback failed",1);
    trip(250,DEFER,"host callback failed",1);
    trip(250,ORIGINAL,"host callback failed",1);
    trip(250,STRIPE);
    std::cout<<"PC_SCHEDULE_OK sessions="<<experiments<<" ordered_callbacks="<<frames
             <<" output_bytes="<<checks<<" negative="<<negative<<'\n';
}
