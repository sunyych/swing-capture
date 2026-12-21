"""Optional ffmpeg based loud transient prescreening for studio clips."""
from __future__ import annotations

import array
import math
import shutil
import subprocess
import sys
from pathlib import Path


def detect_audio_impacts(
    video: Path, *, threshold: float = 6.0, cooldown_ms: int = 4400,
    sample_rate: int = 8000,
) -> list[dict]:
    """Return coarse impact peak times using robust short-term RMS/MAD scores.

    Missing ffmpeg, unreadable media, or silent tracks simply produce no hits.
    """
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg or not Path(video).is_file():
        return []
    command = [
        ffmpeg, "-v", "error", "-i", str(video), "-vn",
        "-af", "aresample=async=1:first_pts=0", "-ac", "1",
        "-ar", str(sample_rate), "-f", "s16le", "-",
    ]
    try:
        proc = subprocess.run(command, capture_output=True, timeout=180, check=True)
    except (OSError, subprocess.SubprocessError):
        return []
    pcm = array.array("h")
    pcm.frombytes(proc.stdout)
    if not pcm:
        return []
    if sys.byteorder != "little":
        pcm.byteswap()
    hop = sample_rate // 20
    levels = []
    for start in range(0, len(pcm), hop):
        end = min(start + hop, len(pcm))
        energy = sum((pcm[index] / 32768.0) ** 2 for index in range(start, end))
        levels.append(math.sqrt(energy / max(1, end - start)))
    peaks = []
    for index, level in enumerate(levels):
        neighborhood = levels[max(0, index - 40):index] + levels[index + 1:index + 41]
        if not neighborhood:
            continue
        ordered = sorted(neighborhood)
        median = ordered[len(ordered) // 2]
        deviations = sorted(abs(value - median) for value in neighborhood)
        mad = deviations[len(deviations) // 2] or 1e-5
        score = (level - median) / mad
        local = levels[max(0, index - 2):index + 3]
        timestamp = index * hop * 1000.0 / sample_rate
        if score >= threshold and level >= 0.012 and level >= max(local):
            peaks.append({"timestamp_ms": timestamp, "impact_score": score})
    selected = []
    for peak in sorted(peaks, key=lambda item: item["impact_score"], reverse=True):
        if all(abs(peak["timestamp_ms"] - item["timestamp_ms"]) >= cooldown_ms for item in selected):
            selected.append(peak)
    highest_scoring = sorted(selected, key=lambda item: item["impact_score"], reverse=True)[:400]
    return sorted(highest_scoring, key=lambda item: item["timestamp_ms"])
