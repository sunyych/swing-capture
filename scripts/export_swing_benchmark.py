"""Export a deterministic RGB benchmark payload from human-reviewed audio swings."""
from __future__ import annotations

import argparse
import json
import math
from pathlib import Path

import numpy as np
from sklearn.linear_model import LogisticRegression
from sklearn.preprocessing import StandardScaler

from compare_swing_inputs import load_samples
from swing_rgb_features import extract_rgb_features


def export(review_dir: Path, output_path: Path, *, model_reviewed: bool = False) -> dict:
    samples = [item for item in load_samples(review_dir) if item.get("audio_peak_ms") is not None]
    if model_reviewed:
        samples = [item for item in load_samples(review_dir)
                   if item.get("rgb_score") is not None and math.isfinite(float(item["rgb_score"]))]
    if not samples:
        reason = "No human-labelled candidates with finite rgb_score" if model_reviewed else "No human-reviewed audio candidates"
        raise ValueError(reason)
    rows = []
    labels = []
    for sample in samples:
        features = extract_rgb_features(
            Path(sample["source_video"]),
            float(sample["window_start_ms"]),
            float(sample["window_end_ms"]),
        )
        if features.shape != (17664,):
            raise ValueError(f"Candidate {sample['candidate_id']} has invalid RGB feature shape {features.shape}")
        rows.append(features)
        labels.append(int(sample["label"]))
    X = np.asarray(rows, dtype=np.float32)
    y = np.asarray(labels, dtype=np.int32)
    if len(np.unique(y)) < 2:
        raise ValueError("Need both positive and negative human labels")
    scaler = StandardScaler()
    standardized = scaler.fit_transform(X)
    model = LogisticRegression(class_weight="balanced", max_iter=2000, random_state=42)
    model.fit(standardized, y)
    weights = model.coef_[0] / scaler.scale_
    bias = model.intercept_[0] - float(np.dot(weights, scaler.mean_))

    rng = np.random.default_rng(42)
    synthetic = rng.integers(0, 256, size=(12, 96, 96, 3), dtype=np.uint8)
    synthetic_features = extract_rgb_features_from_frames(synthetic)
    logit = float(np.dot(weights, synthetic_features) + bias)
    # Header is folded linear weights plus bias, followed by raw synthetic RGB frames.
    header = np.concatenate((weights, np.asarray([bias]))).astype("<f4").tobytes()
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_bytes(header + synthetic.tobytes())
    return {"sample_count": len(samples), "positive_count": int(y.sum()), "negative_count": int(len(y) - y.sum()),
            "feature_count": int(X.shape[1]), "synthetic_logit": logit, "output_bytes": output_path.stat().st_size}


def extract_rgb_features_from_frames(frames: np.ndarray) -> np.ndarray:
    normalized = frames.astype(np.float32) / 255.0
    pooled = normalized.reshape(12, 16, 6, 16, 6, 3).mean(axis=(2, 4))
    difference = np.abs(np.diff(pooled, axis=0))
    return np.concatenate((pooled.reshape(-1), difference.reshape(-1))).astype(np.float32)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--review-dir", type=Path, default=Path("artifacts/review/train_studio"))
    parser.add_argument("--output", type=Path, default=Path("artifacts/comparison/bench-input.bin"))
    parser.add_argument("--model-reviewed", action="store_true",
                        help="fit from human-labelled candidates with finite rgb_score, including visual hits")
    args = parser.parse_args()
    print(json.dumps(export(args.review_dir, args.output, model_reviewed=args.model_reviewed), indent=2))


if __name__ == "__main__":
    main()
