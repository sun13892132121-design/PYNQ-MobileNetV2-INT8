// V2 AXI DMA simple mode. Use only MMIO mappings owned by the active overlay.
#include <stdint.h>
#include <time.h>

static double now(void) {
    struct timespec t;
    clock_gettime(CLOCK_MONOTONIC, &t);
    return t.tv_sec + t.tv_nsec * 1e-9;
}

double launch(volatile uint32_t *ctrl, volatile uint32_t *dma,
             uint32_t src, uint32_t dst, uint32_t send_bytes,
             uint32_t receive_bytes, double timeout) {
    double deadline = now() + timeout;
    __sync_synchronize();
    ctrl[0] = 1;
    ctrl[0] = 2;
    dma[1] = 0x7000;
    dma[13] = 0x7000;
    dma[18] = dst;
    dma[19] = 0;
    dma[22] = receive_bytes;
    dma[6] = src;
    dma[7] = 0;
    dma[10] = send_bytes;
    __sync_synchronize();
    return deadline;
}

int finish(volatile uint32_t *ctrl, volatile uint32_t *dma, double deadline) {
    for (unsigned i = 0; ; ++i) {
        uint32_t tx = dma[1], rx = dma[13];
        if ((tx | rx) & 0x70) return 1;
        if ((tx & rx & 0x1000) && (ctrl[1] & 0x200)) break;
        if ((i & 255) == 0 && now() >= deadline) return 2;
    }
    __sync_synchronize();
    if (ctrl[1] & 0x400) return 3;
    if (!(dma[1] & dma[13] & 2)) return 4;
    return 0;
}

int transfer(volatile uint32_t *ctrl, volatile uint32_t *dma,
             uint32_t src, uint32_t dst, uint32_t tx, uint32_t rx, double timeout) {
    double deadline = launch(ctrl, dma, src, dst, tx, rx, timeout);
    return finish(ctrl, dma, deadline);
}

int batch(volatile uint32_t *ctrl, volatile uint32_t *dma,
          uint32_t src, uint32_t dst, uint32_t tx, uint32_t rx,
          double timeout, uint32_t count) {
    if (!count || !tx || !rx || count > 2097152u/tx || count > 2097152u/rx) return 5;
    for (uint32_t i=0;i<count;++i) {
        int err=transfer(ctrl,dma,src+i*tx,dst+i*rx,tx,rx,timeout);
        if (err) return err;
    }
    return 0;
}

#include <string.h>
#ifdef __ARM_NEON
#include <arm_neon.h>
#endif
// Rearrange bytes only. Each group has four consecutive CHW planes.
void unweave(const uint8_t *restrict src, uint8_t *restrict dst,
             unsigned groups, unsigned pixels, unsigned pitch) {
    for(unsigned g=0;g<groups;g++) {
        unsigned i=0;
#ifdef __ARM_NEON
        for(;i+16<=pixels;i+=16) {
            uint8x16x4_t x=vld4q_u8(src+4*i);
            vst1q_u8(dst+i,x.val[0]);
            vst1q_u8(dst+pitch+i,x.val[1]);
            vst1q_u8(dst+2*pitch+i,x.val[2]);
            vst1q_u8(dst+3*pitch+i,x.val[3]);
        }
#endif
        for(;i<pixels;i++)for(unsigned j=0;j<4;j++)dst[j*pitch+i]=src[4*i+j];
        src+=4*pixels;
        if(g+1<groups)dst+=4*pitch;
    }
}
// Pad the borders and interleave directly into the DMA payload.
void weave(const uint8_t *restrict src, uint8_t *restrict dst,
           unsigned groups,unsigned h,unsigned w,unsigned ih,unsigned iw,
           unsigned top,unsigned left,unsigned packet_bytes) {
    const unsigned plane=h*w;
    for(unsigned g=0;g<groups;g++){
        for(unsigned y=0;y<ih;y++) {
            uint8_t *row=dst+4*y*iw;
            if(y<top||y-top>=h){memset(row,0,4*iw);continue;}
            memset(row,0,4*left);
            const unsigned n=(iw-left<w)?iw-left:w;
            const uint8_t *a=src+(y-top)*w;
            unsigned x=0;
#ifdef __ARM_NEON
            for(;x+16<=n;x+=16) {
                uint8x16x4_t v;
                v.val[0]=vld1q_u8(a+x);
                v.val[1]=vld1q_u8(a+plane+x);
                v.val[2]=vld1q_u8(a+2*plane+x);
                v.val[3]=vld1q_u8(a+3*plane+x);
                vst4q_u8(row+4*(left+x),v);
            }
#endif
            for(;x<n;x++)for(unsigned j=0;j<4;j++)row[4*(left+x)+j]=a[plane*j+x];
            memset(row+4*(left+n),0,4*(iw-left-n));
        }
        if(g+1<groups){src+=4*plane;dst+=packet_bytes;}
    }
}

// One descriptor per packet. Physical offsets are words in the two driver-owned BOs.
struct tile_desc {
    uint32_t tx,rx,n,m,g,offset,pixels,pitch;
};
void unweave(const uint8_t*,uint8_t*,unsigned,unsigned,unsigned);
int layer(volatile uint32_t *ctrl,volatile uint32_t *dma,uint32_t src,uint32_t dst,
          const struct tile_desc *d,unsigned count,double timeout) {
    if(!count || count>4096) return 6;
    for(unsigned i=0;i<count;i++) {
        if(!d[i].n || !d[i].m || d[i].n>65536 || d[i].m>32768 ||
           d[i].tx>2359296-d[i].n || d[i].rx>524288-d[i].m)return 7;
        int rc = transfer(ctrl,dma,src+4*d[i].tx,dst+4*d[i].rx,4*d[i].n,4*d[i].m,timeout);
        if(rc)return rc;
    }
    return 0;
}
void restore_planes(const struct tile_desc *d,unsigned count,const uint8_t *src,uint8_t *dst){
    for(unsigned i=0;i<count;i++)
        unweave(src+4*d[i].rx,dst+d[i].offset,d[i].g,d[i].pixels,d[i].pitch);
}

void apply_lut(const uint8_t *src,const int8_t *lut,int8_t *dst){
 for(unsigned i=0;i<65536;i++) {
  unsigned x=src[i];
  dst[i]=lut[x];dst[i+65536]=lut[x+256];dst[i+131072]=lut[x+512];
 }
}
