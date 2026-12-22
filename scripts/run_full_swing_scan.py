"""Decode a full source video to RGB cache and run the dense swing scan."""
from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import time
from pathlib import Path

from scan_swing_rgb import scan


FILTER = "fps=60/11,scale=96:96:force_original_aspect_ratio=decrease,pad=96:96:(ow-iw)/2:(oh-ih)/2,setsar=1,format=rgb24"


def run(source_id: str, review_dir: Path, model: Path, output_dir: Path) -> dict:
    if output_dir.exists():
        raise FileExistsError(f"Output directory already exists; choose a new path: {output_dir}")
    ffmpeg = shutil.which("ffmpeg")
    ffprobe = shutil.which("ffprobe")
    if not ffmpeg or not ffprobe:
        raise RuntimeError("ffmpeg and ffprobe must be available on PATH")
    manifest = json.loads((review_dir / "manifest.json").read_text(encoding="utf-8"))
    sources = {item["source_id"]: item for item in manifest.get("sources", [])}
    source = sources.get(source_id)
    if not source:
        raise ValueError(f"Unknown source_id: {source_id}")
    video = Path(source["path"])
    probe = subprocess.run(
        [ffprobe, "-v", "error", "-show_entries", "format=duration", "-of", "json", str(video)],
        capture_output=True, text=True, timeout=60, check=True,
    )
    duration = float(json.loads(probe.stdout)["format"]["duration"])
    output_dir.mkdir(parents=True, exist_ok=False)
    cache_path = output_dir / "rgb-cache-96x96.rgb"
    decode_start = time.perf_counter()
    with cache_path.open("xb") as handle:
        subprocess.run(
            [ffmpeg, "-v", "error", "-i", str(video), "-vf", FILTER, "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
            stdout=handle, stderr=subprocess.PIPE, timeout=max(600, int(duration * 2)), check=True,
        )
    decode_seconds = time.perf_counter() - decode_start
    frame_bytes = 96 * 96 * 3
    cache_bytes = cache_path.stat().st_size
    if cache_bytes % frame_bytes:
        raise ValueError(f"Decoded RGB cache has a partial frame: {cache_bytes} bytes")
    cache_frames = cache_bytes // frame_bytes
    expected_frames = duration * 60.0 / 11.0
    if abs(cache_frames - expected_frames) > 2:
        raise ValueError(
            f"Decoded frame count {cache_frames} differs from duration estimate "
            f"{expected_frames:.2f} by more than 2 frames"
        )
    scan_path = output_dir / "scan.json"
    inference_start = time.perf_counter()
    result = scan(cache_path, model, review_dir, source_id, scan_path)
    inference_seconds = time.perf_counter() - inference_start
    timings = {
        "source_id": source_id,
        "source_video": str(video),
        "duration_seconds": duration,
        "cache_frames": cache_frames,
        "expected_cache_frames": expected_frames,
        "decode_seconds": decode_seconds,
        "inference_seconds_including_model_load_and_scan_io": inference_seconds,
        "elapsed_seconds_including_decode_and_inference": decode_seconds + inference_seconds,
        "scan_output": str(scan_path),
        "cache_output": str(cache_path),
    }
    (output_dir / "timings.json").write_text(json.dumps(timings, indent=2), encoding="utf-8")
    return timings


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--source-id", required=True)
    parser.add_argument("--review-dir", type=Path, default=Path("artifacts/review/train_studio"))
    parser.add_argument("--model", type=Path, default=Path("artifacts/comparison/bench-input.bin"))
    parser.add_argument("--output-dir", type=Path, required=True)
    args = parser.parse_args()
    print(json.dumps(run(args.source_id, args.review_dir, args.model, args.output_dir), indent=2))


if __name__ == "__main__":
    main()
