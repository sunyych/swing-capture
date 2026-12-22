#include <EGL/egl.h>
#include <GLES3/gl31.h>
#include <algorithm>
#include <chrono>
#include <cmath>
#include <cstdint>
#include <fstream>
#include <iomanip>
#include <iostream>
#include <limits>
#include <vector>
constexpr int SW = 1280, SH = 720, DW = 96, DH = 96, T = 12,
              RGBN = T * DW * DH * 3, RGBPIX = T * DW * DH, NF = 17664,
              YBYTES = SW * SH * 3 / 2;
const char *shader = R"GLSL(#version 310 es
layout(local_size_x=64) in;
layout(std430,binding=0) readonly buffer Y { uint yuv[]; };
layout(std430,binding=1) buffer R { uint rgb[]; };
layout(std430,binding=2) buffer F { float feat[]; };
layout(std430,binding=3) readonly buffer W { float wt[]; };
layout(std430,binding=4) buffer O { float outv[]; };
uniform int mode;
shared float sums[64];
uint b(uint p) { return (yuv[p >> 2u] >> (8u * (p & 3u))) & 255u; }
uint rb(uint p) { return (rgb[p / 3u] >> (8u * (p % 3u))) & 255u; }
uint clampByte(float x) { return uint(clamp(floor(x + 0.5), 0.0, 255.0)); }
void main() {
  uint i = gl_GlobalInvocationID.x;
  if (mode == 0) {
    if (i >= 12u * 96u * 96u) return;
    uint t = i / 9216u, dy = (i / 96u) % 96u, dx = i % 96u;
    float scale = 96.0 / 1280.0, offx = (96.0 - 1280.0 * scale) * 0.5;
    float offy = (96.0 - 720.0 * scale) * 0.5;
    float sx = (float(dx) + 0.5 - offx) / scale - 0.5;
    float sy = (float(dy) + 0.5 - offy) / scale - 0.5;
    uint r = 0u, g = 0u, bl = 0u;
    if (sx >= 0.0 && sx <= 1279.0 && sy >= 0.0 && sy <= 719.0) {
      int x0 = int(sx), y0 = int(sy), x1 = min(x0 + 1, 1279), y1 = min(y0 + 1, 719);
      float fx = sx - float(x0), fy = sy - float(y0);
      uint base = t * 1382400u;
      float yy = (1.0-fx)*(1.0-fy)*float(b(base+uint(y0*1280+x0))) + fx*(1.0-fy)*float(b(base+uint(y0*1280+x1))) + (1.0-fx)*fy*float(b(base+uint(y1*1280+x0))) + fx*fy*float(b(base+uint(y1*1280+x1)));
      uint cx = uint(max(0,min(int(sx)/2,639))), cy = uint(max(0,min(int(sy)/2,359)));
      float u = float(b(base+921600u+cy*640u+cx))-128.0, v = float(b(base+1152000u+cy*640u+cx))-128.0;
      float l = max(0.0, yy-16.0)*1.164383;
      r = clampByte(l+1.596027*v); g = clampByte(l-0.391762*u-0.812968*v); bl = clampByte(l+2.017232*u);
    }
    rgb[i] = r | (g << 8u) | (bl << 16u);
  }
else if(mode==1){if(i>=17664u)return;uint ch,cell,t,gx,gy;float s=0.;if(i<9216u){ch=i%3u;cell=i/3u;gx=cell%16u;gy=(cell/16u)%16u;t=cell/256u;for(uint yy=0u;yy<6u;yy++)for(uint xx=0u;xx<6u;xx++)s+=float(rb((t*96u*96u+gy*6u*96u+yy*96u+gx*6u+xx)*3u+ch));feat[i]=s/(36.*255.);}else{uint q=i-9216u;ch=q%3u;cell=q/3u;gx=cell%16u;gy=(cell/16u)%16u;t=cell/256u;for(uint yy=0u;yy<6u;yy++)for(uint xx=0u;xx<6u;xx++){uint p=((t*96u*96u+gy*6u*96u+yy*96u+gx*6u+xx)*3u+ch);s+=float(rb(p+96u*96u*3u))-float(rb(p));}feat[i]=abs(s)/(36.*255.);}}
else{float v=0.;for(uint j=i;j<17664u;j+=64u)v+=feat[j]*wt[j];sums[gl_LocalInvocationID.x]=v;barrier();if(gl_LocalInvocationID.x==0u){float z=wt[17664];for(int k=0;k<64;k++)z+=sums[k];outv[0]=z;}}})GLSL";
static void resizeCpu(const std::vector<uint8_t> &src,
                      std::vector<uint8_t> &dst, int t) {
  float sc = std::min(96.f / 1280, 96.f / 720), ow = 1280 * sc, oh = 720 * sc,
        ox = (96 - ow) * .5f, oy = (96 - oh) * .5f;
  auto Y = src.data() + t * YBYTES;
  auto U = Y + SW * SH;
  auto V = U + SW * SH / 4;
  std::fill(dst.begin() + t * 96 * 96 * 3, dst.begin() + (t + 1) * 96 * 96 * 3,
            0);
  for (int dy = 0; dy < 96; dy++) {
    float sy = (dy + .5f - oy) / sc - .5f;
    if (sy < 0 || sy > 719)
      continue;
    int y0 = int(sy), y1 = std::min(y0 + 1, 719);
    float fy = sy - y0;
    for (int dx = 0; dx < 96; dx++) {
      float sx = (dx + .5f - ox) / sc - .5f;
      if (sx < 0 || sx > 1279)
        continue;
      int x0 = int(sx), x1 = std::min(x0 + 1, 1279);
      float fx = sx - x0;
      float yy = (1 - fx) * (1 - fy) * Y[y0 * 1280 + x0] +
                 fx * (1 - fy) * Y[y0 * 1280 + x1] +
                 (1 - fx) * fy * Y[y1 * 1280 + x0] +
                 fx * fy * Y[y1 * 1280 + x1];
      int cx = std::min(int(sx) / 2, 639), cy = std::min(int(sy) / 2, 359);
      float u = U[cy * 640 + cx] - 128.f, v = V[cy * 640 + cx] - 128.f,
            l = std::max(0.f, yy - 16.f) * 1.164383f;
      int p = (t * 96 * 96 + dy * 96 + dx) * 3;
      dst[p] = uint8_t(std::max(0.f, std::min(255.f, l + 1.596027f * v)) + .5f);
      dst[p + 1] = uint8_t(
          std::max(0.f, std::min(255.f, l - .391762f * u - .812968f * v)) +
          .5f);
      dst[p + 2] =
          uint8_t(std::max(0.f, std::min(255.f, l + 2.017232f * u)) + .5f);
    }
  }
}
int main(int argc, char **argv) {
  if (argc != 2) {
    std::cerr << "usage: bench_swing_pipeline <bench-input.bin>\n";
    return 2;
  }
  std::ifstream f(argv[1], std::ios::binary);
  std::vector<float> w(17665);
  f.read((char *)w.data(), w.size() * 4);
  if (!f) {
    std::cerr << "bad weights file\n";
    return 2;
  }
  std::vector<uint8_t> y(YBYTES * T), rgb(RGBN);
  for (size_t i = 0; i < y.size(); i++)
    y[i] = uint8_t((i * 37u + i / 97u + (i / (SW * SH)) * 19u) & 255u);
  std::vector<float> feat(NF);
  double cpuResizeMs = 0.0;
  auto cpu = [&]() {
    auto resizeStart = std::chrono::steady_clock::now();
    for (int t = 0; t < T; t++)
      resizeCpu(y, rgb, t);
    auto resizeEnd = std::chrono::steady_clock::now();
    cpuResizeMs =
        std::chrono::duration<double, std::milli>(resizeEnd - resizeStart)
            .count();
    for (int t = 0; t < T; t++)
      for (int gy = 0; gy < 16; gy++)
        for (int gx = 0; gx < 16; gx++)
          for (int c = 0; c < 3; c++) {
            double s = 0;
            for (int yy = 0; yy < 6; yy++)
              for (int xx = 0; xx < 6; xx++)
                s += rgb[((t * 96 + gy * 6 + yy) * 96 + gx * 6 + xx) * 3 + c];
            feat[((t * 16 + gy) * 16 + gx) * 3 + c] = float(s / (36 * 255.));
          }
    for (int t = 0; t < 11; t++)
      for (int gy = 0; gy < 16; gy++)
        for (int gx = 0; gx < 16; gx++)
          for (int c = 0; c < 3; c++) {
            int s = 0;
            for (int yy = 0; yy < 6; yy++)
              for (int xx = 0; xx < 6; xx++) {
                int p = ((t * 96 + gy * 6 + yy) * 96 + gx * 6 + xx) * 3 + c;
                s += int(rgb[p + 96 * 96 * 3]) - int(rgb[p]);
              }
            feat[9216 + (((t * 16 + gy) * 16 + gx) * 3 + c)] =
                float(std::abs(s) / (36. * 255.));
          }
    double z = w[17664];
    for (int i = 0; i < NF; i++)
      z += double(feat[i]) * w[i];
    return z;
  };
  std::vector<double> ct;
  std::vector<double> resizeTimes;
  double cl = 0;
  for (int r = 0; r < 110; r++) {
    auto a = std::chrono::steady_clock::now();
    cl = cpu();
    auto b = std::chrono::steady_clock::now();
    if (r >= 10)
      ct.push_back(std::chrono::duration<double, std::milli>(b - a).count());
    if (r >= 10)
      resizeTimes.push_back(cpuResizeMs);
  }
  EGLDisplay d = eglGetDisplay(EGL_DEFAULT_DISPLAY);
  EGLint ma, mi;
  if (!eglInitialize(d, &ma, &mi))
    return 1;
  eglBindAPI(EGL_OPENGL_ES_API);
  EGLint ca[] = {EGL_RENDERABLE_TYPE, EGL_OPENGL_ES3_BIT, EGL_SURFACE_TYPE,
                 EGL_PBUFFER_BIT, EGL_NONE};
  EGLConfig cfg;
  EGLint n;
  eglChooseConfig(d, ca, &cfg, 1, &n);
  EGLint pa[] = {EGL_WIDTH, 1, EGL_HEIGHT, 1, EGL_NONE},
         xa[] = {EGL_CONTEXT_CLIENT_VERSION, 3, EGL_NONE};
  EGLSurface sf = eglCreatePbufferSurface(d, cfg, pa);
  EGLContext cx = eglCreateContext(d, cfg, EGL_NO_CONTEXT, xa);
  if (cx == EGL_NO_CONTEXT || !eglMakeCurrent(d, sf, sf, cx))
    return 1;
  GLuint sh = glCreateShader(GL_COMPUTE_SHADER);
  glShaderSource(sh, 1, &shader, nullptr);
  glCompileShader(sh);
  GLint ok;
  glGetShaderiv(sh, GL_COMPILE_STATUS, &ok);
  if (!ok) {
    char l[4096];
    glGetShaderInfoLog(sh, sizeof(l), nullptr, l);
    std::cerr << l;
    return 1;
  }
  GLuint pr = glCreateProgram();
  glAttachShader(pr, sh);
  glLinkProgram(pr);
  glGetProgramiv(pr, GL_LINK_STATUS, &ok);
  if (!ok)
    return 1;
  glUseProgram(pr);
  GLint ml = glGetUniformLocation(pr, "mode");
  GLuint b[5];
  glGenBuffers(5, b);
  auto pack = [](const std::vector<uint8_t> &v) {
    std::vector<uint32_t> p((v.size() + 3) / 4);
    for (size_t i = 0; i < v.size(); i++)
      p[i / 4] |= uint32_t(v[i]) << ((i % 4) * 8);
    return p;
  };
  auto py = pack(y);
  glBindBuffer(GL_SHADER_STORAGE_BUFFER, b[0]);
  glBufferData(GL_SHADER_STORAGE_BUFFER, py.size() * 4, py.data(),
               GL_DYNAMIC_DRAW);
  glBindBufferBase(GL_SHADER_STORAGE_BUFFER, 0, b[0]);
  glBindBuffer(GL_SHADER_STORAGE_BUFFER, b[1]);
  glBufferData(GL_SHADER_STORAGE_BUFFER, RGBPIX * 4, nullptr, GL_DYNAMIC_DRAW);
  glBindBufferBase(GL_SHADER_STORAGE_BUFFER, 1, b[1]);
  glBindBuffer(GL_SHADER_STORAGE_BUFFER, b[2]);
  glBufferData(GL_SHADER_STORAGE_BUFFER, NF * 4, nullptr, GL_DYNAMIC_DRAW);
  glBindBufferBase(GL_SHADER_STORAGE_BUFFER, 2, b[2]);
  glBindBuffer(GL_SHADER_STORAGE_BUFFER, b[3]);
  glBufferData(GL_SHADER_STORAGE_BUFFER, w.size() * 4, w.data(),
               GL_STATIC_DRAW);
  glBindBufferBase(GL_SHADER_STORAGE_BUFFER, 3, b[3]);
  glBindBuffer(GL_SHADER_STORAGE_BUFFER, b[4]);
  glBufferData(GL_SHADER_STORAGE_BUFFER, 4, nullptr, GL_DYNAMIC_READ);
  glBindBufferBase(GL_SHADER_STORAGE_BUFFER, 4, b[4]);
  uint32_t maxByteDiff = 0;
  auto run = [&](bool readRgb) {
    glUniform1i(ml, 0);
    glDispatchCompute((RGBPIX + 63) / 64, 1, 1);
    glMemoryBarrier(GL_SHADER_STORAGE_BARRIER_BIT);
    glUniform1i(ml, 1);
    glDispatchCompute((NF + 63) / 64, 1, 1);
    glMemoryBarrier(GL_SHADER_STORAGE_BARRIER_BIT);
    glUniform1i(ml, 2);
    glDispatchCompute(1, 1, 1);
    glMemoryBarrier(GL_SHADER_STORAGE_BARRIER_BIT |
                    GL_BUFFER_UPDATE_BARRIER_BIT);
    float logit = 0;
    glBindBuffer(GL_SHADER_STORAGE_BUFFER, b[4]);
    float *p = (float *)glMapBufferRange(GL_SHADER_STORAGE_BUFFER, 0, 4,
                                         GL_MAP_READ_BIT);
    if (!p)
      return double(NAN);
    logit = *p;
    glUnmapBuffer(GL_SHADER_STORAGE_BUFFER);
    if (readRgb) {
      glBindBuffer(GL_SHADER_STORAGE_BUFFER, b[1]);
      void *q = glMapBufferRange(GL_SHADER_STORAGE_BUFFER, 0, RGBPIX * 4,
                                 GL_MAP_READ_BIT);
      if (!q)
        return double(NAN);
      auto *gpuRgb = static_cast<const uint32_t *>(q);
      for (int i = 0; i < RGBPIX; i++)
        for (int c = 0; c < 3; c++)
          maxByteDiff =
              std::max(maxByteDiff,
                       uint32_t(std::abs(int((gpuRgb[i] >> (8 * c)) & 255u) -
                                         int(rgb[i * 3 + c]))));
      glUnmapBuffer(GL_SHADER_STORAGE_BUFFER);
    }
    return double(logit);
  };
  double glog = run(false);
  auto stats = [](std::vector<double> &v, double q) {
    std::sort(v.begin(), v.end());
    return v[size_t(q * (v.size() - 1))];
  };
  (void)run(true);
  std::vector<double> res, upload, convert;
  for (int r = 0; r < 110; r++) {
    auto c0 = std::chrono::steady_clock::now();
    glUniform1i(ml, 0);
    glDispatchCompute((RGBPIX + 63) / 64, 1, 1);
    glMemoryBarrier(GL_SHADER_STORAGE_BARRIER_BIT |
                    GL_BUFFER_UPDATE_BARRIER_BIT);
    glFinish();
    auto c1 = std::chrono::steady_clock::now();
    if (r >= 10)
      convert.push_back(
          std::chrono::duration<double, std::milli>(c1 - c0).count());
    auto a = std::chrono::steady_clock::now();
    double z = run(false);
    auto q = std::chrono::steady_clock::now();
    if (r >= 10)
      res.push_back(std::chrono::duration<double, std::milli>(q - a).count());
    auto u = std::chrono::steady_clock::now();
    glBindBuffer(GL_SHADER_STORAGE_BUFFER, b[0]);
    glBufferData(GL_SHADER_STORAGE_BUFFER, py.size() * 4, py.data(),
                 GL_DYNAMIC_DRAW);
    glBindBufferBase(GL_SHADER_STORAGE_BUFFER, 0, b[0]);
    z = run(false);
    auto v = std::chrono::steady_clock::now();
    if (r >= 10)
      upload.push_back(
          std::chrono::duration<double, std::milli>(v - u).count());
  }
  std::cout << "renderer=" << glGetString(GL_RENDERER) << " CPU=" << cl
            << " GPU=" << glog << " absdiff=" << std::abs(cl - glog)
            << " max_rgb_byte_diff=" << maxByteDiff
            << "\nCPU pipeline p50/p95=" << stats(ct, .5) << "/"
            << stats(ct, .95) << " ms\n"
            << "\nCPU resize-only p50/p95=" << stats(resizeTimes, .5) << "/"
            << stats(resizeTimes, .95)
            << " ms\nGPU resident p50/p95=" << stats(res, .5) << "/"
            << stats(res, .95)
            << " ms\nGPU YUV-to-RGB only p50/p95=" << stats(convert, .5) << "/"
            << stats(convert, .95)
            << " ms\nGPU full YUV upload p50/p95=" << stats(upload, .5) << "/"
            << stats(upload, .95) << " ms\n";
  return !std::isfinite(cl) || !std::isfinite(glog) || maxByteDiff > 2 ||
         std::abs(cl - glog) > 1e-3 * std::max(1., std::abs(cl));
}
