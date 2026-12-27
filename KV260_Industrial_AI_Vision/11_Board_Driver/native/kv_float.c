/* 仅为 ARM FP32 复用已经逐像素检查的 BMP8 解码、灰度行处理和两次定点舍入。
 * 作为独立翻译单元编译。原 INT8 的 so 和审计哈希保持不变。
 * 输出 [1,3,256,256]，每通道独占一个平面。灰度转三通道的归一化表由 Python
 * 以 float32 顺序生成，无 fast-math，防止优化器在标准差运算中引入额外舍入。
 */
#include "kv_preprocess.c"
int kvi_f32_bmp(const uint8_t *data, size_t n, const float *lut, size_t lut_bytes,
                float *dst, size_t size) {
    if (!data || !lut || !dst || lut_bytes!=SIDE*3u*sizeof(float) || size!=AREA*3u*sizeof(float) ||
        (uintptr_t)dst%_Alignof(float) || (uintptr_t)lut%_Alignof(float) ||
        !separate(dst,size,lut,lut_bytes) || !separate(dst,size,data,n)) return -1;
    struct image im;
    if (!parse(data,n,&im)) return 0;
    const int fast=im.w>=3 && im.w<=384;
    union horizontal x;
    if (!init_horizontal(&x,im.w,fast)) return 0;
    uint8_t ring[TAPS][SIDE], gray[SIDE];
    const uint8_t *rows[TAPS];
    unsigned next=0;
    for (unsigned y=0; y<SIDE; ++y) {
        struct span s;
        if (!tent(im.h,y,&s)) return 0;
        /* 缩小时按比例扩大滤波半径，一行被多个垂直窗口引用时仅算一次。 */
        for (unsigned t=0; t<s.count; ++t) {
            unsigned j=s.first+t;
            if (j>=next) {
                unsigned r=im.top_down ? j : im.h-1-j;
                filter_row(&x,fast,im.pixels+r*im.pitch,ring[j%TAPS]);
                next=j+1;
            }
            rows[t]=ring[j%TAPS];
        }
        combine(&s,rows,gray);
        float *row=dst+y*SIDE;
        /* 依次写三个连续平面，避免昂贵的 NHWC 到 NCHW 转置。 */
        for (unsigned ch=0; ch<3; ++ch) {
            const float *table=lut+ch*SIDE;
            float *plane=row+ch*AREA;
            for (unsigned i=0; i<SIDE; ++i) plane[i]=table[gray[i]];
        }
    }
    return 1;
}
