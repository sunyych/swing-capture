#!/usr/bin/env python3
"""Score dense 4.4s RGB windows from a predecoded 60/11-fps thumbnail cache."""
from __future__ import annotations

import argparse
import json
import math
import time
from pathlib import Path

import numpy as np

FRAME_BYTES = 96 * 96 * 3
FRAME_MS = 1000.0 * 11.0 / 60.0
WINDOW_FRAMES = 24
WINDOW_MS = WINDOW_FRAMES * FRAME_MS
STRIDE_FRAMES = 2
FEATURES = 17664


def rgb_features(frames: np.ndarray) -> np.ndarray:
    """Build the exporter's 17664 RGB cell means and adjacent differences."""
    if frames.shape != (12, 96, 96, 3):
        raise ValueError(f"Expected (12, 96, 96, 3), got {frames.shape}")
    pooled = frames.astype(np.float32).reshape(12, 16, 6, 16, 6, 3).mean(axis=(2, 4)) / 255.0
    return np.concatenate((pooled.reshape(-1), np.abs(np.diff(pooled, axis=0)).reshape(-1)))


def dense_scores(cache: np.ndarray, weights: np.ndarray) -> list[dict]:
    rows = []
    if len(cache) < WINDOW_FRAMES:
        raise ValueError(f"RGB cache needs at least {WINDOW_FRAMES} frames; got {len(cache)}")
    # Pool each cached RGB frame once; every overlapping window reuses these cells.
    pooled = np.empty((len(cache), 16, 16, 3), dtype=np.float32)
    chunk_size = 256
    for offset in range(0, len(cache), chunk_size):
        chunk = cache[offset:offset + chunk_size]
        pooled[offset:offset + len(chunk)] = chunk.reshape(len(chunk), 16, 6, 16, 6, 3).mean(axis=(2, 4)) / 255.0
    starts = list(range(0, len(cache) - WINDOW_FRAMES + 1))
    last = len(cache) - WINDOW_FRAMES
    if starts[-1] != last:
        starts.append(last)
    for start in starts:
        sampled = pooled[start:start + WINDOW_FRAMES:2]
        if len(sampled) != 12:
            continue
        features = np.concatenate((sampled.reshape(-1), np.abs(np.diff(sampled, axis=0)).reshape(-1)))
        logit = float(np.dot(weights[:FEATURES], features) + weights[FEATURES])
        score = 1.0 / (1.0 + math.exp(-max(-80.0, min(80.0, logit))))
        rows.append({"frame_start": start, "frame_end": start + WINDOW_FRAMES - 1,
                     "window_start_ms": start * FRAME_MS,
                     "window_end_ms": start * FRAME_MS + WINDOW_MS,
                     "peak_timestamp_ms": start * FRAME_MS + 12 * FRAME_MS,
                     "rgb_score": score, "rgb_logit": logit})
    return rows


def is_local_max(scores: list[dict], i: int) -> bool:
    value = scores[i]["rgb_score"]
    return all(value >= scores[j]["rgb_score"] for j in range(max(0, i - 1), min(len(scores), i + 2)) if j != i)


def select_candidates(scores: list[dict], anchors: list[dict], *, source_id: str,
                      source_video: str, source_name: str, threshold: float = 0.5) -> list[dict]:
    output = []
    assigned: set[int] = set()
    # Keep every prior audio anchor, assigning its nearest dense RGB window and preserving ID.
    for anchor in anchors:
        peak = float(anchor.get("audio_peak_ms", anchor.get("peak_timestamp_ms", 0)))
        if not scores:
            continue
        index = min(range(len(scores)), key=lambda i: abs(scores[i]["peak_timestamp_ms"] - peak))
        assigned.add(index)
        output.append({**{k: v for k, v in anchor.items() if k in ("candidate_id", "source_candidate_index", "window_start_ms", "window_end_ms")},
                       "source_id": source_id, "source_video": source_video, "source_name": source_name,
                       "window_start_ms": anchor.get("window_start_ms", scores[index]["window_start_ms"]),
                       "window_end_ms": anchor.get("window_end_ms", scores[index]["window_end_ms"]),
                       "peak_timestamp_ms": peak, "rgb_score": scores[index]["rgb_score"],
                       "review_origin": "audio"})
    chosen = []
    anchor_points = [float(a.get("audio_peak_ms", a.get("peak_timestamp_ms", 0))) for a in anchors]
    for i in sorted(range(len(scores)), key=lambda j: scores[j]["rgb_score"], reverse=True):
        score = scores[i]
        if i in assigned or score["rgb_score"] < threshold or not is_local_max(scores, i):
            continue
        t = score["peak_timestamp_ms"]
        if any(abs(t - anchor) < 4400 for anchor in anchor_points):
            continue
        if any(abs(t - scores[j]["peak_timestamp_ms"]) < 4400 for j in chosen):
            continue
        chosen.append(i)
    for offset, i in enumerate(sorted(chosen, key=lambda j: scores[j]["peak_timestamp_ms"]), 1):
        score = scores[i]
        output.append({"candidate_id": f"{source_id}_rgb_{int(round(score['peak_timestamp_ms'])):09d}",
                       "source_id": source_id, "source_video": source_video, "source_name": source_name,
                       "source_candidate_index": len(anchors) + offset,
                       "window_start_ms": score["window_start_ms"], "window_end_ms": score["window_end_ms"],
                       "peak_timestamp_ms": score["peak_timestamp_ms"], "rgb_score": score["rgb_score"],
                       "review_origin": "visual"})
    return sorted(output, key=lambda candidate: candidate["peak_timestamp_ms"])


def scan(cache_path: Path, model_path: Path, review_dir: Path, source_id: str,
         output_path: Path, threshold: float = 0.5) -> dict:
    started = time.perf_counter()
    raw = cache_path.read_bytes()
    if len(raw) % FRAME_BYTES:
        raise ValueError("RGB cache size is not a whole number of 96x96 RGB frames")
    cache = np.frombuffer(raw, dtype=np.uint8).reshape(-1, 96, 96, 3)
    model = np.fromfile(model_path, dtype="<f4")
    if model.size < FEATURES + 1:
        raise ValueError("Model must contain 17664 little-endian weights and a bias")
    manifest = json.loads((review_dir / "manifest.json").read_text(encoding="utf-8"))
    sources = {s["source_id"]: s for s in manifest.get("sources", [])}
    source = sources.get(source_id)
    if not source:
        raise ValueError(f"Source {source_id} is absent from manifest")
    anchors = [c for c in manifest.get("candidates", [])
               if c.get("source_id") == source_id and c.get("audio_peak_ms") is not None]
    scores = dense_scores(cache, model[:FEATURES + 1])
    candidates = select_candidates(scores, anchors, source_id=source_id,
                                   source_video=source.get("path", ""),
                                   source_name=source.get("name", source_id), threshold=threshold)
    elapsed = time.perf_counter() - started
    result = {"source_id": source_id, "cache_frames": len(cache), "window_count": len(scores),
              "anchor_count": len(anchors), "candidate_count": len(candidates),
              "elapsed_seconds": elapsed,
              "candidates": candidates, "dense_scores": scores}
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(json.dumps(result, indent=2), encoding="utf-8")
    return result


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--cache", type=Path, required=True)
    parser.add_argument("--model", type=Path, default=Path("artifacts/comparison/bench-input.bin"))
    parser.add_argument("--review-dir", type=Path, default=Path("artifacts/review/train_studio"))
    parser.add_argument("--source-id", required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--threshold", type=float, default=0.5)
    args = parser.parse_args()
    print(json.dumps({k: v for k, v in scan(args.cache, args.model, args.review_dir,
          args.source_id, args.output, args.threshold).items() if k not in ("dense_scores", "candidates")}, indent=2))


if __name__ == "__main__":
    main()
