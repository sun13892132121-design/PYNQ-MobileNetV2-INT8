// PC 几何回归。所有尺寸与条带数量只检查一维滤波窗口、压缩系数和行缓存，
// 不把组合测试误写成原始图片数或硬件吞吐。使用实际 parts.c 内的坐标函数。
#define S5_HOST_ONLY
#include "parts.c"
#include <stdio.h>
#include <stdlib.h>
#include <inttypes.h>

static uint64_t spans_checked, horizontal_outputs, ownership_checks, rows_rendered, crc_rows;
static uint64_t peak_sum;
static void ensure(int pass,const char* stage,unsigned dim,unsigned index){
    if(!pass){
        fprintf(stderr,"%s failure at n=%u index=%u\n",stage,dim,index);
        exit(EXIT_FAILURE);
    }
}
static void validate_x(unsigned w,const struct span table[SIDE]){
    if(w<=384)return;
    uint8_t src[MAX_SIDE],out[SIDE],expected[SIDE];
    const unsigned blocks=(w+511u)/512u,len=4*blocks;
    struct packed_plan p;
    ensure(pack_plan(&p,w,blocks),"packed plan",w,0);
    for(unsigned i=0;i<SIDE;i++){
        const struct span *s=table+i;
        const unsigned lo=p.origin[i];
        ensure(lo<=s->first&&s->first+s->count<=lo+len&&lo+len<=w,"bounds",w,i);
        for(unsigned j=0;j<len;j++){
            const unsigned x=lo+j;
            const unsigned k=x>=s->first&&x<s->first+s->count?s->k[x-s->first]:0;
            ensure(p.coeff[i*len+j]==k,"coefficient",w,i);
        }
    }
    for(unsigned trial=0;trial<4;trial++){
        uint32_t z=w*UINT32_C(2654435761);
        for(unsigned x=0;x<w;x++){
            z=z*UINT32_C(1664525)+UINT32_C(1013904223);
            src[x]=trial==0?0:trial==1?255:trial==2?(uint8_t)((x&1)*255):(uint8_t)(z>>24);
        }
        packed_row(&p,src,out,blocks);
        for(unsigned i=0;i<SIDE;i++){
            const struct span *s=table+i;
            uint64_t acc=HALF;
            for(unsigned j=0;j<s->count;j++)acc+=(uint64_t)src[s->first+j]*s->k[j];
            expected[i]=(uint8_t)(acc>>Q);
            ensure(out[i]==expected[i],"filtered byte",w,i);
            ++horizontal_outputs;
        }
    }
}

static void validate_y(unsigned h,const struct span table[SIDE],unsigned direction,unsigned count){
    unsigned cursor=0;
    for(unsigned stripe=0;stripe<count;stripe++){
        const unsigned part=direction?stripe:count-1-stripe;
        const unsigned first=(part*SIDE)/count,end=((part+1u)*SIDE)/count;
        const unsigned r0=direction?h*first/SIDE:h-h*end/SIDE;
        const unsigned r1=direction?h*end/SIDE:h-h*first/SIDE;
        ensure(cursor==r0&&r1>=r0&&r1<=h,"source row ownership",h,part);
        ++ownership_checks;
        unsigned next=0;
        unsigned slot[TAPS];
        for(unsigned z=0;z<TAPS;z++)slot[z]=UINT32_MAX;
        for(unsigned step=0;step<end-first;step++){
            const unsigned y=direction?first+step:end-1-step;
            const struct span *s=table+y;
            for(unsigned it=0;it<s->count;it++){
                const unsigned j=s->first+(direction?it:s->count-1-it);
                const unsigned row=direction?j:h-1-j;
                if(row>=next){
                    if(row>=r0&&row<r1){
                        ensure(row==cursor,"checksum order",h,part);
                        ++cursor;++crc_rows;
                    }
                    slot[row%TAPS]=row;
                    next=row+1;
                }
            }
            for(unsigned t=0;t<s->count;t++){
                const unsigned logical=s->first+t;
                const unsigned row=direction?logical:h-1-logical;
                ensure(slot[row%TAPS]==row,"evicted row",h,y);
            }
            ++rows_rendered;
        }
        ensure(cursor==r1,"all rows accounted",h,part);
    }
    ensure(cursor==h,"vertical coverage",h,count);
}

int main(void){
    struct span table[SIDE];
    for(unsigned n=1;n<=MAX_SIDE;n++){
        for(unsigned i=0;i<SIDE;i++){
            struct span* s=table+i;
            ensure(tent(n,i,s)&&s->count>0&&s->count<=TAPS&&s->first+s->count<=n,"valid span",n,i);
            uint64_t acc=HALF;
            for(unsigned j=0;j<s->count;j++)acc+=UINT64_C(255)*s->k[j];
            if(acc>peak_sum)peak_sum=acc;
            ensure(acc<=UINT32_MAX && (acc>>Q)==255,"bounded sum",n,i);
            ++spans_checked;
        }
        validate_x(n,table);
        for(unsigned count=2;count<=8;count++){
            validate_y(n,table,0,count);
            validate_y(n,table,1,count);
        }
    }
    printf("S5_PC_GEOMETRY_OK lengths=1..4096 stripes=2..8 directions=2 spans=%" PRIu64
           " maximum_acc=%" PRIu64 " horizontal_bytes=%" PRIu64 " partitions=%" PRIu64
           " output_rows=%" PRIu64 " owned_crc_rows=%" PRIu64 "\n",
           spans_checked,peak_sum,horizontal_outputs,ownership_checks,rows_rendered,crc_rows);
    return 0;
}
