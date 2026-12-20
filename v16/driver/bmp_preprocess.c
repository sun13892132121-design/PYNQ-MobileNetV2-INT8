/*
 * Exact two-pass grayscale bilinear resampling for MobileNetV2 input.
 * Only the validated BMP8 subset is decoded here; everything else is
 * delegated to Pillow. No global state, cache of images or heap allocation.
 */
#include <stdint.h>
#include <stddef.h>
#include <string.h>

enum { SIDE=256, AREA=SIDE*SIDE, OFFSET=1078, MAX_SIDE=4096, TAPS=32,
       Q=22, HALF=1<<(Q-1) };

void apply_lut(const uint8_t *src, const int8_t *lut, int8_t *dst);

static unsigned le16(const uint8_t *p) {
    return (unsigned)p[0] | ((unsigned)p[1]<<8);
}

static uint32_t le32(const uint8_t *p) {
    return le16(p) | ((uint32_t)le16(p+2)<<16);
}

struct image {
    const uint8_t *pixels;
    unsigned w, h, pitch, top_down;
};

static int parse(const uint8_t *p, size_t n, struct image *im) {
    if (!p || n < OFFSET || p[0]!='B' || p[1]!='M' ||
        le32(p+2)!=n || le32(p+6)!=0 || le32(p+10)!=OFFSET ||
        le32(p+14)!=40 || le16(p+26)!=1 || le16(p+28)!=8 ||
        le32(p+30)!=0 || (le32(p+46)!=256 && le32(p+46)!=0) ||
        le32(p+50)>256) return 0;

    const uint32_t w=le32(p+18), signed_h=le32(p+22);
    const unsigned top=signed_h>>31;
    const uint32_t h=top ? 0u-signed_h : signed_h;
    if (!w || w>MAX_SIDE || !h || h>MAX_SIDE) return 0;
    const unsigned pitch=(w+3u)&~3u, size=pitch*h;
    if (n!=OFFSET+size || (le32(p+34)!=0 && le32(p+34)!=size)) return 0;
    for (unsigned i=0; i<256; i++) {
        /* BGRA, alpha/reserved 0. No indexed-color or inverted palettes. */
        if (le32(p+54+4*i) != i*0x010101u) return 0;
    }
    *im=(struct image){p+OFFSET,w,h,pitch,top};
    return 1;
}

struct span { unsigned first, count; uint32_t k[TAPS]; };
struct trio { unsigned first; uint32_t a,b,c; };

/* Coordinates are in units of 1/512 pixel. The tent expands on reduction.
 * Clip at image edges, renormalize, round each coefficient to Q22.
 * For n <= 4096 the support contains at most 32 positive coefficients;
 * the largest pixel sum is below 256 * (2^22 + 32), fitting uint32_t.
 */
static int tent(unsigned n, unsigned i, struct span *s) {
    const int center=(int)((2*i+1)*n), radius=(n>SIDE ? 2*(int)n : 512);
    const int left=center-radius+256;
    const unsigned first=left<=0 ? 0u : (unsigned)left/512;
    const unsigned edge=(unsigned)(center+radius+255)/512;
    const unsigned stop=edge<n ? edge : n;
    if (stop<=first || stop-first>TAPS) return 0;
    s->first=first;
    s->count=stop-first;
    uint32_t total=0;
    for (unsigned j=0; j<s->count; j++) {
        int d=(int)((first+j)*512+256)-center;
        s->k[j]=(unsigned)(radius-(d<0 ? -d : d));
        total+=s->k[j];
    }
    if (!total) return 0;
    for (unsigned j=0; j<s->count; j++)
        s->k[j]=(uint32_t)((((uint64_t)s->k[j]<<Q)+total/2)/total);
    return 1;
}

union horizontal {
    struct trio fast[SIDE];
    struct span full[SIDE];
};

static int init_horizontal(union horizontal *x, unsigned w, int fast) {
    for (unsigned j=0; j<SIDE; j++) {
        if (fast) {
            /* For widths 3..384 the clipped filter uses at most 3 pixels.
             * Pad with zero coefficients, never read row padding. */
            struct span s;
            if (!tent(w,j,&s) || s.count>3) return 0;
            unsigned first=s.first>w-3 ? w-3 : s.first;
            uint32_t k[3]={0};
            for (unsigned t=0; t<s.count; t++) k[t+s.first-first]=s.k[t];
            x->fast[j]=(struct trio){first,k[0],k[1],k[2]};
        } else if (!tent(w,j,&x->full[j])) return 0;
    }
    return 1;
}

static void filter_row(const union horizontal *x, int fast,
                       const uint8_t *src, uint8_t *dst) {
    if (fast) {
        for (unsigned i=0; i<SIDE; i++) {
            const struct trio *f=x->fast+i;
            const uint8_t *v=src+f->first;
            dst[i]=(uint8_t)((HALF + f->a*v[0] + f->b*v[1] + f->c*v[2])>>Q);
        }
    } else {
        for (unsigned i=0; i<SIDE; i++) {
            const struct span *f=x->full+i;
            uint32_t value=HALF;
            for (unsigned t=0; t<f->count; t++)
                value+=f->k[t]*src[f->first+t];
            dst[i]=(uint8_t)(value>>Q);
        }
    }
}

static void combine(const struct span *f, const uint8_t *const *rows,
                    uint8_t *restrict dst) {
    if (f->count==2) {
        const uint32_t a=f->k[0], b=f->k[1];
        for (unsigned i=0; i<SIDE; i++)
            dst[i]=(uint8_t)((HALF+a*rows[0][i]+b*rows[1][i])>>Q);
    } else if (f->count==3) {
        const uint32_t a=f->k[0], b=f->k[1], c=f->k[2];
        for (unsigned i=0; i<SIDE; i++)
            dst[i]=(uint8_t)((HALF+a*rows[0][i]+b*rows[1][i]+c*rows[2][i])>>Q);
    } else {
        uint32_t sum[SIDE];
        for (unsigned i=0; i<SIDE; i++) sum[i]=HALF;
        for (unsigned t=0; t<f->count; t++)
            for (unsigned i=0; i<SIDE; i++) sum[i]+=f->k[t]*rows[t][i];
        for (unsigned i=0; i<SIDE; i++) dst[i]=(uint8_t)(sum[i]>>Q);
    }
}

/* C ABI: 1=success, 0=use Pillow, -1=invalid destination or LUT.
 * Caller supplies independent byte buffers. The uint8 rounding after
 * horizontal resampling is essential for matching the V15 Pillow path.
 */
int v16_bmp_lut(const uint8_t *data, size_t n, const int8_t *lut, size_t lut_n,
                uint8_t *raw, size_t raw_n, int8_t *q, size_t q_n) {
    if (!lut || !raw || !q || lut_n!=3*SIDE || raw_n!=AREA || q_n!=3*AREA)
        return -1;
    struct image im;
    if (!parse(data,n,&im)) return 0;
    const int fast=im.w>=3 && im.w<=384;
    union horizontal x;
    if (!init_horizontal(&x,im.w,fast)) return 0;
    uint8_t ring[TAPS][SIDE];
    const uint8_t *rows[TAPS];
    unsigned next=0;
    for (unsigned y=0; y<SIDE; y++) {
        struct span f;
        if (!tent(im.h,y,&f)) return 0;
        for (unsigned t=0; t<f.count; t++) {
            unsigned j=f.first+t;
            if (j>=next) {
                unsigned r=im.top_down ? j : im.h-1-j;
                filter_row(&x,fast,im.pixels+r*im.pitch,ring[j%TAPS]);
                next=j+1;
            }
            rows[t]=ring[j%TAPS];
        }
        combine(&f,rows,raw+y*SIDE);
    }
    apply_lut(raw,lut,q);
    return 1;
}
