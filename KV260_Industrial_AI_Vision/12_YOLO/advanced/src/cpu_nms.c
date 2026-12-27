/* Exact class-aware greedy NMS for sorted, finite float32 proposals.
 * Local KV260 research code, no image access, no allocations, no system calls. */
#include <math.h>
#include <stdint.h>

#ifdef _WIN32
#define PUBLIC __declspec(dllexport)
#else
#define PUBLIC __attribute__((visibility("default")))
#endif

enum { NMS_CAPACITY = 300, NMS_MAX_BOXES = 30000 };

static inline float minimum(float a, float b) { return a < b ? a : b; }
static inline float maximum(float a, float b) { return a > b ? a : b; }
static inline float rect_area(const float *r) {
    return maximum(0.0f, r[2]-r[0]) * maximum(0.0f, r[3]-r[1]);
}

PUBLIC int32_t kvi_nms_f32(const float *rects, int32_t n, float iou, int32_t cap, int32_t *indices) {
    if (rects == 0 || indices == 0 || n < 0 || n > NMS_MAX_BOXES ||
        cap < 1 || cap > NMS_CAPACITY || !(iou > 0.0f && iou < 1.0f)) return -1;
    int32_t count = 0;
    float selected_area[NMS_CAPACITY];
    float previous = 1.0f;
    for (int32_t i=0; i<n; i++) {
        const float *a = rects + 6*i;
        for (int k=0; k<6; k++) if (!isfinite(a[k])) return -2;
        if (a[4] < 0.0f || a[4] > previous || a[5] < 0.0f || a[5] >= 80.0f) return -3;
        previous = a[4];
        int reject = 0;
        const float area_a = rect_area(a);
        for (int32_t j=0; j<count; j++) {
            const float *b = rects + 6*indices[j];
            if (a[5] != b[5]) continue;
            const float w = minimum(a[2], b[2]) - maximum(a[0], b[0]);
            if (w <= 0.0f) continue;
            const float h = minimum(a[3], b[3]) - maximum(a[1], b[1]);
            if (h <= 0.0f) continue;
            const float inter = w*h;
            const float area_u = maximum(1.0e-9f, selected_area[j]+area_a-inter);
            if (inter / area_u > iou) {
                reject = 1;
                break;
            }
        }
        if (!reject) {
            indices[count] = i;
            selected_area[count] = area_a;
            if (++count == cap) break;
        }
    }
    return count;
}
