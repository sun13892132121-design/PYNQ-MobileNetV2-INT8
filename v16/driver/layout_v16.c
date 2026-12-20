/* Two byte-layout helpers for the original V15 packet ABI. No DMA or MMIO.
 * Build alongside transfer.c or append this file. Buffers belong to the caller.
 * Input lengths are exact accessible slice lengths in bytes, not BO capacities.
 */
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

static inline void v16_copy_row(const uint8_t *src, uint8_t *dst) {
#ifdef __ARM_NEON
    for (uint32_t x = 0; x < 512; x += 64) {
        uint8x16_t a = vld1q_u8(src + x);
        uint8x16_t b = vld1q_u8(src + x + 16);
        uint8x16_t c = vld1q_u8(src + x + 32);
        uint8x16_t d = vld1q_u8(src + x + 48);
        vst1q_u8(dst + x, a);
        vst1q_u8(dst + x + 16, b);
        vst1q_u8(dst + x + 32, c);
        vst1q_u8(dst + x + 48, d);
    }
#else
    __builtin_memcpy(dst, src, 512);
#endif
}

/* op000 RX is already interleaved in groups of 4 channels. Copy it into
 * op001 scratch packets, keeping their headers and coefficient tails intact.
 * table is a contiguous little-endian uint32[24][8] descriptor array.
 * Caller must have finished receiving op000, with exclusive access to both
 * buffers, and must still flush the completed scratch packets before DMA.
 */
int v16_stem_to_dw(const uint32_t *table, uint32_t count,
                   const uint8_t *rx, uint32_t rx_bytes,
                   uint8_t *tx, uint32_t tx_bytes) {
    enum { groups = 8, pitch = 128*128, row_bytes = 130*4,
           packet_bytes = 4*(16+130*130+21), table_bytes = 24*8*4 };
    if (count != 24 || rx_bytes != groups*pitch*4 ||
        tx_bytes != groups*packet_bytes || ((uintptr_t)table & 3u) ||
        !v16_range(table,table_bytes) || !v16_range(rx,rx_bytes) ||
        !v16_range(tx,tx_bytes) || !v16_disjoint(rx,rx_bytes,tx,tx_bytes) ||
        !v16_disjoint(table,table_bytes,tx,tx_bytes) ||
        !v16_disjoint(table,table_bytes,rx,rx_bytes)) return 1;

    /* Fail before writing any output if the tile order or geometry changed.
     * The first and third columns locate op000 TX and are never dereferenced.
     */
    for (uint32_t i = 0; i < count; ++i) {
        const uint32_t *d = table + i*8u;
        uint32_t y = (i/groups)*63u, g = i%groups;
        uint32_t pixels = (y == 126 ? 2u : 63u)*128u;
        if (d[1] != y*groups*128u + g*pixels || d[3] != pixels ||
            d[4] != 1 || d[5] != g*4u*pitch + y*128u ||
            d[6] != pixels || d[7] != pitch) return 2;
    }
    /* Derive byte offsets from the checked geometry, never untrusted pointers. */
    for (uint32_t i = 0; i < count; ++i) {
        uint32_t first = (i/groups)*63u, g = i%groups;
        uint32_t rows = first == 126 ? 2u : 63u;
        const uint8_t *s = rx + (first*groups + g*rows)*512u;
        uint8_t *base = tx + g*packet_bytes + 16u*4u;
        if (!first) {
            __builtin_memset(base, 0, row_bytes);
            __builtin_memset(base + 129u*row_bytes, 0, row_bytes);
        }
        for (uint32_t y = 0; y < rows; ++y) {
            uint8_t *d = base + (first+1u+y)*row_bytes;
            __builtin_memset(d, 0, 4);
            v16_copy_row(s + y*512u, d+4);
            __builtin_memset(d+516, 0, 4);
        }
    }
    return 0;
}
