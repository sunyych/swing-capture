#include <algorithm>
#include <chrono>
#include <cmath>
#include <cstdint>
#include <cstdio>
#include <fstream>
#include <numeric>
#include <vector>

constexpr int SW = 1280, SH = 720, W = 96, H = 96, T = 12, NF = 17664;
using Clock = std::chrono::steady_clock;
static uint8_t clamp8(float x) {
  return static_cast<uint8_t>(std::max(0.f, std::min(255.f, x)) + 0.5f);
}

static void resize_convert(const std::vector<uint8_t> &src,
                           std::vector<uint8_t> &dst) {
  const int ys = SW * SH, uo = ys, vo = ys + ys / 4;
  std::fill(dst.begin(), dst.end(), 0);
  const float scale = std::min(float(W) / SW, float(H) / SH), ow = SW * scale,
              oh = SH * scale;
  const float ox = (W - ow) * .5f, oy = (H - oh) * .5f;
  for (int y = 0; y < H; y++) {
    float sy = (y + .5f - oy) / scale - .5f;
    if (sy < 0 || sy > SH - 1)
      continue;
    int y0 = int(sy), y1 = std::min(y0 + 1, SH - 1);
    float fy = sy - y0;
    for (int x = 0; x < W; x++) {
      float sx = (x + .5f - ox) / scale - .5f;
      if (sx < 0 || sx > SW - 1)
        continue;
      int x0 = int(sx), x1 = std::min(x0 + 1, SW - 1);
      float fx = sx - x0;
      float a = (1 - fx) * (1 - fy), b = fx * (1 - fy), c = (1 - fx) * fy,
            d = fx * fy;
      float yy = a * src[y0 * SW + x0] + b * src[y0 * SW + x1] +
                 c * src[y1 * SW + x0] + d * src[y1 * SW + x1];
      int cx = std::min(int(sx) / 2, SW / 2 - 1),
          cy = std::min(int(sy) / 2, SH / 2 - 1);
      float u = src[uo + cy * (SW / 2) + cx] - 128.f,
            v = src[vo + cy * (SW / 2) + cx] - 128.f;
      float l = std::max(0.f, yy - 16.f) * 1.164383f;
      int p = (y * W + x) * 3;
      dst[p] = clamp8(l + 1.596027f * v);
      dst[p + 1] = clamp8(l - .391762f * u - .812968f * v);
      dst[p + 2] = clamp8(l + 2.017232f * u);
    }
  }
}

int main(int argc, char **argv) {
  if (argc != 2) {
    std::fprintf(stderr, "usage: bench_swing_rolling bench-input.bin\n");
    return 2;
  }
  std::ifstream f(argv[1], std::ios::binary);
  std::vector<float> weights(NF + 1);
  std::vector<uint8_t> reference(T * W * H * 3);
  f.read(reinterpret_cast<char *>(weights.data()),
         weights.size() * sizeof(float));
  f.read(reinterpret_cast<char *>(reference.data()), reference.size());
  if (!f) {
    std::fprintf(
        stderr,
        "invalid bench input (expected weights+bias and 12 RGB frames)\n");
    return 2;
  }
  std::vector<uint8_t> yuv(SW * SH * 3 / 2), rgb(W * H * 3);
  std::vector<float> ring(T * 16 * 16 * 3);
  std::vector<double> prep, classify, total;
  prep.reserve(500);
  classify.reserve(500);
  total.reserve(500);
  double max_error = 0;
  float last = 0;
  uint64_t checksum = 0;
  for (int rep = 0; rep < 512; rep++) {
    for (size_t i = 0; i < yuv.size(); i++)
      yuv[i] = uint8_t((i * 37u + i / 97u + rep * 11u) & 255u);
    auto all0 = Clock::now();
    auto p0 = Clock::now();
    resize_convert(yuv, rgb);
    int slot = rep % T;
    for (int gy = 0; gy < 16; gy++)
      for (int gx = 0; gx < 16; gx++)
        for (int ch = 0; ch < 3; ch++) {
          double s = 0;
          for (int yy = 0; yy < 6; yy++)
            for (int xx = 0; xx < 6; xx++)
              s += rgb[((gy * 6 + yy) * W + gx * 6 + xx) * 3 + ch];
          ring[(slot * 16 * 16 + gy * 16 + gx) * 3 + ch] =
              float(s / (36. * 255.));
        }
    auto p1 = Clock::now();
    double logit = weights[NF];
    // Chronological window starts at the oldest ring slot once full.
    for (int t = 0; t < T; t++) {
      int s = (rep < T ? t : (slot + 1 + t) % T);
      int base = s * 16 * 16 * 3;
      for (int k = 0; k < 16 * 16 * 3; k++)
        logit += double(ring[base + k]) * weights[t * 16 * 16 * 3 + k];
    }
    for (int t = 0; t < T - 1; t++) {
      int a = (rep < T ? t : (slot + 1 + t) % T),
          b = (rep < T ? t + 1 : (slot + 2 + t) % T);
      for (int k = 0; k < 16 * 16 * 3; k++)
        logit += double(std::abs(ring[a * 16 * 16 * 3 + k] -
                                 ring[b * 16 * 16 * 3 + k])) *
                 weights[16 * 16 * 3 * T + t * 16 * 16 * 3 + k];
    }
    auto p2 = Clock::now();
    if (rep >= 12) {
      prep.push_back(
          std::chrono::duration<double, std::milli>(p1 - p0).count());
      classify.push_back(
          std::chrono::duration<double, std::milli>(p2 - p1).count());
      total.push_back(
          std::chrono::duration<double, std::milli>(p2 - all0).count());
    }
    checksum += static_cast<uint64_t>(std::abs(logit) * 1000.0);
    last = float(logit);
  }
  // Compare the rolling implementation with a direct full-feature computation
  // over the same ring window.
  std::vector<float> features(NF);
  for (int t = 0; t < T; t++) {
    int s = (511 % T + 1 + t) % T;
    std::copy_n(ring.begin() + s * 16 * 16 * 3, 16 * 16 * 3,
                features.begin() + t * 16 * 16 * 3);
  }
  size_t diffbase = T * 16 * 16 * 3;
  for (int t = 0; t < T - 1; t++)
    for (int k = 0; k < 16 * 16 * 3; k++)
      features[diffbase + t * 16 * 16 * 3 + k] = std::abs(
          features[t * 16 * 16 * 3 + k] - features[(t + 1) * 16 * 16 * 3 + k]);
  double ref = weights[NF];
  for (int i = 0; i < NF; i++)
    ref += double(features[i]) * weights[i];
  max_error = std::abs(ref - last);
  auto report = [](const char *n, std::vector<double> &v) {
    std::sort(v.begin(), v.end());
    std::printf("%s_p50_ms=%.4f\n%s_p95_ms=%.4f\n", n, (v[249] + v[250]) * .5,
                n, v[474]);
  };
  report("resize_pool", prep);
  report("classify", classify);
  report("total", total);
  std::printf("reference_logit=%.7f rolling_logit=%.7f max_abs_error=%.9f "
              "checksum=%llu\n",
              ref, last, max_error, (unsigned long long)checksum);
  return max_error < 1e-4 ? 0 : 1;
}
