// 只在 PC 运行。两名读者、额外协作者和消费者在错序、延迟及异常时必须满足顺序和所有权约束。
// 该夹具不访问 VART，也不代表 ARM 上的准备速度。
#define KQ_HOST_ONLY
#include "stream_s4.cpp"
#include <atomic>
#include <iostream>
#include <random>
#include <string>

namespace {
std::atomic<int> fault_part{-1};
std::atomic<size_t> stripes[4];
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
    std::array<size_t,4> totals{};
    const auto first=event[EPOCH];
    uint64_t last=first;
    for(size_t i=0;i<n;i++){
        auto* t=&stamp[i*qFields];
        auto* e=&event[i*SExtra];
        const size_t bytes=index[i*3+1];
        const size_t lead=std::min(SDepth-1,(bytes+qLeadBytes-1)/qLeadBytes);
        const uint64_t sched=first+(rate?(UINT64_C(1000000000)*i)/rate:0);
        const uint64_t open=i>lead?stamp[(i-lead-1)*qFields+20]:first;
        const unsigned parts=bytes<=qLeadBytes||policy<=MAPPED?2:policy==TRIPLE?3:4;
        require(e[EPOCH]==first && e[ARRIVAL]==sched && e[OPENED]==open && e[PIECES]==parts &&
                e[DUE]==std::max(sched,open),"arrival or gate");
        require(t[15]<=lead && t[14]<2 && t[17]+t[15]==i,"claim");
        require(e[DUE]<=t[16] && t[16]<=t[0] && t[0]<=t[1] &&
                t[1]<=t[2] && t[2]<=e[PRIMARY_START] && e[PRIMARY_START]<=e[PRIMARY_DONE],"premature read");
        require(e[OFFER]>=t[2] && e[OFFER]<=e[PRIMARY_START],"helper offer");
        ++totals[0];
        uint64_t end=e[PRIMARY_DONE],prev=e[OFFER];
        for(unsigned u=1;u<4;++u){
            const auto* entry=e+HELPERS+(u-1)*HCOUNT;
            if(u>=parts){
                require(!entry[CLAIM] && !entry[WHO_PLUS_ONE] && !entry[START] && !entry[FINISH],
                        "unassigned stripe");
                continue;
            }
            ++totals[u];
            require(entry[CLAIM]>=prev&&entry[WHO_PLUS_ONE]>=1&&entry[WHO_PLUS_ONE]<=parts&&
                    entry[CLAIM]<=entry[START]&&entry[START]<=entry[FINISH],"helper order");
            if(entry[WHO_PLUS_ONE]==4)require(entry[CLAIM]>=last && entry[FINISH]<=t[4],"consumer overlap");
            prev=entry[CLAIM];
            end=std::max(end,entry[FINISH]);
        }
        require(t[3]==end && t[3]<=t[19] && t[19]<=t[4] &&
                last<=t[4] && t[4]<=t[5] && t[5]<=t[6] && t[6]<=receipts[i] &&
                receipts[i]<=t[7] && t[7]<=t[20],"consumer release");
        require(t[18]==index[3*i+2],"checksum");
        if(i>=SDepth)require(stamp[(i-SDepth)*qFields+20]<=t[16],"slot prematurely reused");
        last=t[20];
    }
    for(size_t u=0;u<4;u++)require(stripes[u]==totals[u],"stripe count");
}
} // namespace

extern "C" int ks4_part(const uint8_t* d,size_t n,const int8_t*,size_t bytes,
                         int8_t* target,size_t total,unsigned half,unsigned parts){
    if(n<54 || parts<2 || parts>4 || half>=parts || int(half)==fault_part || bytes!=768 || total!=kInput)return 0;
    if((d[0]+half)%9==2)std::this_thread::yield();
    const auto expected=d[0];
    for(size_t k=1;k<6;k++)if(d[k]!=expected)return -1;
    stripes[half]++;
    const size_t start=(256u*half/parts)*768u,limit=(256u*(half+1)/parts)*768u;
    std::memset(target+start,expected,limit-start);
    return 1;
}

int main(){
    require(ks4_abi()==0 && kq_abi()==0,"fixture ABI must not access hardware");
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
        for(auto& item:stripes)item=0;
        int rc=ks4_stream(71,ix.data(),ix.size(),hz,mode,prep,lut,sizeof(lut),&ctx,seen,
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
        fixtures(n,false);
        for(auto plan:{PAIR,MAPPED,TRIPLE,ASSIST})trip(0,plan);
    }
    for(int r=0;r<8;r++){
        fixtures(47,true);
        for(auto plan:{PAIR,MAPPED,TRIPLE,ASSIST})trip(0,plan);
    }
    fixtures(16,true);
    for(unsigned hz:{0,125,250,280,300,400}){
        for(auto plan:{PAIR,MAPPED,TRIPLE,ASSIST})trip(hz,plan);
    }
    trip(501,MAPPED,"bad s4");
    trip(23,PAIR,"bad s4");
    trip(0,4,"bad s4");trip(0,-1,"bad s4");
    supported=false;trip(0,ASSIST,"bad s4");supported=true;
    const auto bytes=ix[1];ix[1]=UINT64_MAX;trip(250,PAIR,"invalid offset");ix[1]=bytes;
    for(auto plan:{PAIR,MAPPED,TRIPLE,ASSIST}){
        ix[11]^=1;trip(0,plan,"CRC differs");ix[11]^=1;
        const int parts=plan<=MAPPED?2:plan==TRIPLE?3:4;
        for(int j=0;j<parts;j++){
            fault_part=j;
            trip(250,plan,"stripe preparation failed");
        }
        fault_part=-1;
        trip(250,plan,"host callback failed",4);
        trip(250,plan);
    }
    std::cout<<"PC_SCHEDULE_OK sessions="<<experiments<<" ordered_callbacks="<<frames
             <<" output_bytes="<<checks<<" negative="<<negative<<'\n';
}
