#!/usr/bin/env python3
"""Offline grouped comparison of pose CSV and visual RGB swing inputs."""
from __future__ import annotations

import argparse
import csv
import json
from pathlib import Path
from typing import Sequence

import numpy as np
from sklearn.pipeline import make_pipeline
from sklearn.linear_model import LogisticRegression
from sklearn.model_selection import StratifiedGroupKFold
from sklearn.preprocessing import StandardScaler

from train_swing_csv_classifier import extract_window_features

POSITIVE = "baseball_swing"
NEGATIVE = "other"


def load_samples(review_dir: Path) -> list[dict]:
    manifest = json.loads((review_dir / "manifest.json").read_text(encoding="utf-8"))
    labels = json.loads((review_dir / "labels.json").read_text(encoding="utf-8"))
    samples = []
    for c in manifest.get("candidates", []):
        info = labels.get(c.get("candidate_id"), {})
        label = info.get("label")
        human_reviewed = (info.get("labelSource") == "human_review" or
                          (info.get("reviewedByHuman") and info.get("labelSource") in (None, "")))
        if not human_reviewed or label == "skip" or label not in {POSITIVE, NEGATIVE, "not_complete"}:
            continue
        y = 1 if label == POSITIVE else 0
        samples.append({**c, "label": y})
    return samples


def leakage_groups(samples: Sequence[dict], long_video_ms: float = 120_000) -> list[str]:
    """Group shorts by source; group long clips in 30s blocks, merging blocks
    transitively whenever windows overlap so an overlapping pair cannot split.
    """
    result = [""] * len(samples)
    by_source: dict[str, list[int]] = {}
    for i, item in enumerate(samples):
        by_source.setdefault(str(item["source_id"]), []).append(i)
    for source, ids in by_source.items():
        duration = max(float(samples[i].get("window_end_ms", 0)) for i in ids)
        if duration < long_video_ms:
            for i in ids:
                result[i] = f"{source}:short"
            continue
        # Union intervals that overlap or occupy the same contiguous 30s block.
        parents = {i: i for i in ids}
        def find(x):
            while parents[x] != x:
                parents[x] = parents[parents[x]]
                x = parents[x]
            return x

        def union(a, b):
            parents[find(a)] = find(b)

        block_owner = {}
        ordered = sorted(ids, key=lambda i: float(samples[i].get("window_start_ms", 0)))
        for i in ordered:
            start = float(samples[i].get("window_start_ms", 0))
            end = float(samples[i].get("window_end_ms", start))
            first, last = int(start // 30000), int(max(start, end - 1) // 30000)
            for block in range(first, last + 1):
                if block in block_owner:
                    union(i, block_owner[block])
                else:
                    block_owner[block] = i
            for j in ordered:
                if j == i:
                    continue
                other_start = float(samples[j].get("window_start_ms", 0))
                if other_start >= end: break
                other_end = float(samples[j].get("window_end_ms", other_start))
                if start < other_end and other_start < end:
                    union(i, j)
        for i in ids:
            result[i] = f"{source}:block:{find(i)}"
    return result


def metrics(y_true, y_pred) -> dict:
    tp = int(sum(a == 1 and b == 1 for a, b in zip(y_true, y_pred)))
    tn = int(sum(a == 0 and b == 0 for a, b in zip(y_true, y_pred)))
    fp = int(sum(a == 0 and b == 1 for a, b in zip(y_true, y_pred)))
    fn = int(sum(a == 1 and b == 0 for a, b in zip(y_true, y_pred)))
    precision = tp / (tp + fp) if tp + fp else 0.0
    recall = tp / (tp + fn) if tp + fn else 0.0
    return {"precision": precision, "recall": recall,
            "f1": 2 * precision * recall / (precision + recall) if precision + recall else 0.0,
            "accuracy": (tp + tn) / len(y_true) if y_true else 0.0,
            "confusion": {"tn": tn, "fp": fp, "fn": fn, "tp": tp}}


def evaluate(X: np.ndarray, samples: list[dict], groups: list[str]) -> dict:
    y = np.asarray([s["label"] for s in samples], dtype=int)
    if len(set(y.tolist())) < 2:
        raise ValueError("Need both positive and negative labels")
    n_groups = len(set(groups))
    n_splits = min(5, n_groups, min(sum(y == 0), sum(y == 1)))
    if n_splits < 2:
        raise ValueError("Need at least two leakage-safe folds")
    pred = np.full(len(y), -1, dtype=int)
    fold_ids = np.full(len(y), -1, dtype=int)
    splitter = StratifiedGroupKFold(n_splits=n_splits, shuffle=True, random_state=42)
    for fold, (train, test) in enumerate(splitter.split(X, y, groups)):
        model = make_pipeline(
            StandardScaler(),
            LogisticRegression(class_weight="balanced", max_iter=2000, random_state=42),
        )
        model.fit(X[train], y[train])
        pred[test] = model.predict(X[test])
        fold_ids[test] = fold
    if (pred < 0).any():
        raise ValueError("Some rows were not assigned to an out-of-fold prediction")
    output = metrics(y.tolist(), pred.tolist())
    output.update({"samples":len(samples),"input_dimensions":int(X.shape[1]),
        "group_count": n_groups,
        "split_config": {"strategy": "StratifiedGroupKFold", "n_splits": int(n_splits),
                         "shuffle": True, "random_state": 42, "groups": "source / 30s blocks merged on overlap"},
        "predictions": [{"candidate_id": s["candidate_id"], "label": int(y[i]),
                         "prediction": int(pred[i]), "source_id": s["source_id"],
                         "fold": int(fold_ids[i])} for i, s in enumerate(samples)]})
    return output


def run(review_dir: Path, output_path: Path, *, audio_only: bool = False) -> dict:
    from swing_rgb_features import extract_rgb_features
    samples = load_samples(review_dir)
    if audio_only:
        samples = [s for s in samples if s.get("audio_peak_ms") is not None]
    if not samples: raise ValueError("No labelled samples")
    pose, rgb = [], []
    for s in samples:
        path = review_dir / s["csv_rel_path"]
        with path.open(encoding="utf-8", newline="") as f:
            rows = list(csv.DictReader(f))
        if not rows:
            raise ValueError(f"Candidate {s['candidate_id']} has an empty pose CSV: {path}")
        pose.append(extract_window_features(rows))
        rgb_features = extract_rgb_features(s["source_video"], float(s["window_start_ms"]), float(s["window_end_ms"]))
        if rgb_features is None or np.asarray(rgb_features).size == 0:
            raise ValueError(f"Candidate {s['candidate_id']} has empty RGB features")
        rgb.append(rgb_features)
    groups = leakage_groups(samples)
    result = {"sample_count":len(samples), "positive_count":sum(s['label']==1 for s in samples),
              "negative_count":sum(s['label']==0 for s in samples),
              "pose":evaluate(np.asarray(pose,dtype=np.float32),samples,groups),
              "rgb":evaluate(np.asarray(rgb,dtype=np.float32),samples,groups)}
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(json.dumps(result, indent=2), encoding="utf-8")
    return result


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--review-dir", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--audio-only", action="store_true")
    args = parser.parse_args()
    result = run(args.review_dir, args.output, audio_only=args.audio_only)
    print(json.dumps({k: v for k, v in result.items() if k not in ("pose", "rgb")}, indent=2))

if __name__ == '__main__': main()
