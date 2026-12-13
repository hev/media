#include <algorithm>
#include <cmath>

// Map portrait pixel centers to a stacked pair of MAX2 equiangular cube strips.
// The rear strip is rotated. Outer faces straddle a 32-pixel lens overlap.
extern "C" void build(float *out, const float *b, int w, int h, float focal, float scale) {
    for (int j = 0; j < h; ++j) {
        for (int i = 0; i < w; ++i) {
            float a = (i + .5f - w * .5f) / focal;
            float c = (j + .5f - h * .5f) / focal;
            float x = b[0] * a + b[1] * c + b[2];
            float y = b[3] * a + b[4] * c + b[5];
            float z = b[6] * a + b[7] * c + b[8];
            float m = std::max({fabsf(x), fabsf(y), fabsf(z)});
            bool center = m == fabsf(z);
            bool rear = center ? z < 0 : m == fabsf(y);
            float u = center ? (rear ? -y : x) : (rear ? (y > 0 ? -z : z) : (x > 0 ? -z : z));
            float v = rear ? -x : y;
            float X = atanf(u / m) * .63661977237f + .5f;
            float Y = atanf(v / m) * .63661977237f + .5f;
            X = center ? 1376 + 1344 * X
                       : ((rear ? y < 0 : x > 0) ? 2720 : 0) + 1344 * X + (X >= .5f ? 32 : 0);
            *out++ = std::clamp(X * scale - .5f, 0.f, 4096 * scale - 1);
            *out++ = std::clamp(Y * 1344 * scale - .5f, 0.f, 1344 * scale - 1)
                     + (rear ? 1344 * scale : 0);
        }
    }
}
