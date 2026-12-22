# Swing RGB 基准复现

此基准使用合成帧和离线训练的线性分类器。四个 Rust 命令行程序测量以下路径。

- `bench_swing_gpu` 对比 CPU 与 GLES 的 RGB 特征及 logit，并计时 GPU 上传、计算、同步和读回。
- `bench_swing_resize` 计时 CPU 将一帧 1280×720 YUV420P 缩放、转换并填充到 96×96 RGB。
- `bench_swing_pipeline` 测量 12 帧的 YUV 转换、特征提取和分类，对比 CPU 与 GLES 的 RGB 结果及 logit。
- `bench_swing_rolling` 测量 CPU 每追加一帧时的缩放、池化和分类。缓冲区缓存 12 帧的池化特征及相邻帧差值，等到窗口完整才分类。基准会重新生成最后 12 帧并完整重算 logit，核对滚动结果。

这些程序不打开相机。测量不涉及摄像头采集或相机零拷贝。

## 1. 生成输入

在仓库根目录运行：

```powershell
.venv-pose\Scripts\python.exe scripts\export_swing_benchmark.py
```

默认读取 `artifacts/review/train_studio` 中人工复核的音频候选，训练 StandardScaler 和 balanced LogisticRegression，并写出 `artifacts/comparison/bench-input.bin`。文件包含 17,664 个折叠权重和一个偏置（little-endian float32），后接固定随机种子生成的 12×96×96 RGB uint8 合成帧。候选窗口为 4.4 秒，峰值前后各 2.2 秒。导出会使用人工标签对应的视频窗口来拟合模型，但二进制文件不包含视频像素。

## 2. 编译 Rust ARM64 程序

在仓库根目录运行。默认使用 `D:\Android\Sdk\ndk\28.2.13676358`，可用 `-NdkRoot` 指定其他 NDK 安装路径。

```powershell
rustup target add aarch64-linux-android
.\scripts\build_swing_benchmark.ps1
```

脚本使用 Android API 29 的 NDK 链接配置，将四个二进制文件放在 `artifacts/comparison`。运行 GLES 基准需要设备支持 OpenGL ES 3.1。在主机可运行以下测试。主机版的两个 GLES 程序仅运行 CPU 路径。

```powershell
cargo test --locked --manifest-path native/swing_bench/Cargo.toml
```

## 3. 推送并在设备运行

连接已授权的 ARM64 Android 设备后，使用唯一目录名避免覆盖其他任务：

```powershell
$remote = "/data/local/tmp/swing-bench-$(Get-Date -Format yyyyMMdd-HHmmss)"
$serial = "RZCY622LRFY"
adb -s $serial shell "mkdir -p $remote"
adb -s $serial push artifacts\comparison\bench_swing_gpu "$remote/bench_swing_gpu"
adb -s $serial push artifacts\comparison\bench_swing_resize "$remote/bench_swing_resize"
adb -s $serial push artifacts\comparison\bench_swing_pipeline "$remote/bench_swing_pipeline"
adb -s $serial push artifacts\comparison\bench_swing_rolling "$remote/bench_swing_rolling"
adb -s $serial push artifacts\comparison\bench-input.bin "$remote/bench-input.bin"
adb -s $serial shell "chmod 755 $remote/bench_swing_gpu $remote/bench_swing_resize $remote/bench_swing_pipeline $remote/bench_swing_rolling"
adb -s $serial shell "$remote/bench_swing_gpu $remote/bench-input.bin"
adb -s $serial shell "$remote/bench_swing_resize"
adb -s $serial shell "$remote/bench_swing_pipeline $remote/bench-input.bin"
adb -s $serial shell "$remote/bench_swing_rolling $remote/bench-input.bin"
```

GPU 程序必须接收输入文件名参数。保存终端输出以记录设备 renderer、CPU/GPU logit 差值和本机测得的耗时。耗时只代表该设备、该驱动和该合成工作负载，不能当作真实视频处理 FPS 或摄像头帧率保证。
