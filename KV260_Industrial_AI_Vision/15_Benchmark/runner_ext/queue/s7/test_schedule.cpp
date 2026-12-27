// 只在 PC 运行。两名读者、额外协作者和消费者在错序、延迟及异常时必须满足顺序和所有权约束。
// 该夹具不访问 VART，也不代表 ARM 上的准备速度。
#define KQ_HOST_ONLY
#include "stream_s7.cpp"
#include <atomic>
#include <iostream>
#include <random>
#include <string>

namespace {
std::atomic<int> fault_part{-1};
std::atomic<size_t> stripes[8];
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
    require(policy==REUSE||policy==DYNAMIC,"invalid mode");
    const size_t n=index.size()/3;
    require(countSeen==n && receipts.size()==n,"callback missing");
    std::array<size_t,8> totals{};
    const auto first=event[EPOCH];
    uint64_t last=first;
    for(size_t i=0;i<n;i++){
        auto* t=&stamp[i*qFields];
        auto* e=&event[i*SExtra];
        const size_t bytes=index[i*3+1];
        const size_t lead=std::min(SDepth-1,(bytes+qLeadBytes-1)/qLeadBytes);
        const uint64_t sched=first+(rate?(UINT64_C(1000000000)*i)/rate:0);
        const uint64_t open=i>lead?stamp[(i-lead-1)*qFields+20]:first;
        const unsigned parts=bytes<=qLeadBytes?2:8;
        const unsigned kind=bytes<=qLeadBytes?0:2;
        require(e[FUSED]==kind,"fusion plan");
        require(e[EPOCH]==first && e[ARRIVAL]==sched && e[OPENED]==open && e[PIECES]==parts &&
                e[DUE]==std::max(sched,open),"arrival or gate");
        require(t[15]<=lead && t[14]<2 && t[17]+t[15]==i,"claim");
        require(e[DUE]<=t[16] && t[16]<=t[0] && t[0]<=t[1] &&
                t[1]<=t[2] && t[2]<=e[OFFER] && t[2]<=e[VERIFIED] && e[VERIFIED]<=t[3],"premature read");
        uint64_t end=0,prev=e[OFFER];
        for(unsigned u=0;u<8;++u){
            const auto* entry=e+JOBS+u*HCOUNT;
            if(u>=parts){
                for(unsigned z=0;z<HCOUNT;z++)require(!entry[z],"unassigned stripe");
                continue;
            }
            ++totals[u];
            if(!u&&!(policy==DYNAMIC&&parts==8))require(entry[CLAIM]==t[16] && entry[WHO_PLUS_ONE]==t[14]+1,"owner");
            else require(entry[CLAIM]>=prev,"stripe order");
            require(entry[WHO_PLUS_ONE]>=1&&entry[WHO_PLUS_ONE]<=std::min(parts,4u)&&
                    entry[CLAIM]<=entry[START]&&entry[START]<=entry[FINISH],"helper order");
            if(entry[WHO_PLUS_ONE]==4)require(entry[CLAIM]>=last && entry[FINISH]<=t[4],"consumer overlap");
            const auto start=bytes*u/parts,stop=bytes*(u+1)/parts;
            if(kind)require(entry[OFFSET_CRC]==start && entry[SIZE_CRC]==stop-start,"source");
            else require(!entry[SIZE_CRC]&&!entry[OFFSET_CRC]&&!entry[VALUE_CRC],"unneeded CRC");
            prev=entry[CLAIM];end=std::max(end,entry[FINISH]);
        }
        require(e[KERNEL_END]==end && t[3]>=end && t[3]<=t[19] && t[19]<=t[4] &&
                last<=t[4] && t[4]<=t[5] && t[5]<=t[6] && t[6]<=receipts[i] &&
                receipts[i]<=t[7] && t[7]<=t[20],"consumer release");
        if(kind)require(e[MERGE_START]>=end && e[VERIFIED]>=e[MERGE_START] && t[3]==e[VERIFIED],"merge");
        else require(e[VERIFIED]==t[2]&&!e[MERGE_START]&&t[3]==end,"serial");
        require(t[18]==index[3*i+2],"checksum");
        if(i>=SDepth)require(stamp[(i-SDepth)*qFields+20]<=t[16],"slot prematurely reused");
        last=t[20];
    }
    for(size_t u=0;u<8;u++)require(stripes[u]==totals[u],"stripe count");
}
} // namespace

extern "C" int ks5_part(const uint8_t* d,size_t n,const int8_t*,size_t bytes,
                         int8_t* target,size_t total,unsigned half,unsigned parts,unsigned kind,uint64_t* receipt){
    if(n<54 || parts<2 || parts>8 || half>=parts || int(half)==fault_part || bytes!=768 || total!=kInput)return 0;
    if((d[0]+half)%9==2)std::this_thread::yield();
    const auto expected=d[0];
    for(size_t k=1;k<6;k++)if(d[k]!=expected)return -1;
    stripes[half]++;
    if(kind){
        const auto a=n*half/parts,b=n*(half+1)/parts;
        receipt[0]=a;
        receipt[1]=b-a;
        receipt[2]=qReference(d+a,b-a);
        if(fault_part==-2 && half==2)receipt[0]++;
        if(fault_part==-3 && half==2)receipt[2]^=1;
    }
    const size_t start=(256u*half/parts)*768u,limit=(256u*(half+1)/parts)*768u;
    std::memset(target+start,expected,limit-start);
    return 1;
}

void dynamic_first(){
    // 锁内取任务的确定性测试。发布者尚未领取条带时，另一工作者应能拿到条带 0。
    JoinTable table;
    std::array<uint64_t,3> idx={0,qLeadBytes+1,0};
    std::array<uint64_t,qFields> times{};
    std::array<uint64_t,SExtra> extra{};
    SPool pool(idx.data(),1,250,DYNAMIC,table,times.data(),extra.data());
    std::lock_guard<std::mutex> lock(pool.mutex);
    auto& s=pool.slots[0];
    s.state=QSlot::FILLING;s.number=0;s.source=0;
    s.parts=8;s.next=8;s.remaining=8;
    STask next{};
    for(unsigned j=0;j<8;++j){
        require(pool.helper(1+j%3,0,next)&&next.i==0&&next.part==j,"shared order");
        require(extra[JOBS+j*HCOUNT+WHO_PLUS_ONE]==2+j%3,"shared claim");
    }
    require(!s.next&&!pool.helper(1,0,next),"duplicate work");
}

int main(){
    dynamic_first();
    require(ks7_abi()==0 && kq_abi()==0,"fixture ABI must not access hardware");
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
        uint64_t ev[8]={};
        int rc=ks7_stream(71,ix.data(),ix.size(),hz,mode,prep,lut,sizeof(lut),&ctx,seen,
                          scores.data(),scores.size(),stamp.data(),stamp.size(),extra.data(),extra.size(),ev,8,msg,sizeof(msg));
        if(must_fail){
            require(rc<0 && std::strstr(msg,must_fail),"injected error was accepted");
            ++negative;return;
        }
        require(rc==0,msg);
        check(ix,hz,mode,stamp,extra);
        require(std::is_sorted(ev,ev+8)&&ev[2]<=extra[EPOCH]&&ev[3]>=stamp[(n-1)*qFields+20],"wrapper times");
        checks+=n*kOutput;frames+=n;++experiments;
    };
    for(size_t n:{1,2,11,12,13,47,257,1760}){
        fixtures(n,false);
        for(auto plan:{REUSE,DYNAMIC})trip(0,plan);
    }
    for(int r=0;r<5;r++){
        fixtures(47,true);
        for(auto plan:{REUSE,DYNAMIC})trip(0,plan);
    }
    for(int k=0;k<12;++k){
        fixtures(137+3*k,true);
        trip(0,DYNAMIC);
    }
    fixtures(16,true);
    for(unsigned hz:{0,125,250,280,300,400}){
        for(auto plan:{REUSE,DYNAMIC})trip(hz,plan);
    }
    trip(501,DYNAMIC,"bad s7");
    trip(23,REUSE,"bad s7");
    trip(0,5,"bad s7");trip(0,-1,"bad s7");
    supported=false;trip(0,DYNAMIC,"bad s7");supported=true;
    const auto bytes=ix[1];ix[1]=UINT64_MAX;trip(250,REUSE,"invalid offset");ix[1]=bytes;
    for(auto plan:{REUSE,DYNAMIC}){
        ix[11]^=1;trip(0,plan,"CRC differs");ix[11]^=1;
        const int parts=8;
        {
            fault_part=-2;trip(0,plan,"non-contiguous");
            fault_part=-3;trip(0,plan,"CRC differs");
        }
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
