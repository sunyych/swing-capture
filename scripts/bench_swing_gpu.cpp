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
constexpr int T = 12, W = 96, H = 96, G = 16, RGBF = 12 * 16 * 16 * 3,
              NF = 17664, NP = T * W * H * 3;
const char *src = R"GLSL(#version 310 es
layout(local_size_x=64) in;
layout(std430,binding=0) readonly buffer B0{uint px[];};
layout(std430,binding=1) readonly buffer B1{float wt[];};
layout(std430,binding=2) buffer B2{float outv[];};
layout(std430,binding=3) buffer B3{float result[];};
uniform int mode;
shared float sums[64];
uint byteAt(uint p){return (px[p>>2u]>>(8u*(p&3u)))&255u;}
void main(){uint i=gl_GlobalInvocationID.x;if(mode==0){if(i>=17664u)return;uint ch,cell,t,gx,gy;float s=0.;
 if(i<9216u){ch=i%3u;cell=i/3u;gx=cell%16u;gy=(cell/16u)%16u;t=cell/256u;for(uint y=0u;y<6u;y++)for(uint x=0u;x<6u;x++){uint p=((t*96u+gy*6u+y)*96u+gx*6u+x)*3u+ch;s+=float(byteAt(p));}outv[i]=s/(36.*255.);}
 else{uint q=i-9216u;ch=q%3u;cell=q/3u;gx=cell%16u;gy=(cell/16u)%16u;t=cell/256u;for(uint y=0u;y<6u;y++)for(uint x=0u;x<6u;x++){uint p0=((t*96u+gy*6u+y)*96u+gx*6u+x)*3u+ch;uint p1=p0+96u*96u*3u;float a=float(byteAt(p0)),b=float(byteAt(p1));s+=b-a;}outv[i]=abs(s)/(36.*255.);}}
 else {float part=0.;for(uint j=i;j<17664u;j+=64u)part+=outv[j]*wt[j];sums[gl_LocalInvocationID.x]=part;barrier();if(gl_LocalInvocationID.x==0u){float v=wt[17664];for(int k=0;k<64;k++)v+=sums[k];result[0]=v;}}
})GLSL";
int main(int argc, char **argv) {
  if (argc != 2) {
    std::cerr << "usage: bench_swing_gpu <input.bin>\n";
    return 2;
  }
  std::ifstream f(argv[1], std::ios::binary);
  std::vector<float> w(17665);
  std::vector<uint8_t> raw(NP);
  f.read((char *)w.data(), w.size() * 4);
  f.read((char *)raw.data(), raw.size());
  if (!f) {
    std::cerr << "input needs 17665 float32 values then RGB window bytes\n";
    return 2;
  }
  std::vector<uint32_t> packed((NP + 3) / 4, 0);
  for (int i = 0; i < NP; i++)
    packed[i / 4] |= uint32_t(raw[i]) << ((i % 4) * 8);
  std::vector<float> cf(NF);
  auto cpuCalc = [&]() {
    for (int t = 0; t < T; t++)
      for (int gy = 0; gy < 16; gy++)
        for (int gx = 0; gx < 16; gx++)
          for (int c = 0; c < 3; c++) {
            double s = 0;
            for (int y = 0; y < 6; y++)
              for (int x = 0; x < 6; x++)
                s += raw[((t * H + gy * 6 + y) * W + gx * 6 + x) * 3 + c];
            cf[((t * 16 + gy) * 16 + gx) * 3 + c] = float(s / (36 * 255.));
          }
    for (int t = 0; t < 11; t++)
      for (int gy = 0; gy < 16; gy++)
        for (int gx = 0; gx < 16; gx++)
          for (int c = 0; c < 3; c++) {
            double s = 0;
            for (int y = 0; y < 6; y++)
              for (int x = 0; x < 6; x++) {
                int p = ((t * H + gy * 6 + y) * W + gx * 6 + x) * 3 + c;
                s += int(raw[p]) - int(raw[p + W * H * 3]);
              }
            cf[RGBF + (((t * 16 + gy) * 16 + gx) * 3 + c)] =
                float(std::abs(s) / (36. * 255.));
          }
  };
  auto cpuLogit = [&]() {
    double v = w[17664];
    for (int i = 0; i < NF; i++)
      v += double(cf[i]) * w[i];
    return v;
  };
  std::vector<double> ct;
  for (int r = 0; r < 110; r++) {
    auto a = std::chrono::steady_clock::now();
    cpuCalc();
    volatile double v = cpuLogit();
    (void)v;
    auto b = std::chrono::steady_clock::now();
    if (r >= 10)
      ct.push_back(std::chrono::duration<double, std::milli>(b - a).count());
  }
  double cpu = cpuLogit();
  EGLDisplay d = eglGetDisplay(EGL_DEFAULT_DISPLAY);
  EGLint ma, mi;
  if (d == EGL_NO_DISPLAY || !eglInitialize(d, &ma, &mi)) {
    std::cerr << "eglInitialize failed\n";
    return 1;
  }
  eglBindAPI(EGL_OPENGL_ES_API);
  EGLint ca[] = {EGL_RENDERABLE_TYPE, EGL_OPENGL_ES3_BIT, EGL_SURFACE_TYPE,
                 EGL_PBUFFER_BIT, EGL_NONE};
  EGLConfig cfg;
  EGLint n;
  eglChooseConfig(d, ca, &cfg, 1, &n);
  EGLint pa[] = {EGL_WIDTH, 1, EGL_HEIGHT, 1, EGL_NONE};
  EGLSurface sf = eglCreatePbufferSurface(d, cfg, pa);
  EGLint xa[] = {EGL_CONTEXT_CLIENT_VERSION, 3, EGL_NONE};
  EGLContext cx = eglCreateContext(d, cfg, EGL_NO_CONTEXT, xa);
  if (cx == EGL_NO_CONTEXT || !eglMakeCurrent(d, sf, sf, cx)) {
    std::cerr << "GLES context failed\n";
    return 1;
  }
  GLuint sh = glCreateShader(GL_COMPUTE_SHADER);
  glShaderSource(sh, 1, &src, nullptr);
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
  if (!ok) {
    std::cerr << "link failed\n";
    return 1;
  }
  glUseProgram(pr);
  GLint mode = glGetUniformLocation(pr, "mode");
  GLuint b[4];
  glGenBuffers(4, b);
  glBindBuffer(GL_SHADER_STORAGE_BUFFER, b[0]);
  glBufferData(GL_SHADER_STORAGE_BUFFER, packed.size() * 4, packed.data(),
               GL_STREAM_DRAW);
  glBindBufferBase(GL_SHADER_STORAGE_BUFFER, 0, b[0]);
  glBindBuffer(GL_SHADER_STORAGE_BUFFER, b[1]);
  glBufferData(GL_SHADER_STORAGE_BUFFER, w.size() * 4, w.data(),
               GL_STATIC_DRAW);
  glBindBufferBase(GL_SHADER_STORAGE_BUFFER, 1, b[1]);
  glBindBuffer(GL_SHADER_STORAGE_BUFFER, b[2]);
  glBufferData(GL_SHADER_STORAGE_BUFFER, NF * 4, nullptr, GL_DYNAMIC_READ);
  glBindBufferBase(GL_SHADER_STORAGE_BUFFER, 2, b[2]);
  glBindBuffer(GL_SHADER_STORAGE_BUFFER, b[3]);
  glBufferData(GL_SHADER_STORAGE_BUFFER, 4, nullptr, GL_DYNAMIC_READ);
  glBindBufferBase(GL_SHADER_STORAGE_BUFFER, 3, b[3]);
  auto gpuRun = [&]() {
    glUniform1i(mode, 0);
    glDispatchCompute((NF + 63) / 64, 1, 1);
    glMemoryBarrier(GL_SHADER_STORAGE_BARRIER_BIT);
    glUniform1i(mode, 1);
    glDispatchCompute(1, 1, 1);
    glMemoryBarrier(GL_SHADER_STORAGE_BARRIER_BIT |
                    GL_BUFFER_UPDATE_BARRIER_BIT);
    glBindBuffer(GL_SHADER_STORAGE_BUFFER, b[3]);
    float *p = (float *)glMapBufferRange(GL_SHADER_STORAGE_BUFFER, 0, 4,
                                         GL_MAP_READ_BIT);
    if (!p) {
      std::cerr << "GPU logit map failed\\n";
      return std::numeric_limits<double>::quiet_NaN();
    }
    float v = *p;
    glUnmapBuffer(GL_SHADER_STORAGE_BUFFER);
    return double(v);
  };
  double gpu = gpuRun();
  std::vector<double> gt;
  for (int r = 0; r < 110; r++) {
    auto a = std::chrono::steady_clock::now();
    glBindBuffer(GL_SHADER_STORAGE_BUFFER, b[0]);
    glBufferData(GL_SHADER_STORAGE_BUFFER, packed.size() * 4, packed.data(),
                 GL_STREAM_DRAW);
    glBindBufferBase(GL_SHADER_STORAGE_BUFFER, 0, b[0]);
    double v = gpuRun();
    (void)v;
    auto z = std::chrono::steady_clock::now();
    if (r >= 10)
      gt.push_back(std::chrono::duration<double, std::milli>(z - a).count());
  }
  auto stat = [](std::vector<double> &v, double q) {
    std::sort(v.begin(), v.end());
    return v[size_t(q * (v.size() - 1))];
  };
  std::cout << "GL renderer: " << glGetString(GL_RENDERER) << "\n"
            << std::setprecision(10) << "CPU logit: " << cpu
            << " GPU logit: " << gpu << " abs diff: " << std::abs(cpu - gpu)
            << "\nCPU p50/p95 ms: " << stat(ct, .50) << " / " << stat(ct, .95)
            << " GPU upload+compute+sync+readback p50/p95 ms: " << stat(gt, .50)
            << " / " << stat(gt, .95) << " reps: " << gt.size() << "\n";
  if (std::abs(cpu - gpu) > 1e-4 * std::max(1., std::abs(cpu)))
    return 1;
  return 0;
}
