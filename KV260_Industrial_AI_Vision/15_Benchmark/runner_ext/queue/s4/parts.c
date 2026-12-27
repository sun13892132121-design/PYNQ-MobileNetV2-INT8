/* s4 各自从原图计算分到的输出行。任何线程都不能覆盖其他行。
 * 输入 BMP、Q22、边界夹取、两次舍入、输出有符号 RGB 布局与 v1 兼容。
 * 只在 PC 夹具上用 S4_HOST_ONLY 切换到原有标量行滤波。 */
#ifdef S4_HOST_ONLY
#include "../../../../11_Board_Driver/native/kv_preprocess.c"
#else
#if !defined(__aarch64__) || !defined(__ARM_NEON)
#error "board build requires AArch64 with Advanced SIMD"
#endif
#include "../../../../11_Board_Driver/native/accelerated/front.c"
#endif

/* 起点和终点按 256 个目标行的绝对位置给出。切分在输出端，不能先裁剪原图，
 * 所有分界处的滤波窗口继续访问相邻行。
 * 原图、量化表只读共享，水平系数与环形行缓存为每个执行线程私有。 */
int ks4_part(const uint8_t *data,size_t n,const int8_t *lut,size_t bytes,
             int8_t *dst,size_t size,unsigned part,unsigned count) {
    if (!data || !lut || !dst || bytes!=SIDE*3u || size!=AREA*3u || count<2 || count>4 || part>=count ||
        !separate(dst,size,lut,bytes) || !separate(dst,size,data,n)) return -1;
    struct image im;
    if (!parse(data,n,&im)) return 0;
    const unsigned w=im.w;
#ifdef S4_HOST_ONLY
    const int fast=w>=3 && w<=384;
    union horizontal x;
    if (!init_horizontal(&x,w,fast)) return 0;
#else
    const unsigned taps=w<=384?0:((w+1023u)/1024u)*8u;
    /* v1 的向量路径对宽度和滤波窗口有要求。对更窄的图仍按标量处理条带。
     * 这里不能直接调用 original_dpu 写整张图。 */
    union { union plan vector; union horizontal fallback; } x;
    const int use_vector=w>=16 && build_plan(&x.vector,w,taps);
    if (!use_vector && !init_horizontal(&x.fallback,w,0)) return 0;
    uint32_t table[SIDE];
    const uint8_t *src=(const uint8_t*)lut;
    for (unsigned j=0;j<SIDE;j++)
        table[j]=(unsigned)src[3*j]|((unsigned)src[3*j+1]<<8)|((unsigned)src[3*j+2]<<16);
#endif
    uint8_t ring[TAPS][SIDE],gray[SIDE];
    const uint8_t *rows[TAPS];
    unsigned next=0;
    const unsigned first=(part*SIDE)/count, end=((part+1u)*SIDE)/count;
    for (unsigned y=first;y<end;y++) {
        struct span s;
        if (!tent(im.h,y,&s)) return 0;
        for (unsigned t=0;t<s.count;t++) {
            const unsigned j=s.first+t;
            if (j>=next) {
                const unsigned row=im.top_down?j:im.h-j-1;
                const uint8_t *pixels=im.pixels+row*im.pitch;
#ifdef S4_HOST_ONLY
                filter_row(&x,fast,pixels,ring[j%TAPS]);
#else
                if (use_vector) resize_row(&x.vector,pixels,ring[j%TAPS],taps);
                else filter_row(&x.fallback,0,pixels,ring[j%TAPS]);
#endif
                next=j+1;
            }
            rows[t]=ring[j%TAPS];
        }
        combine(&s,rows,gray);
#ifdef S4_HOST_ONLY
        for (unsigned i=0;i<SIDE;i++)
            memcpy(dst+3*(SIDE*y+i),lut+3*gray[i],3);
#else
        emit3(table,gray,(uint8_t*)dst+3*SIDE*y);
#endif
    }
    return 1;
}
