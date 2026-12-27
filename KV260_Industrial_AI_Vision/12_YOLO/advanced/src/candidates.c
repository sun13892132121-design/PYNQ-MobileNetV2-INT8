/* 单张 320×320 的公开 YOLO 检测头。只做 CPU 候选筛选和几何解码。
 * 输入的 int8_t 取值范围为 [-128,127]，按补码字节查 256 项 float 表。
 * 不接收物理地址。所有缓冲由 Python 所有者保活，VART 已完成 wait。
 * 必须以 -fno-fast-math -ffp-contract=off 编译以保留 float32 运算边界。 */
#include <stdint.h>
#include <float.h>

#if defined(_WIN32)
#  define API __declspec(dllexport)
#else
#  define API __attribute__((visibility("default")))
#endif

_Static_assert(sizeof(float)==4 && FLT_MANT_DIG==24, "IEEE single precision required");

static float prob(const int8_t code, const float *table)
{
    return table[(uint8_t)code];
}

/* 同一输出张量的 80 个通道共享定点位置。先求有符号最大值。
 * 两个不同定点值可能在 sigmoid 或乘以目标分数后得到相同浮点值。
 * 对保留点按原类别顺序查找最大浮点值第一次出现的位置，保持并列规则。 */
static int pick(const int8_t *logits, const float *lut, float object,
                float threshold, float *out)
{
    int8_t best=logits[0];
    for (int k=1;k<80;k++) {
        if (logits[k]>best) best=logits[k];
    }
    const float conf=object*prob(best,lut);
    if (conf<threshold) return 0;
    for (int k=0;k<80;k++) {
        if (object*prob(logits[k],lut)==conf) {
            out[4]=conf;
            out[5]=(float)k;
            return 1;
        }
    }
    return -1;
}

/* 16 项 float32 求和。保持与本项目 NumPy 基准实测相同的成对累加顺序。
 * 编译器不可将乘法和加法熔成 FMA。不同 NumPy 构建仍需重新逐值核验。 */
static float sum16(const float *x)
{
    const float a=(x[0]+x[8])+(x[1]+x[9]);
    const float b=(x[2]+x[10])+(x[3]+x[11]);
    const float c=(x[4]+x[12])+(x[5]+x[13]);
    const float d=(x[6]+x[14])+(x[7]+x[15]);
    return (a+b)+(c+d);
}

static float expectation(const int8_t *raw, const float *exps)
{
    int8_t peak=raw[0];
    for (int k=1;k<16;k++) if (raw[k]>peak) peak=raw[k];
    float weights[16], weighted[16];
    for (int k=0;k<16;k++) {
        /* 提升成 int 再相减，避免两个 signed byte 相减溢出。最大差是 255。
         * exps[d] 在 Python 中按 exp(-d × 2^(-fix)) 预先求好。 */
        unsigned delta=(unsigned)((int)peak-(int)raw[k]);
        float w=exps[delta];
        weights[k]=w;
        weighted[k]=w*(float)k;
    }
    /* 至少一个 delta 为 0，所以分母不小于 exp(0)=1。 */
    return sum16(weighted)/sum16(weights);
}

/* v5 每处三组 85 通道，v8 每处两张独立的 80 与 64 通道张量。
 * 返回更新后的总框数。负数表示配置有误，调用方必须丢弃整个结果。 */
API int32_t kvi_proposals(int32_t family, int32_t n, const int8_t *cls,
                          const int8_t *reg, const float *lut, const float *geom,
                          float threshold, float *dst, int32_t offset, int32_t capacity)
{
    if (!cls || !lut || !geom || !dst || !(threshold>0.0f && threshold<=1.0f)) return -1;
    if ((n!=10 && n!=20 && n!=40) || (family!=5 && family!=8) || (family==8 && !reg)) return -2;
    const int anchors=family==5 ? 3 : 1;
    if (offset<0 || capacity<0 || capacity>6300 || offset>capacity-anchors*n*n) return -3;
    const float stride=(float)(320/n);
    int used=offset;
    for (int a=0;a<anchors;a++) {
        for (int y=0;y<n;y++) {
            for (int x=0;x<n;x++) {
                int index=y*n+x;
                float *p=dst+6*used;
                if (family==5) {
                    const int8_t *q=cls+index*255+a*85;
                    float object=prob(q[4],lut);
                    if (object<threshold) continue;
                    int keep=pick(q+5,lut,object,threshold,p);
                    if (!keep) continue;
                    if (keep<0) return -4;
                    float cx=(prob(q[0],lut)*2.0f-0.5f+(float)x)*stride;
                    float cy=(prob(q[1],lut)*2.0f-0.5f+(float)y)*stride;
                    float rw=prob(q[2],lut)*2.0f, rh=prob(q[3],lut)*2.0f;
                    float hw=(rw*rw)*geom[2*a]*0.5f;
                    float hh=(rh*rh)*geom[2*a+1]*0.5f;
                    p[0]=cx-hw;
                    p[1]=cy-hh;
                    p[2]=cx+hw;
                    p[3]=cy+hh;
                } else {
                    int keep=pick(cls+index*80,lut,1.0f,threshold,p);
                    if (!keep) continue;
                    if (keep<0) return -5;
                    const int8_t *d=reg+index*64;
                    float cx=(float)x+0.5f, cy=(float)y+0.5f;
                    p[0]=(cx-expectation(d,geom))*stride;
                    p[1]=(cy-expectation(d+16,geom))*stride;
                    p[2]=(cx+expectation(d+32,geom))*stride;
                    p[3]=(cy+expectation(d+48,geom))*stride;
                }
                used++;
            }
        }
    }
    return used;
}
