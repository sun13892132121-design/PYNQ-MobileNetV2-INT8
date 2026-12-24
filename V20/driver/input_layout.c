/* V18 uses these two original V17 functions. No hardware access. */
#include <stdint.h>
#ifdef __ARM_NEON
#include <arm_neon.h>
#endif

static int v16_range(const void *p, uint32_t size) {
    return p && size && (uintptr_t)p <= UINTPTR_MAX - (size - 1u);
}

static int v16_disjoint(const void *a, uint32_t n, const void *b, uint32_t m) {
    const uintptr_t x = (uintptr_t)a, y = (uintptr_t)b;
    return x <= y ? y - x >= n : x - y >= m;
}

/* One op000 dynamic input window. Source is contiguous CHW INT8.
 * begin/end count rows in the padded 257x257x4 image. With the V15 schedule
 * they are [0,127), [126,253), [252,257). Recreate padding on every call.
 */
int v16_pack_stem(const uint8_t *chw, uint32_t src_bytes,
                  uint8_t *view, uint32_t dst_bytes,
                  uint32_t begin, uint32_t end) {
    if (src_bytes != 3u*256u*256u || begin >= end || end > 257u ||
        dst_bytes != (end-begin)*257u*4u ||
        !v16_range(chw,src_bytes) || !v16_range(view,dst_bytes) ||
        !v16_disjoint(chw,src_bytes,view,dst_bytes)) return 1;

    if (!begin) {
        __builtin_memset(view, 0, 257u*4u);
        view += 257u*4u;
        begin = 1;
    }
    for (uint32_t y = begin; y < end; ++y, view += 257u*4u) {
        const uint8_t *line = chw + (y-1u)*256u;
        __builtin_memset(view, 0, 4);
#ifdef __ARM_NEON
        for (uint32_t x = 0; x < 256; x += 16) {
            uint8x16x4_t q;
            q.val[0] = vld1q_u8(line + x);
            q.val[1] = vld1q_u8(line + 65536u + x);
            q.val[2] = vld1q_u8(line + 131072u + x);
            q.val[3] = vdupq_n_u8(0);
            vst4q_u8(view + 4u*(1u+x), q);
        }
#else
        for (uint32_t x = 0; x < 256; ++x) {
            uint8_t *pixel = view + 4u*(1u+x);
            pixel[0] = line[x];
            pixel[1] = line[65536u + x];
            pixel[2] = line[131072u + x];
            pixel[3] = 0;
        }
#endif
    }
    return 0;
}

void apply_lut(const uint8_t *src,const int8_t *lut,int8_t *dst){
 for(unsigned i=0;i<65536;i++) {
  unsigned x=src[i];
  dst[i]=lut[x];dst[i+65536]=lut[x+256];dst[i+131072]=lut[x+512];
 }
}
