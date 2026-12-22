"""Compact RGB appearance and motion features for offline swing comparison."""
from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import numpy as np


SAMPLE_COUNT = 12
WIDTH = 96
HEIGHT = 96


def extract_rgb_features(video_path: Path, start_ms: float, end_ms: float) -> np.ndarray:
    """Decode 12 evenly spaced upright RGB thumbnails and pooled frame differences.

    Returns 12 * 16 * 16 * 3 mean-color cells plus 11 pooled absolute-difference
    maps at 16x16, flattened as float32 in [0, 1]. Invalid/empty windows return
    an empty float32 vector.
    """
    ffmpeg = shutil.which("ffmpeg")
    duration = (float(end_ms) - float(start_ms)) / 1000.0
    if not ffmpeg or duration <= 0 or not Path(video_path).is_file():
        return np.empty(0, dtype=np.float32)
    seek = max(0.0, float(start_ms) / 1000.0)
    filters = (
        f"fps={SAMPLE_COUNT}/{duration:.9f},"
        f"scale={WIDTH}:{HEIGHT}:force_original_aspect_ratio=decrease,"
        f"pad={WIDTH}:{HEIGHT}:(ow-iw)/2:(oh-ih)/2,"
        "setsar=1,format=rgb24"
    )
    command = [
        ffmpeg, "-v", "error", "-ss", f"{seek:.6f}", "-i", str(video_path),
        "-t", f"{duration:.6f}", "-an", "-vf", filters, "-f", "rawvideo",
        "-pix_fmt", "rgb24", "-",
    ]
    try:
        result = subprocess.run(command, capture_output=True, timeout=60, check=True)
    except (OSError, subprocess.SubprocessError):
        return np.empty(0, dtype=np.float32)
    frame_bytes = WIDTH * HEIGHT * 3
    count = min(SAMPLE_COUNT, len(result.stdout) // frame_bytes)
    if count == 0:
        return np.empty(0, dtype=np.float32)
    frames = np.frombuffer(result.stdout[:count * frame_bytes], dtype=np.uint8)
    frames = frames.reshape(count, HEIGHT, WIDTH, 3).astype(np.float32) / 255.0
    if count < SAMPLE_COUNT:
        padding = np.repeat(frames[-1:], SAMPLE_COUNT - count, axis=0)
        frames = np.concatenate((frames, padding), axis=0)
    # Spatial pooling retains scene/player position and coarse color while compacting.
    pooled = frames.reshape(SAMPLE_COUNT, 16, 6, 16, 6, 3).mean(axis=(2, 4))
    differences = np.abs(np.diff(pooled, axis=0))
    return np.concatenate((pooled.reshape(-1), differences.reshape(-1))).astype(np.float32)
