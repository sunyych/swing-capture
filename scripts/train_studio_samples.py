#!/usr/bin/env python3
"""Turn studio labels and timeline ranges into TFLite training windows."""

from __future__ import annotations

import csv
import math
import bisect
import shutil
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

from prepare_swing_review import detect_peaks, read_csv, score_rows, write_csv
from train_swing_csv_classifier import extract_window_features
from audio_impact import detect_audio_impacts


POSITIVE_LABEL = "baseball_swing"
NEGATIVE_LABEL = "other"
SKIP_LABEL = "skip"
MIN_TRAIN_SAMPLES = 20
ASSET_FILES = (
    "swing_classifier.tflite",
    "swing_classifier_labels.json",
    "swing_classifier_report.json",
)


def window_duration(start_ms: float, end_ms: float) -> float:
    return max(0.0, float(end_ms) - float(start_ms))


def overlap_ms(a_start: float, a_end: float, b_start: float, b_end: float) -> float:
    return max(0.0, min(float(a_end), float(b_end)) - max(float(a_start), float(b_start)))


def overlap_ratio_of_first(
    first_start: float,
    first_end: float,
    second_start: float,
    second_end: float,
) -> float:
    duration = window_duration(first_start, first_end)
    if duration <= 0:
        return 0.0
    return overlap_ms(first_start, first_end, second_start, second_end) / duration


def ranges_overlap(a_start: float, a_end: float, b_start: float, b_end: float) -> bool:
    return overlap_ms(a_start, a_end, b_start, b_end) > 0


def slice_rows(rows: Sequence[dict], start_ms: float, end_ms: float) -> List[dict]:
    return [
        row
        for row in rows
        if start_ms <= float(row["timestamp_ms"]) <= end_ms
    ]


def candidate_limit_for_duration_ms(duration_ms: float) -> int:
    seconds = max(0.0, float(duration_ms)) / 1000.0
    if seconds <= 0:
        return 24
    return max(24, min(400, math.ceil(seconds / 3.0)))


def build_pose_candidates(
    *,
    review_dir: Path,
    source_id: str,
    source_name: str,
    source_video: Path,
    features_csv: Path,
    pre_roll_ms: int = 1200,
    post_roll_ms: int = 1200,
    peak_threshold: float = 1.8,
    cooldown_ms: int = 700,
    max_candidates: Optional[int] = None,
    top_k_if_empty: int = 8,
) -> List[dict]:
    rows = read_csv(features_csv)
    if not rows:
        return []
    if max_candidates is None:
        max_candidates = candidate_limit_for_duration_ms(float(rows[-1]["timestamp_ms"]))
    scored_rows = score_rows(rows)
    peak_rows = detect_peaks(
        scored_rows,
        threshold=peak_threshold,
        cooldown_ms=cooldown_ms,
        max_candidates=max_candidates,
        fallback_top_k=top_k_if_empty,
    )
    candidates: List[dict] = []
    for idx, peak_row in enumerate(peak_rows, start=1):
        peak_ms = float(peak_row["timestamp_ms"])
        start_ms = max(0.0, peak_ms - pre_roll_ms)
        end_ms = peak_ms + post_roll_ms
        candidate_id = f"{source_id}_candidate_{idx:03d}"
        candidate_dir = review_dir / "candidates" / source_id / candidate_id
        candidate_dir.mkdir(parents=True, exist_ok=True)
        csv_path = candidate_dir / f"{candidate_id}.csv"
        write_csv(csv_path, slice_rows(scored_rows, start_ms, end_ms))
        candidates.append(
            {
                "candidate_id": candidate_id,
                "source_id": source_id,
                "source_name": source_name,
                "source_video": str(source_video),
                "source_candidate_index": idx,
                "peak_timestamp_ms": peak_ms,
                "window_start_ms": start_ms,
                "window_end_ms": end_ms,
                "peak_score": float(peak_row["swing_score"]),
                "csv_rel_path": csv_path.relative_to(review_dir).as_posix(),
                "has_pose_features": True,
                "candidate_kind": "pose_candidate",
            }
        )
    scored_path = review_dir / "scored" / f"{source_id}.features.csv"
    scored_path.parent.mkdir(parents=True, exist_ok=True)
    write_csv(scored_path, scored_rows)
    return candidates


def build_audio_candidates(*, review_dir: Path, source_id: str, source_name: str,
                           source_video: Path, features_csv: Path,
                           pre_roll_ms: int = 2200, post_roll_ms: int = 2200,
                           threshold: float = 6.0) -> List[dict]:
    """Generate optional impact prescreen windows; never alters pose candidates/labels."""
    peaks = detect_audio_impacts(Path(source_video), threshold=threshold)
    if not peaks:
        return []
    rows = read_csv(features_csv) if Path(features_csv).exists() else []
    if not rows:
        return []
    result = []
    times = [float(r['timestamp_ms']) for r in rows]
    for peak in peaks:
        peak_ms = float(peak['timestamp_ms'])
        # Merge nearby pose hits into one broad audio window while retaining the impact timestamp.
        left = bisect.bisect_left(times, peak_ms - 350)
        right = bisect.bisect_right(times, peak_ms + 350)
        nearby = times[left:right]
        anchor = min(nearby, key=lambda t: abs(t-peak_ms)) if nearby else peak_ms
        start_ms, end_ms = max(0.0, anchor-pre_roll_ms), anchor+post_roll_ms
        token = f"{int(round(peak_ms)):09d}"
        candidate_id = f"{source_id}_audio_{token}"
        candidate_dir = review_dir / 'candidates' / source_id / candidate_id
        candidate_dir.mkdir(parents=True, exist_ok=True)
        csv_path = candidate_dir / f"{candidate_id}.csv"
        left = bisect.bisect_left(times, start_ms)
        right = bisect.bisect_right(times, end_ms)
        write_csv(csv_path, score_rows(rows[left:right]))
        result.append({'candidate_id': candidate_id, 'source_id': source_id,
                       'source_name': source_name, 'source_video': str(source_video),
                       'source_candidate_index': len(result)+1, 'peak_timestamp_ms': anchor,
                       'audio_peak_ms': peak_ms, 'window_start_ms': start_ms,
                       'window_end_ms': end_ms, 'peak_score': float(peak['impact_score']),
                       'csv_rel_path': csv_path.relative_to(review_dir).as_posix(),
                       'has_pose_features': True, 'candidate_kind': 'pose_candidate'})
    return result


def apply_timeline_overlap_prelabels(
    candidates: Sequence[dict],
    labels: Dict[str, dict],
    ranges_by_source: Dict[str, List[dict]],
) -> Dict[str, dict]:
    updated = {key: dict(value) for key, value in labels.items()}
    for candidate in candidates:
        if candidate.get("candidate_kind") != "pose_candidate":
            continue
        candidate_id = candidate["candidate_id"]
        existing = updated.get(candidate_id) or {}
        # Human decisions (including "other" and "skip") are authoritative.
        if existing.get("labelSource") == "human_review":
            continue
        if existing.get("label") and existing.get("labelSource") not in {None, "", "timeline_overlap"}:
            continue
        source_ranges = ranges_by_source.get(candidate["source_id"], [])
        overlapped = any(
            overlap_ratio_of_first(
                candidate["window_start_ms"],
                candidate["window_end_ms"],
                item["start_ms"],
                item["end_ms"],
            )
            >= 0.5
            for item in source_ranges
        )
        if overlapped:
            updated[candidate_id] = {
                "label": POSITIVE_LABEL,
                "labelSource": "timeline_overlap",
                "reviewedByHuman": True,
            }
        elif existing.get("labelSource") == "timeline_overlap":
            updated.pop(candidate_id, None)
    return updated


def apply_timeline_complete_negatives(
    candidates: Sequence[dict],
    labels: Dict[str, dict],
    ranges_by_source: Dict[str, List[dict]],
    timeline_complete: Dict[str, bool],
) -> Dict[str, dict]:
    updated = {key: dict(value) for key, value in labels.items()}
    for candidate in candidates:
        source_id = candidate["source_id"]
        if not timeline_complete.get(source_id):
            continue
        candidate_id = candidate["candidate_id"]
        existing = updated.get(candidate_id) or {}
        if existing.get("label"):
            continue
        source_ranges = ranges_by_source.get(source_id, [])
        overlaps_swing = any(
            ranges_overlap(
                candidate["window_start_ms"],
                candidate["window_end_ms"],
                item["start_ms"],
                item["end_ms"],
            )
            for item in source_ranges
        )
        if not overlaps_swing:
            updated[candidate_id] = {
                "label": NEGATIVE_LABEL,
                "labelSource": "timeline_complete",
                "reviewedByHuman": True,
            }
    return updated


def materialize_timeline_candidates(
    *,
    review_dir: Path,
    ranges_by_source: Dict[str, List[dict]],
    sources: Sequence[dict],
) -> List[dict]:
    source_lookup = {item["source_id"]: item for item in sources}
    timeline_candidates: List[dict] = []
    for source_id, ranges in ranges_by_source.items():
        source = source_lookup.get(source_id)
        if not source:
            continue
        scored_path = review_dir / "scored" / f"{source_id}.features.csv"
        if not scored_path.exists():
            continue
        scored_rows = read_csv(scored_path)
        for idx, item in enumerate(ranges, start=1):
            start_ms = float(item["start_ms"])
            end_ms = float(item["end_ms"])
            if end_ms <= start_ms:
                continue
            candidate_id = item.get("candidate_id") or f"{source_id}_timeline_{idx:03d}"
            candidate_dir = review_dir / "candidates" / source_id / candidate_id
            candidate_dir.mkdir(parents=True, exist_ok=True)
            csv_path = candidate_dir / f"{candidate_id}.csv"
            clipped = slice_rows(scored_rows, start_ms, end_ms)
            write_csv(csv_path, clipped)
            timeline_candidates.append(
                {
                    "candidate_id": candidate_id,
                    "source_id": source_id,
                    "source_name": source.get("name") or source_id,
                    "source_video": source.get("path"),
                    "source_candidate_index": idx,
                    "peak_timestamp_ms": (start_ms + end_ms) / 2.0,
                    "window_start_ms": start_ms,
                    "window_end_ms": end_ms,
                    "peak_score": None,
                    "csv_rel_path": csv_path.relative_to(review_dir).as_posix(),
                    "has_pose_features": bool(clipped),
                    "candidate_kind": "timeline_swing",
                    "range_id": item.get("range_id"),
                }
            )
    return timeline_candidates


def _keep_priority(candidate: dict) -> Tuple[int, float]:
    kind_rank = 0 if candidate.get("candidate_kind") == "timeline_swing" else 1
    return (kind_rank, float(candidate["window_start_ms"]))


def dedup_training_windows(candidates: Sequence[dict]) -> List[dict]:
    kept: List[dict] = []
    ordered = sorted(candidates, key=_keep_priority)
    for candidate in ordered:
        duplicate = False
        for existing in kept:
            if existing["source_id"] != candidate["source_id"]:
                continue
            shorter = min(
                window_duration(existing["window_start_ms"], existing["window_end_ms"]),
                window_duration(candidate["window_start_ms"], candidate["window_end_ms"]),
            )
            if shorter <= 0:
                continue
            overlap = overlap_ms(
                existing["window_start_ms"],
                existing["window_end_ms"],
                candidate["window_start_ms"],
                candidate["window_end_ms"],
            )
            if overlap / shorter >= 0.7:
                duplicate = True
                break
        if not duplicate:
            kept.append(candidate)
    return kept


def load_candidate_rows(review_dir: Path, candidate: dict) -> List[dict]:
    rel_path = candidate.get("csv_rel_path")
    if not rel_path:
        return []
    csv_path = review_dir / rel_path
    if not csv_path.exists():
        return []
    with csv_path.open("r", encoding="utf-8", newline="") as handle:
        return list(csv.DictReader(handle))


def collect_training_samples(
    *,
    review_dir: Path,
    candidates: Sequence[dict],
    labels: Dict[str, dict],
) -> dict:
    usable: List[dict] = []
    for candidate in candidates:
        label_info = labels.get(candidate["candidate_id"]) or {}
        label = label_info.get("label")
        if label in {None, "", SKIP_LABEL}:
            continue
        if label == "not_complete":
            label = NEGATIVE_LABEL
        rows = load_candidate_rows(review_dir, candidate)
        if not rows:
            continue
        usable.append(
            {
                "candidate": candidate,
                "label": label,
                "rows": rows,
                "features": extract_window_features(rows),
            }
        )
    deduped_candidates = dedup_training_windows([item["candidate"] for item in usable])
    kept_ids = {item["candidate_id"] for item in deduped_candidates}
    samples = [item for item in usable if item["candidate"]["candidate_id"] in kept_ids]
    positives = sum(1 for item in samples if item["label"] == POSITIVE_LABEL)
    negatives = sum(1 for item in samples if item["label"] == NEGATIVE_LABEL)
    return {
        "samples": samples,
        "sample_count": len(samples),
        "positive_count": positives,
        "negative_count": negatives,
    }


def train_gate(sample_summary: dict, *, tf_python: Optional[Path], training_running: bool) -> dict:
    reasons: List[str] = []
    if training_running:
        reasons.append("已有训练任务在运行")
    if tf_python is None or not Path(tf_python).exists():
        reasons.append("缺少 TFLite 训练环境 .venv-tf")
    if sample_summary["sample_count"] < MIN_TRAIN_SAMPLES:
        reasons.append(
            f"可用样本 {sample_summary['sample_count']} / {MIN_TRAIN_SAMPLES}"
        )
    if sample_summary["positive_count"] < 1:
        reasons.append("还没有 swing 正样本")
    if sample_summary["negative_count"] < 1:
        reasons.append("还没有 other 负样本")
    return {
        "can_train": not reasons,
        "reasons": reasons,
    }


def backup_assets(assets_dir: Path, backup_dir: Path) -> None:
    backup_dir.mkdir(parents=True, exist_ok=True)
    for name in ASSET_FILES:
        source = assets_dir / name
        if not source.exists():
            raise FileNotFoundError(f"Missing asset to backup: {source}")
        shutil.copy2(source, backup_dir / name)


def write_back_assets(trained_dir: Path, assets_dir: Path, backup_dir: Path) -> None:
    assets_dir.mkdir(parents=True, exist_ok=True)
    try:
        for name in ASSET_FILES:
            source = trained_dir / name
            if not source.exists():
                raise FileNotFoundError(f"Trained file missing: {source}")
            shutil.copy2(source, assets_dir / name)
    except Exception:
        restore_assets(backup_dir, assets_dir)
        raise


def restore_assets(backup_dir: Path, assets_dir: Path) -> None:
    assets_dir.mkdir(parents=True, exist_ok=True)
    for name in ASSET_FILES:
        source = backup_dir / name
        if not source.exists():
            raise FileNotFoundError(f"Backup file missing: {source}")
        shutil.copy2(source, assets_dir / name)


def list_backups(backup_root: Path) -> List[dict]:
    if not backup_root.exists():
        return []
    backups = []
    for path in sorted(backup_root.iterdir(), reverse=True):
        if path.is_dir() and all((path / name).exists() for name in ASSET_FILES):
            backups.append({"id": path.name, "path": str(path)})
    return backups
