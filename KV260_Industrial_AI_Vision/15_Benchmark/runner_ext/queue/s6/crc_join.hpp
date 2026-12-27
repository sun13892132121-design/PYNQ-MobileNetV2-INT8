#pragma once
// 仅用于独立 BMP 文件的 ZIP CRC32 拼接。初始变换来自系统 zlib，
// 不缓存图像、标签、校验值、从样本推得的长度或推理结果。
#include <cstdint>
#include <cstddef>

#ifdef KQ_HOST_ONLY
extern "C" unsigned long crc32_combine(unsigned long,unsigned long,long);
#else
#include <zlib.h>
#endif

namespace {
class JoinTable {
    // 原始 BMP 最大 4096*4096 + 1078 B，用 25 个二进制位覆盖。
    static constexpr unsigned nbits=25;
    uint32_t tab[nbits][8][16];
    bool ready=false;

    uint32_t move(unsigned pow,uint32_t crc)const noexcept {
        const auto& page=tab[pow];
        uint32_t value=0;
        for(unsigned n=0;n<8;n++){
            value^=page[n][crc&15u];
            crc>>=4;
        }
        return value;
    }
public:
    static constexpr size_t maxBytes=4096u*4096u+1078;
    static constexpr size_t bytes=sizeof(tab);

    void prepare(){
        uint32_t basis[32];
#if defined(ZLIB_VERNUM) && ZLIB_VERNUM >= 0x12c0
        const auto op=::crc32_combine_gen(1);
        for(unsigned i=0;i<32;i++){
            basis[i]=static_cast<uint32_t>(::crc32_combine_op(uint32_t(1)<<i,0,op));
        }
#else
        for(unsigned i=0;i<32;i++){
            basis[i]=static_cast<uint32_t>(::crc32_combine(uint32_t(1)<<i,0,1));
        }
#endif
        // 第 p 页是左半段的 CRC 向前推进 2^p 个字节。
        // 将每个 4 位输入预先展开，查询时每一页最多 8 次读表。
        for(unsigned p=0;p<nbits;p++){
            if(p){
                for(auto& col:basis)col=move(p-1,col);
            }
            for(unsigned n=0;n<8;n++){
                auto& lane=tab[p][n];
                lane[0]=0;
                for(unsigned k=0;k<4;k++){
                    const unsigned high=1u<<k;
                    for(unsigned lo=0;lo<high;lo++)
                        lane[lo+high]=lane[lo]^basis[n*4+k];
                }
            }
        }
        ready=true;
    }
    bool combine(uint32_t a,uint32_t b,size_t n,uint32_t& out)const noexcept {
        if(!ready||!n||n>maxBytes)return false;
        unsigned p=0;
        for(;n;n>>=1,++p){
            if(n&1u)a=move(p,a);
        }
        out=a^b;
        return true;
    }
};
static_assert(JoinTable::bytes==12800,"unexpected size");
} // namespace

// 独立的非计时验证。逐项核对 table 与 zlib 的 crc32_combine。
// 调用方提供三元组 (left_crc, right_crc, bytes_of_right) 及期望拼接值。
// 使用预先读出的原始 BMP 字节再算期望，从而能检查两种实现共同出错的情况。
extern "C" int ks6_verify_join(const uint64_t* items,size_t words)noexcept {
    if(!items||!words||words%4||words>4u*65536u||(reinterpret_cast<uintptr_t>(items)&7u))return -1;
    JoinTable table;
    table.prepare();
    for(size_t k=0;k<words;k+=4){
        const auto a=items[k],b=items[k+1],bytes=items[k+2],expected=items[k+3];
        if(a>UINT32_MAX||b>UINT32_MAX||expected>UINT32_MAX||!bytes||bytes>JoinTable::maxBytes)return -1;
        uint32_t out=0;
        if(!table.combine(static_cast<uint32_t>(a),static_cast<uint32_t>(b),bytes,out))return -1;
        const auto ref=static_cast<uint32_t>(::crc32_combine(a,b,static_cast<long>(bytes)));
        if(out!=ref||out!=expected)return 0;
    }
    return 1;
}

extern "C" unsigned ks6_combiner()noexcept {
#if defined(ZLIB_VERNUM) && ZLIB_VERNUM >= 0x12c0
    return 2;
#else
    return 1;
#endif
}
