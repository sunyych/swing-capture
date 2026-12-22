#include <algorithm>
#include <chrono>
#include <cmath>
#include <cstdint>
#include <cstdio>
#include <numeric>
#include <vector>

// Synthetic 1280x720 planar YUV420 source -> centered 96x96 RGB letterbox.
constexpr int SW = 1280, SH = 720, DW = 96, DH = 96;

static inline uint8_t clamp8(float v) {
    return static_cast<uint8_t>(std::max(0.0f, std::min(255.0f, v)) + 0.5f);
}

static void resize_convert(const std::vector<uint8_t>& yuv, std::vector<uint8_t>& rgb) {
    const size_t y_size = SW * SH;
    const size_t uv_size = y_size / 4;
    const uint8_t* y_plane = yuv.data();
    const uint8_t* u_plane = yuv.data() + y_size;
    const uint8_t* v_plane = u_plane + uv_size;
    std::fill(rgb.begin(), rgb.end(), 0);

    const float scale = std::min(static_cast<float>(DW) / SW, static_cast<float>(DH) / SH);
    const float out_w = SW * scale, out_h = SH * scale;
    const float off_x = (DW - out_w) * 0.5f, off_y = (DH - out_h) * 0.5f;
    for (int dy = 0; dy < DH; ++dy) {
        const float sy = (dy + 0.5f - off_y) / scale - 0.5f;
        if (sy < 0 || sy > SH - 1) continue;
        const int y0 = static_cast<int>(sy), y1 = std::min(y0 + 1, SH - 1);
        const float fy = sy - y0;
        for (int dx = 0; dx < DW; ++dx) {
            const float sx = (dx + 0.5f - off_x) / scale - 0.5f;
            if (sx < 0 || sx > SW - 1) continue;
            const int x0 = static_cast<int>(sx), x1 = std::min(x0 + 1, SW - 1);
            const float fx = sx - x0;
            const float a = (1-fx) * (1-fy), b = fx * (1-fy), c = (1-fx) * fy, d = fx * fy;
            const float yy = a*y_plane[y0*SW+x0] + b*y_plane[y0*SW+x1] +
                             c*y_plane[y1*SW+x0] + d*y_plane[y1*SW+x1];
            const int cx = std::min(static_cast<int>(sx) / 2, SW/2 - 1);
            const int cy = std::min(static_cast<int>(sy) / 2, SH/2 - 1);
            const float u = u_plane[cy*(SW/2)+cx] - 128.0f;
            const float v = v_plane[cy*(SW/2)+cx] - 128.0f;
            const float luma = std::max(0.0f, yy - 16.0f) * 1.164383f;
            const size_t p = (dy*DW + dx)*3;
            rgb[p] = clamp8(luma + 1.596027f*v);
            rgb[p+1] = clamp8(luma - 0.391762f*u - 0.812968f*v);
            rgb[p+2] = clamp8(luma + 2.017232f*u);
        }
    }
}

int main() {
    std::vector<uint8_t> yuv(SW*SH*3/2), rgb(DW*DH*3);
    for (size_t i = 0; i < yuv.size(); ++i) yuv[i] = static_cast<uint8_t>((i*37u + i/97u) & 255u);
    std::vector<double> times;
    times.reserve(500);
    uint64_t checksum = 0;
    for (int i = 0; i < 500; ++i) {
        const auto start = std::chrono::steady_clock::now();
        resize_convert(yuv, rgb);
        const auto end = std::chrono::steady_clock::now();
        times.push_back(std::chrono::duration<double, std::milli>(end-start).count());
        checksum += rgb[(i * 97) % rgb.size()];
    }
    std::sort(times.begin(), times.end());
    const double median = (times[249] + times[250]) * 0.5;
    const double p95 = times[static_cast<size_t>(std::ceil(0.95 * times.size())) - 1];
    std::printf("input=1280x720 YUV420P output=96x96 RGB reps=500\nmedian_ms=%.4f\np95_ms=%.4f\nchecksum=%llu\n",
                median, p95, static_cast<unsigned long long>(checksum));
    return 0;
}
