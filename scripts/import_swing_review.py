"""Import offline visual/audio scan candidates into Train Studio's review manifest."""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import tempfile
from pathlib import Path

from prepare_swing_review import read_csv, score_rows, write_csv
from train_studio_library import make_source_id


def atomic_json(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, indent=2, ensure_ascii=False)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def import_scan(scan_path: Path, review_dir: Path, pose_dir: Path) -> dict:
    scan = json.loads(scan_path.read_text(encoding="utf-8"))
    if not isinstance(scan.get("candidates"), list):
        raise ValueError("scan must contain a candidates array")
    manifest_path = review_dir / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    sources = {source["source_id"]: source for source in manifest.get("sources", [])}
    existing = {item["candidate_id"]: item for item in manifest.get("candidates", [])}
    scored_by_source: dict[str, list[dict]] = {}
    imported = 0
    updated = 0
    for item in scan["candidates"]:
        candidate_id = str(item.get("candidate_id", ""))
        source_id = str(item.get("source_id", ""))
        if not re.fullmatch(r"[A-Za-z0-9_.-]{1,180}", candidate_id) or candidate_id in {".", ".."}:
            raise ValueError(f"unsafe candidate_id: {candidate_id!r}")
        source = sources.get(source_id)
        if not candidate_id or not source:
            raise ValueError(f"unknown or missing candidate/source id: {candidate_id!r}/{source_id!r}")
        video = Path(str(item.get("source_video", ""))).expanduser().resolve()
        recorded = Path(str(source.get("path", ""))).expanduser().resolve()
        if video != recorded or make_source_id(video) != source_id:
            raise ValueError(f"source_id does not match source video: {source_id}")
        origin = item.get("review_origin")
        if origin not in {"audio", "visual"}:
            raise ValueError(f"unsupported review_origin for {candidate_id}: {origin!r}")
        if candidate_id in existing:
            if existing[candidate_id].get("source_id") != source_id:
                raise ValueError(f"candidate_id belongs to another source: {candidate_id}")
            existing[candidate_id]["rgb_score"] = item.get("rgb_score")
            existing[candidate_id]["review_origin"] = origin
            updated += 1
            continue
        if origin != "visual":
            raise ValueError(f"new audio candidate must already exist: {candidate_id}")
        start = float(item["window_start_ms"])
        end = float(item["window_end_ms"])
        peak = float(item["peak_timestamp_ms"])
        if start < 0 or end <= start or not start <= peak <= end:
            raise ValueError(f"invalid window for {candidate_id}")
        features_path = pose_dir / f"{source_id}.features.csv"
        if source_id not in scored_by_source:
            scored_by_source[source_id] = score_rows(read_csv(features_path))
        scored = scored_by_source[source_id]
        window_rows = [row for row in scored if start <= float(row["timestamp_ms"]) <= end]
        candidate_dir = review_dir / "candidates" / source_id / candidate_id
        candidate_dir.mkdir(parents=True, exist_ok=True)
        csv_path = candidate_dir / f"{candidate_id}.csv"
        write_csv(csv_path, window_rows)
        candidate = {
            **item,
            "candidate_id": candidate_id,
            "source_id": source_id,
            "source_video": str(recorded),
            "source_name": item.get("source_name") or source.get("name") or source_id,
            "candidate_kind": "pose_candidate",
            "has_pose_features": bool(window_rows),
            "csv_rel_path": csv_path.relative_to(review_dir).as_posix(),
        }
        existing[candidate_id] = candidate
        imported += 1
    manifest["candidates"] = list(existing.values())
    manifest["candidate_count"] = len(manifest["candidates"])
    backup = manifest_path.with_name("manifest.json.pre_import.bak")
    if not backup.exists():
        shutil.copy2(manifest_path, backup)
    atomic_json(manifest_path, manifest)
    return {"imported": imported, "updated": updated, "candidate_count": manifest["candidate_count"]}


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--scan", type=Path, required=True)
    parser.add_argument("--review-dir", type=Path, default=Path("artifacts/review/train_studio"))
    parser.add_argument("--pose-dir", type=Path, default=Path("artifacts/pose"))
    args = parser.parse_args()
    print(json.dumps(import_scan(args.scan, args.review_dir, args.pose_dir), indent=2))


if __name__ == "__main__":
    main()
