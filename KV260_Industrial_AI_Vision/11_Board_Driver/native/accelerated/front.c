/* Cortex-A53 图像缩放实验。仅优化灰度 BMP8 的像素运算，不改输入图的语义。
 * 旧函数改本地符号名后直接引用，沿用同一份严格格式检查、坐标、Q22 系数和两次舍入。
 * 原始 V20、已验证的 KV260 库都保留。ARM 数据流不接触物理地址或 FPGA 配置。
 */
#include <arm_neon.h>
#define kvi_dpu_bmp original_dpu
#define v18_bmp_stem original_stem
#include "../kv_preprocess.c"
#undef kvi_dpu_bmp
#undef v18_bmp_stem

/* 不缓存图片，不依赖图像尺寸正好是 300，不能根据标签选择计算方式。
 * 常见宽度 16..384 按八个相邻输出做一个小表。一个输入段最多占 16 字节。
 * idx[t][i] 是输出像素 i 的第 t 个 tap 在输入段中的下标，缺项一律乘 0。
 * 右边缘向左移动整个读取窗口，保证 vld1q 不读到行尾以外。
 */
struct compact {
    uint8_t idx[3][8];
    uint32_t coeff[3][8];
    unsigned first;
};
struct wide {
    unsigned first;
    uint32_t k[TAPS];
};
union plan {
    struct compact table[SIDE/8];
    struct wide span[SIDE];
};

static int build_plan(union plan *p,unsigned w,unsigned width){
    if(width==0){
        for(unsigned g=0;g<SIDE/8;g++){
            struct compact *a=p->table+g;
            memset(a,0,sizeof *a);
            for(unsigned lane=0;lane<8;lane++){
                struct span s;
                if(!tent(w,g*8+lane,&s)||s.count>3)return 0;
                if(!lane)a->first=s.first+16>w?w-16:s.first;
                if(s.first<a->first||s.first+s.count>a->first+16)return 0;
                for(unsigned t=0;t<s.count;t++){
                    a->idx[t][lane]=(uint8_t)(s.first+t-a->first);
                    a->coeff[t][lane]=s.k[t];
                }
            }
        }
    }else{
        for(unsigned i=0;i<SIDE;i++){
            struct span s;
            struct wide *a=p->span+i;
            if(!tent(w,i,&s)||s.count>width||width>w)return 0;
            a->first=s.first+width>w?w-width:s.first;
            memset(a->k,0,sizeof(*a->k)*width);
            // 系数和窗口一同平移，尤其不能把边界补零当成输入黑边。
            memcpy(a->k+(s.first-a->first),s.k,sizeof(*a->k)*s.count);
        }
    }
    return 1;
}

static inline void compact_row(const struct compact *p,const uint8_t *src,uint8_t *dst){
    for(unsigned g=0;g<SIDE/8;g++){
        const struct compact *a=p+g;
        uint8x16_t bytes=vld1q_u8(src+a->first);
        uint32x4_t lo=vdupq_n_u32(HALF),hi=vdupq_n_u32(HALF);
        // 不用带饱和的 int16 乘加。255 乘 Q22 系数，再加 HALF 的上界可放入 uint32。
        for(unsigned t=0;t<3;t++){
            uint16x8_t v=vmovl_u8(vqtbl1_u8(bytes,vld1_u8(a->idx[t])));
            lo=vmlaq_u32(lo,vmovl_u16(vget_low_u16(v)),vld1q_u32(&a->coeff[t][0]));
            hi=vmlaq_u32(hi,vmovl_high_u16(v),vld1q_u32(&a->coeff[t][4]));
        }
        // 先丢低 16 位，再右移 6 位，合计 22。前面已加半个单位，只舍入一次。
        uint16x8_t v=vcombine_u16(vshrn_n_u32(lo,16),vshrn_n_u32(hi,16));
        vst1_u8(dst+g*8,vshrn_n_u16(v,6));
    }
}
static inline __attribute__((always_inline)) void wide_row(const struct wide *p,
            const uint8_t *src,uint8_t *dst,unsigned blocks){
    for(unsigned i=0;i<SIDE;i++){
        const struct wide *a=p+i;
        uint32x4_t lo=vdupq_n_u32(0),hi=vdupq_n_u32(0);
        const uint8_t *x=src+a->first;
        for(unsigned j=0;j<blocks;j++){
            // 8 个 8 位原始像素一次载入。拆成两组 4 路，各组互不依赖，最后横向求和。
            const uint16x8_t u=vmovl_u8(vld1_u8(x+j*8));
            lo=vmlaq_u32(lo,vmovl_u16(vget_low_u16(u)),vld1q_u32(a->k+j*8));
            hi=vmlaq_u32(hi,vmovl_high_u16(u),vld1q_u32(a->k+j*8+4));
        }
        dst[i]=(uint8_t)((vaddvq_u32(vaddq_u32(lo,hi))+HALF)>>Q);
    }
}
static inline void resize_row(const union plan *p,const uint8_t *src,uint8_t *dst,unsigned taps){
    switch(taps){
        case 0:compact_row(p->table,src,dst);break;
        case 8:wide_row(p->span,src,dst,1);break;
        case 16:wide_row(p->span,src,dst,2);break;
        case 24:wide_row(p->span,src,dst,3);break;
        default:wide_row(p->span,src,dst,4);break;
    }
}

/* DPU 的高地址第四个字节不能写出目标。用 32 位 little-endian 字打包 4 个 RGB 像素，
 * 最后一次 12 字节 memcpy 在未对齐的调用方缓冲上也有效。V21 则原样写四字节并补顶、左零。 */
static inline void emit3(const uint32_t *lut,const uint8_t *gray,uint8_t *dst){
    for(unsigned i=0;i<SIDE;i+=4){
        uint32_t a=lut[gray[i]],b=lut[gray[i+1]],c=lut[gray[i+2]],d=lut[gray[i+3]];
        uint32_t y[3]={a|(b<<24),(b>>8)|(c<<16),(c>>16)|(d<<8)};
        memcpy(dst+i*3,y,sizeof y);
    }
}
static inline void emit4(const uint32_t *lut,const uint8_t *gray,uint8_t *dst){
    uint32_t zero=0;
    memcpy(dst,&zero,4);
    for(unsigned i=0;i<SIDE;i++){
        uint32_t u=lut[gray[i]];
        memcpy(dst+4*(i+1),&u,4);
    }
}
static int render(const uint8_t *data,size_t n,const void *lut,size_t bytes,void *dst,size_t size,int v21){
    const unsigned channels=v21?4:3;
    const unsigned stride=v21?257u*4:SIDE*3;
    if(!data||!lut||!dst||bytes!=SIDE*channels||size!=stride*(SIDE+(unsigned)v21)||
       !separate(dst,size,lut,bytes)||!separate(dst,size,data,n))return -1;
    if(v21&&(((uintptr_t)lut|(uintptr_t)dst)&3u))return -1;
    struct image im;
    if(!parse(data,n,&im))return 0;
    const unsigned w=im.w;
    // n/128 是降采样的三角核支持区宽度，以 8 个 tap 为一组向上取整。
    const unsigned taps=w<=384?0:((w+1023u)/1024u)*8u;
    union plan x;
    if(w<16||!build_plan(&x,w,taps)){
        return v21?original_stem(data,n,lut,bytes,dst,size):original_dpu(data,n,lut,bytes,dst,size);
    }
    uint32_t table[SIDE];
    if(v21){
        memcpy(table,lut,sizeof table);
        for(unsigned j=0;j<SIDE;j++)if(table[j]>>24)return -1;
    }else{
        const uint8_t *src=lut;
        for(unsigned j=0;j<SIDE;j++)
            table[j]=(unsigned)src[3*j]|((unsigned)src[3*j+1]<<8)|((unsigned)src[3*j+2]<<16);
    }
    uint8_t ring[TAPS][SIDE],gray[SIDE];
    const uint8_t *rows[TAPS];
    unsigned next=0;
    uint8_t *line=dst;
    if(v21){ memset(line,0,stride);line+=stride; }
    for(unsigned y=0;y<SIDE;y++,line+=stride){
        struct span s;
        if(!tent(im.h,y,&s))return 0;
        for(unsigned t=0;t<s.count;t++){
            unsigned j=s.first+t;
            if(j>=next){
                unsigned row=im.top_down?j:im.h-j-1;
                resize_row(&x,im.pixels+im.pitch*row,ring[j%TAPS],taps);
                next=j+1;
            }
            rows[t]=ring[j%TAPS];
        }
        combine(&s,rows,gray);
        if(v21)emit4(table,gray,line);else emit3(table,gray,line);
    }
    return 1;
}
int kvi_dpu_bmp(const uint8_t *data,size_t n,const int8_t *lut,size_t bytes,int8_t *dst,size_t size){
    return render(data,n,lut,bytes,dst,size,0);
}
int v18_bmp_stem(const uint8_t *data,size_t n,const uint32_t *lut,size_t bytes,uint32_t *dst,size_t size){
    return render(data,n,lut,bytes,dst,size,1);
}
