# 全视频 Swing RGB 扫描（PC）

此流程只在 PC 上离线运行。Train Studio 复核页面：<http://127.0.0.1:8765/?source=20261220_111927_8667b5f496&filter=model>。全片按 `fps=60/11` 解码到居中补边的 96×96 RGB 缓存。每帧间隔约 183.3 ms；扫描窗口含 24 个缓存帧（约 4.4 秒），窗口每次前移 1 帧。每个窗口抽取索引 0、2、4…22 的 12 帧，计算 RGB 网格特征和相邻帧差。

窗口概率阈值默认 `0.5`。输出会保留既有音频锚点及其 candidate ID，并将最近的 RGB 窗口分数附到该锚点；距音频锚点 4.4 秒内的视觉峰值不会另建候选。通过阈值的视觉局部峰值会生成 `review_origin: visual` 候选。扫描结果只是预测，必须人工复核。

```powershell
.venv-pose\Scripts\python.exe scripts\run_full_swing_scan.py `
  --source-id "20261220_111927_8667b5f496" `
  --review-dir artifacts\review\train_studio `
  --model artifacts\comparison\bench-input.bin `
  --output-dir artifacts\comparison\full-scan-20261220-111927
```

输出目录必须不存在。脚本保存 RGB 缓存、`scan.json` 和 `timings.json`；它会对比 ffprobe 时长推算的缓存帧数，偏差超过 ±2 帧时停止。

导入扫描候选（不会覆盖已有标签）：

```powershell
.venv-pose\Scripts\python.exe scripts\import_swing_review.py `
  --scan artifacts\comparison\full-scan-20261220-111927\scan.json `
  --review-dir artifacts\review\train_studio `
  --pose-dir artifacts\pose
```

可导出视频片段：

```powershell
.venv-pose\Scripts\python.exe scripts\export_swing_clips.py `
  --scan artifacts\comparison\full-scan-20261220-111927\scan.json `
  --out-dir artifacts\comparison\clips-20261220-111927 `
  --workers 5
```

之后在复核页面人工检查新候选并保存标签。下一轮模型只使用有人工作出正/负标签且 `rgb_score` 有限的候选（包括视觉候选）；使用明确的新输出路径：

```powershell
.venv-pose\Scripts\python.exe scripts\export_swing_benchmark.py `
  --review-dir artifacts\review\train_studio `
  --model-reviewed `
  --output artifacts\comparison\bench-input-reviewed-next.bin
```
