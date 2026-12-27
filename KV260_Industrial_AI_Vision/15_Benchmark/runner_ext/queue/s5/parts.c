// s5 采用原始 BMP8 白名单和 Q22 缩放。每个条带只写自己的输出区间。
// 位图按存储行递增扫描，可在输入行第一次进入行缓存时一同更新该条带的 ZIP CRC。
#ifdef S5_HOST_ONLY
#include "../../../../11_Board_Driver/native/kv_preprocess.c"
extern unsigned long crc32(unsigned long,const unsigned char*,unsigned);
#else
#if !defined(__aarch64__) || !defined(__ARM_NEON) || !defined(__ARM_FEATURE_CRC32)
#error "AArch64 NEON and CRC32 required"
#endif
#include "../../../../11_Board_Driver/native/accelerated/front.c"
#include <arm_acle.h>
#endif

static uint32_t append_crc(uint32_t crc,const uint8_t *p,size_t n){
#ifdef S5_HOST_ONLY
    return (uint32_t)crc32(crc,p,(unsigned)n);
#else
    uint32_t c=~crc;
    while(n>=8){
        uint64_t v;
        memcpy(&v,p,8);
        c=__crc32d(c,v);
        p+=8;n-=8;
    }
    if(n>=4){
        uint32_t u;
        memcpy(&u,p,4);
        c=__crc32w(c,u);
        p+=4;n-=4;
    }
    while(n){c=__crc32b(c,*p++);--n;}
    return ~c;
#endif
}

// 用实际宽度选择每个输出像素占用 4,8,...,32 个 Q22 系数。
// 原 132 字节固定步长中的空洞不再随每行进入一级缓存。全局坐标和逐项系数保持相同。
struct packed_plan {
    unsigned origin[SIDE];
    uint32_t coeff[SIDE*TAPS];
};
static int pack_plan(struct packed_plan *x,unsigned width,unsigned blocks){
    const unsigned len=blocks*4;
    if(blocks<1||len>TAPS||width<len)return 0;
    for(unsigned i=0;i<SIDE;i++){
        struct span s;
        if(!tent(width,i,&s)||s.count>len)return 0;
        unsigned beg=s.first+len>width?width-len:s.first;
        x->origin[i]=beg;
        uint32_t* dst=x->coeff+i*len;
        memset(dst,0,len*sizeof(*dst));
        memcpy(dst+(s.first-beg),s.k,s.count*sizeof(*dst));
    }
    return 1;
}

#ifdef S5_HOST_ONLY
static void packed_row(const struct packed_plan *x,const uint8_t *src,uint8_t *dst,unsigned blocks){
    for(unsigned i=0;i<SIDE;i++){
        uint32_t t[4]={0};
        const uint8_t *p=src+x->origin[i];
        const uint32_t *w=x->coeff+i*blocks*4;
        for(unsigned j=0;j<blocks*4;j++)t[j&3]+=(uint32_t)p[j]*w[j];
        dst[i]=(uint8_t)((HALF+t[0]+t[1]+t[2]+t[3])>>Q);
    }
}
#else
static inline __attribute__((always_inline)) uint32x4_t dot4(const uint8_t *src,const uint32_t *w,
                                                             unsigned blocks){
    uint32x4_t left=vdupq_n_u32(0),right=vdupq_n_u32(0);
    for(unsigned j=0;j<blocks/2;j++){
        uint16x8_t v=vmovl_u8(vld1_u8(src+8*j));
        left=vmlaq_u32(left,vmovl_u16(vget_low_u16(v)),vld1q_u32(w+8*j));
        right=vmlaq_u32(right,vmovl_high_u16(v),vld1q_u32(w+8*j+4));
    }
    if(blocks&1u){
        // 剩四个像素时只读取四字节，行末不能多读。
        const unsigned start=(blocks-1)*4;
        uint32_t tail;
        memcpy(&tail,src+start,sizeof tail);
        uint16x8_t v=vmovl_u8(vcreate_u8((uint64_t)tail));
        left=vmlaq_u32(left,vmovl_u16(vget_low_u16(v)),vld1q_u32(w+start));
    }
    return vaddq_u32(left,right);
}
static inline __attribute__((always_inline)) void packed_group(const struct packed_plan *x,
                                             const uint8_t *src,uint8_t *dst,unsigned blocks){
    const unsigned k=4*blocks;
    for(unsigned i=0;i<SIDE;i+=4){
        const unsigned *p=x->origin+i;
        const uint32_t *v=x->coeff+i*k;
        uint32x4_t a=dot4(src+p[0],v,blocks),b=dot4(src+p[1],v+k,blocks);
        uint32x4_t c=dot4(src+p[2],v+2*k,blocks),d=dot4(src+p[3],v+3*k,blocks);
        // 两次配对归约后每个 lane 对应一个输出像素，所有运算都保持无符号 32 位。
        uint32x4_t z=vpaddq_u32(vpaddq_u32(a,b),vpaddq_u32(c,d));
        uint16x4_t hi=vshrn_n_u32(vaddq_u32(z,vdupq_n_u32(HALF)),16);
        uint8x8_t bytes=vshrn_n_u16(vcombine_u16(hi,hi),6);
        uint32_t word=vget_lane_u32(vreinterpret_u32_u8(bytes),0);
        memcpy(dst+i,&word,sizeof word);
    }
}
static void packed_row(const struct packed_plan *x,const uint8_t *src,uint8_t *dst,unsigned blocks){
    switch(blocks){
        case 1:packed_group(x,src,dst,1);break;
        case 2:packed_group(x,src,dst,2);break;
        case 3:packed_group(x,src,dst,3);break;
        case 4:packed_group(x,src,dst,4);break;
        case 5:packed_group(x,src,dst,5);break;
        case 6:packed_group(x,src,dst,6);break;
        case 7:packed_group(x,src,dst,7);break;
        default:packed_group(x,src,dst,8);break;
    }
}
#endif

// policy 0 由调度器提前完成整张 CRC，1 为分段校验，2 为分段加紧凑系数。
// receipt 三项依次是相对 BMP 的字节偏移、长度和该字节区间的 CRC32。
int ks5_part(const uint8_t *data,size_t n,const int8_t *lut,size_t bytes,
             int8_t *dst,size_t size,unsigned part,unsigned count,unsigned policy,uint64_t *receipt) {
    if (!data || !lut || !dst || !receipt || bytes!=SIDE*3u || size!=AREA*3u ||
        count<2 || count>8 || part>=count || policy>2 || ((uintptr_t)receipt&7u) ||
        !separate(dst,size,lut,bytes) || !separate(dst,size,data,n) ||
        !separate(receipt,24,dst,size) || !separate(receipt,24,lut,bytes) || !separate(receipt,24,data,n)) return -1;
    struct image im;
    if (!parse(data,n,&im)) return 0;
    const unsigned w=im.w;
    const unsigned blocks=(w+511u)/512u;
    const int compact=policy==2 && w>384;
    union {
        union horizontal fallback;
        struct packed_plan packed;
#ifndef S5_HOST_ONLY
        union plan vector;
#endif
    } x;
    if(compact && !pack_plan(&x.packed,w,blocks))return 0;
#ifdef S5_HOST_ONLY
    const int fast=w>=3 && w<=384;
    if (!compact && !init_horizontal(&x.fallback,w,fast))return 0;
#else
    const unsigned taps=w<=384?0:((w+1023u)/1024u)*8u;
    const int use_vector=!compact && w>=16 && build_plan(&x.vector,w,taps);
    if (!compact && !use_vector && !init_horizontal(&x.fallback,w,0)) return 0;
    uint32_t table[SIDE];
    const uint8_t *src=(const uint8_t*)lut;
    for (unsigned j=0;j<SIDE;j++)
        table[j]=(unsigned)src[3*j]|((unsigned)src[3*j+1]<<8)|((unsigned)src[3*j+2]<<16);
#endif
    uint8_t ring[TAPS][SIDE],gray[SIDE];
    const uint8_t *rows[TAPS];
    const unsigned first=(part*SIDE)/count,end=((part+1u)*SIDE)/count;
    const int reverse=policy && !im.top_down;
    // 每个条带可以读取相邻滤波窗口中的像素，但只校验属于本段的连续原始字节。
    // 物理首段独占文件头，所有行填充也在校验范围内。
    const unsigned y0=im.h*first/SIDE,y1=im.h*end/SIDE;
    const unsigned r0=im.top_down?y0:im.h-y1, r1=im.top_down?y1:im.h-y0;
    const int header=im.top_down?part==0:part+1==count;
    const size_t begin=header?0:OFFSET+(size_t)im.pitch*r0;
    const size_t limit=OFFSET+(size_t)im.pitch*r1;
    size_t cursor=begin;
    uint32_t crc=0;
    unsigned next=0;
    if(limit>n||begin>limit)return 0;
    for(unsigned step=0;step<end-first;step++){
        const unsigned y=reverse?end-1-step:first+step;
        struct span s;
        if(!tent(im.h,y,&s))return 0;
        for(unsigned it=0;it<s.count;it++){
            const unsigned t=reverse?s.count-1-it:it;
            const unsigned j=s.first+t;
            const unsigned physical=im.top_down?j:im.h-j-1;
            const unsigned serial=policy?physical:j;
            if(serial>=next){
                const uint8_t *pixels=im.pixels+physical*im.pitch;
                if(policy && physical>=r0 && physical<r1){
                    const size_t stop=OFFSET+(size_t)(physical+1)*im.pitch;
                    if(stop<cursor||stop>limit)return 0;
                    crc=append_crc(crc,data+cursor,stop-cursor);
                    cursor=stop;
                }
                uint8_t* line=ring[serial%TAPS];
                if(compact)packed_row(&x.packed,pixels,line,blocks);
#ifdef S5_HOST_ONLY
                else filter_row(&x.fallback,fast,pixels,line);
#else
                else if(use_vector)resize_row(&x.vector,pixels,line,taps);
                else filter_row(&x.fallback,0,pixels,line);
#endif
                next=serial+1;
            }
            rows[t]=ring[serial%TAPS];
        }
        combine(&s,rows,gray);
#ifdef S5_HOST_ONLY
        for(unsigned i=0;i<SIDE;i++)memcpy(dst+3*(SIDE*y+i),lut+3*gray[i],3);
#else
        emit3(table,gray,(uint8_t*)dst+3*SIDE*y);
#endif
    }
    if(policy && cursor<limit)crc=append_crc(crc,data+cursor,limit-cursor);
    receipt[0]=policy?begin:0;
    receipt[1]=policy?limit-begin:0;
    receipt[2]=crc;
    return 1;
}
