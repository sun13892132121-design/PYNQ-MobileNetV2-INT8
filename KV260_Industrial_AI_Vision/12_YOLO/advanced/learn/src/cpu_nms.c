/* Exact class-aware greedy NMS for sorted, finite float32 proposals.
 * Local KV260 research code, no image access, no allocations, no system calls. */
#include <math.h>
#include <stdint.h>

#ifdef _WIN32
#define PUBLIC __declspec(dllexport)
#else
#define PUBLIC __attribute__((visibility("default")))
#endif

// 〔原第 12 行〕只处理分数已降序的候选。最多读 30,000 行，最多输出 300 行，和 Python
// 包装函数的界限相同。
enum { NMS_CAPACITY = 300, NMS_MAX_BOXES = 30000 };

static inline float minimum(float a, float b) { return a < b ? a : b; }
static inline float maximum(float a, float b) { return a > b ? a : b; }
// 〔原第 16 行〕坐标采用连续几何边界。非正宽高面积记 0。float 对齐 NumPy float32，
// 避免双精度或不同舍入方式改变阈值附近决策。
static inline float rect_area(const float *r) {
    return maximum(0.0f, r[2]-r[0]) * maximum(0.0f, r[3]-r[1]);
}

// 〔原第 20 行〕每个候选占 6 个连续 float，依次为 x1、y1、x2、y2、score、class。indices
// 是调用方分配的 int32 输出。两个指针都在 ARM 用户态，此函数没有 DMA 或硬件寄存器操作。
PUBLIC int32_t kvi_nms_f32(const float *rects, int32_t n, float iou, int32_t cap, int32_t *indices) {
    // 〔原第 21 行〕核验指针、长度、返回容量和 IoU 取值。返回负数表示输入非法，
    // 调用方禁止继续作为索引使用。
    if (rects == 0 || indices == 0 || n < 0 || n > NMS_MAX_BOXES ||
        cap < 1 || cap > NMS_CAPACITY || !(iou > 0.0f && iou < 1.0f)) return -1;
    // 〔原第 23 行〕只缓存已经保留的矩形面积。300 个 float 约 1,200 字节，省去反复分配与 N×N
    // 的两两重叠矩阵。
    int32_t count = 0;
    float selected_area[NMS_CAPACITY];
    float previous = 1.0f;
    // 〔原第 26 行〕依次处理稳定排序后的候选。分数相等时原始顺序不变。每行跨 6 个元素，指针运算按
    // float 大小自动缩放。
    for (int32_t i=0; i<n; i++) {
        const float *a = rects + 6*i;
        // 〔原第 28 行〕非有限数和违反分数降序约束立即报错。类别索引由上游 argmax 产生，允许范围 0 至
        // 79。
        for (int k=0; k<6; k++) if (!isfinite(a[k])) return -2;
        if (a[4] < 0.0f || a[4] > previous || a[5] < 0.0f || a[5] >= 80.0f) return -3;
        previous = a[4];
        int reject = 0;
        const float area_a = rect_area(a);
        // 〔原第 33 行〕和已保留框逐个比较。只有同类别才会抑制，保留集合大小有上界，
        // 最坏比较次数受候选数 × 300 限制。
        for (int32_t j=0; j<count; j++) {
            const float *b = rects + 6*indices[j];
            if (a[5] != b[5]) continue;
            // 〔原第 36 行〕宽高任意一个不正就没有面积交集，可以提前继续。交集、并集与 NumPy
            // 使用相同运算次序。
            const float w = minimum(a[2], b[2]) - maximum(a[0], b[0]);
            if (w <= 0.0f) continue;
            const float h = minimum(a[3], b[3]) - maximum(a[1], b[1]);
            if (h <= 0.0f) continue;
            const float inter = w*h;
            // 〔原第 41 行〕并集面积下界取 1e−9，抑制条件是严格大于阈值。使用除法直接比对，
            // 避免改写乘法后舍入边界变化。
            const float area_u = maximum(1.0e-9f, selected_area[j]+area_a-inter);
            if (inter / area_u > iou) {
                reject = 1;
                break;
            }
        }
        // 〔原第 47 行〕未被任一已保留框抑制时才写索引，达到容量马上退出。函数返回实际保留数量，
        // 不返回申请的数组长度。
        if (!reject) {
            indices[count] = i;
            selected_area[count] = area_a;
            if (++count == cap) break;
        }
    }
    return count;
}
