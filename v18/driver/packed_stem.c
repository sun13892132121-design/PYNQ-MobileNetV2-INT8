/* build_prep.py prepends the frozen V17 BMP8 decoder and Q22 filters.
 * Return 1 = complete 257x257x4 input, 0 = use original path,
 * -1 = invalid ABI. Never launch hardware unless a path has succeeded.
 */
#if !defined(__BYTE_ORDER__) || __BYTE_ORDER__ != __ORDER_LITTLE_ENDIAN__
#error "The four-channel word layout requires a little-endian target"
#endif

static int separate(const void *a, size_t n, const void *b, size_t m) {
    const uintptr_t i=(uintptr_t)a, j=(uintptr_t)b;
    return i<=j ? j-i>=n : i-j>=m;
}

uint32_t v18_prep_abi(void) { return 0x180001u; }

int v18_bmp_stem(const uint8_t *data, size_t n,
                 const uint32_t *lut, size_t lut_bytes,
                 uint32_t *dst, size_t size) {
    enum { WIDTH=SIDE+1 };
    if (!data || !lut || !dst || lut_bytes!=SIDE*4u || size!=WIDTH*WIDTH*4u ||
        (((uintptr_t)lut | (uintptr_t)dst) & 3u) ||
        !separate(dst,size,lut,lut_bytes) || !separate(dst,size,data,n))
        return -1;
    struct image im;
    if (!parse(data,n,&im)) return 0;
    for (unsigned i=0; i<SIDE; ++i)
        if (lut[i]>>24) return -1;
    const int fast=im.w>=3 && im.w<=384;
    union horizontal x;
    if (!init_horizontal(&x,im.w,fast)) return 0;
    uint8_t ring[TAPS][SIDE], gray[SIDE];
    const uint8_t *rows[TAPS];
    unsigned next=0;
    memset(dst,0,WIDTH*sizeof(*dst));
    for (unsigned y=0; y<SIDE; ++y) {
        struct span f;
        if (!tent(im.h,y,&f)) return 0;
        for (unsigned t=0; t<f.count; ++t) {
            unsigned j=f.first+t;
            if (j>=next) {
                unsigned r=im.top_down ? j : im.h-1-j;
                filter_row(&x,fast,im.pixels+r*im.pitch,ring[j%TAPS]);
                next=j+1;
            }
            rows[t]=ring[j%TAPS];
        }
        combine(&f,rows,gray);
        /* The row is already rounded to uint8 as in the original function.
         * Each table word is [q0, q1, q2, 0] at increasing byte addresses. */
        uint32_t *line=dst+(y+1u)*WIDTH;
        *line++=0;
        for (unsigned i=0; i<SIDE; i+=4) {
            const uint32_t a=lut[gray[i]], b=lut[gray[i+1]];
            const uint32_t c=lut[gray[i+2]], d=lut[gray[i+3]];
            line[i]=a;
            line[i+1]=b;
            line[i+2]=c;
            line[i+3]=d;
        }
    }
    return 1;
}
