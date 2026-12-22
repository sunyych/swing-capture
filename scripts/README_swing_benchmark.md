# Swing RGB 基准复现

此基准只处理合成帧和离线训练得到的线性分类器。它不打开相机，也不测量真实摄像头采集帧率。`bench_swing_gpu` 将 CPU 与 GLES compute 的特征及 logit 对照；`bench_swing_resize` 计时合成 YUV420P 到 RGB 的缩放转换；`bench_swing_pipeline` 测量完整 12 帧合成 YUV 到 RGB、特征和 logit 路径；`bench_swing_rolling` 测量初始窗口后按滚动窗口追加处理的 CPU 路径。两者都使用合成输入，不代表相机零拷贝。

## 1. 生成输入

在仓库根目录运行：

```powershell
.venv-pose\Scripts\python.exe scripts\export_swing_benchmark.py
```

默认读取 `artifacts/review/train_studio` 中人工复核的音频候选，训练 StandardScaler 和 balanced LogisticRegression，并写出 `artifacts/comparison/bench-input.bin`。文件包含 17,664 个折叠权重和一个偏置（little-endian float32），后接固定随机种子生成的 12×96×96 RGB uint8 合成帧。候选窗口为 4.4 秒，峰值前后各 2.2 秒。导出会使用人工标签对应的视频窗口来拟合模型，但二进制文件不包含视频像素。

## 2. 用 NDK 28.2 编译

```powershell
$ndk = "D:\Android\Sdk\ndk\28.2.13676358\toolchains\llvm\prebuilt\windows-x86_64\bin\aarch64-linux-android29-clang++.cmd"
& $ndk -O3 -static-libstdc++ scripts\bench_swing_gpu.cpp -o artifacts\comparison\bench_swing_gpu -lEGL -lGLESv3
& $ndk -O3 -static-libstdc++ scripts\bench_swing_resize.cpp -o artifacts\comparison\bench_swing_resize
& $ndk -O3 -static-libstdc++ scripts\bench_swing_pipeline.cpp -o artifacts\comparison\bench_swing_pipeline -lEGL -lGLESv3
& $ndk -O3 -static-libstdc++ scripts\bench_swing_rolling.cpp -o artifacts\comparison\bench_swing_rolling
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
