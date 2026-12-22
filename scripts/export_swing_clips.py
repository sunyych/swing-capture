#!/usr/bin/env python3
"""Export scan windows as individually reviewable, resumable MP4 clips."""
from __future__ import annotations

import argparse
import csv
import json
import re
import subprocess
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any

FIELDS = [
    "candidate_id", "source_video", "window_start_ms", "window_end_ms",
    "rgb_score", "output", "elapsed_seconds", "status", "error",
]
CANDIDATE_ID = re.compile(r"[A-Za-z0-9_-]{1,180}\Z")


def safe_candidate_id(value: Any) -> str:
    """Return a candidate ID safe for a single filename component."""
    candidate_id = str(value or "")
    if not CANDIDATE_ID.fullmatch(candidate_id):
        raise ValueError(f"unsafe candidate_id: {candidate_id!r}")
    return candidate_id


def load_candidates(path: Path, source_id: str | None = None,
                    audio_only: bool = False) -> list[dict[str, Any]]:
    obj = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(obj, dict):
        rows = obj.get("candidates")
        if rows is None:
            rows = obj.get("manifest", {}).get("candidates", [])
    else:
        rows = obj
    result = []
    for candidate in rows:
        if source_id and candidate.get("source_id") != source_id:
            continue
        if audio_only and candidate.get("audio_peak_ms") is None:
            continue
        if (not candidate.get("source_video") or
                candidate.get("window_start_ms") is None or
                candidate.get("window_end_ms") is None):
            continue
        safe_candidate_id(candidate.get("candidate_id"))
        result.append(candidate)
    return result


def probe(path: Path) -> dict[str, Any]:
    result = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries",
         "format=duration:stream=codec_type", "-of", "json", str(path)],
        capture_output=True, text=True, check=True,
    )
    data = json.loads(result.stdout)
    streams = data.get("streams", [])
    return {
        "duration": float(data.get("format", {}).get("duration", 0)),
        "video": any(s.get("codec_type") == "video" for s in streams),
        "audio": any(s.get("codec_type") == "audio" for s in streams),
    }


def valid_clip(path: Path, candidate: dict[str, Any]) -> bool:
    try:
        info = probe(path)
        expected = (float(candidate["window_end_ms"]) -
                    float(candidate["window_start_ms"])) / 1000
        source_has_audio = probe(Path(candidate["source_video"]))["audio"]
        return (info["video"] and expected > 0 and
                abs(info["duration"] - expected) <= max(1.0, expected * .12) and
                (not source_has_audio or info["audio"]))
    except (OSError, ValueError, KeyError, subprocess.SubprocessError, json.JSONDecodeError):
        return False


def encode(candidate: dict[str, Any], output: Path) -> dict[str, Any]:
    started = time.perf_counter()
    start_ms = float(candidate["window_start_ms"])
    duration = (float(candidate["window_end_ms"]) - start_ms) / 1000
    if duration <= 0:
        raise ValueError("invalid clip duration")
    source = Path(candidate["source_video"])
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(prefix=output.stem + ".", suffix=".mp4",
                                     dir=output.parent, delete=False) as handle:
        temp = Path(handle.name)
    try:
        command = [
            "ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-ss",
            f"{start_ms / 1000:.6f}", "-i", str(source), "-t", f"{duration:.6f}",
            "-map", "0:v:0", "-map", "0:a?", "-vf",
            "scale=540:960:force_original_aspect_ratio=decrease,pad=540:960:(ow-iw)/2:(oh-ih)/2",
            "-pix_fmt", "yuv420p",
        ]
        try:
            subprocess.run(command + ["-c:v", "h264_nvenc", "-preset", "p2",
                "-cq", "23", "-c:a", "aac", "-b:a", "128k", "-movflags",
                "+faststart", str(temp)], check=True, capture_output=True)
        except (subprocess.CalledProcessError, FileNotFoundError):
            subprocess.run(command + ["-c:v", "libx264", "-preset", "veryfast",
                "-crf", "23", "-c:a", "aac", "-b:a", "128k", "-movflags",
                "+faststart", str(temp)], check=True, capture_output=True)
        if not valid_clip(temp, candidate):
            raise ValueError("ffprobe clip validation failed")
        if output.exists():
            raise FileExistsError(f"refusing to overwrite {output}")
        temp.replace(output)
        return result_row(candidate, output, time.perf_counter() - started)
    finally:
        temp.unlink(missing_ok=True)


def result_row(candidate: dict[str, Any], output: Path,
               elapsed: float = 0, status: str = "ok", error: str = "") -> dict[str, Any]:
    return {
        "candidate_id": candidate.get("candidate_id", ""),
        "source_video": candidate.get("source_video", ""),
        "window_start_ms": candidate.get("window_start_ms", ""),
        "window_end_ms": candidate.get("window_end_ms", ""),
        "rgb_score": candidate.get("rgb_score", ""), "output": str(output),
        "elapsed_seconds": round(elapsed, 3), "status": status, "error": error,
    }


def write_index(path: Path, rows: list[dict[str, Any]]) -> None:
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=FIELDS)
        writer.writeheader()
        writer.writerows(sorted(rows, key=lambda row: float(row.get("window_start_ms") or 0)))


def main() -> int:
    parser = argparse.ArgumentParser()
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--scan", type=Path)
    source.add_argument("--audio-manifest", type=Path)
    parser.add_argument("--source-id")
    parser.add_argument("--out-dir", type=Path, required=True)
    parser.add_argument("--workers", type=int, default=4)
    args = parser.parse_args()
    if args.workers < 1:
        parser.error("--workers must be at least 1")
    if args.audio_manifest and not args.source_id:
        parser.error("--audio-manifest requires --source-id")

    started = time.perf_counter()
    candidates = load_candidates(args.scan or args.audio_manifest,
                                 args.source_id, args.audio_manifest is not None)
    args.out_dir.mkdir(parents=True, exist_ok=True)
    index = args.out_dir / "index.csv"
    old_rows: dict[str, dict[str, Any]] = {}
    if index.exists():
        with index.open(newline="", encoding="utf-8") as handle:
            old_rows = {row["candidate_id"]: row for row in csv.DictReader(handle)
                        if row.get("candidate_id")}

    todo = []
    rows = []
    for candidate in candidates:
        cid = safe_candidate_id(candidate.get("candidate_id"))
        target = args.out_dir / f"{cid}.mp4"
        old = old_rows.get(cid)
        matching = (old and old.get("status") == "ok" and
                    Path(old.get("output", "")).resolve() == target.resolve() and
                    str(old.get("source_video")) == str(candidate.get("source_video")) and
                    str(old.get("window_start_ms")) == str(candidate.get("window_start_ms")) and
                    str(old.get("window_end_ms")) == str(candidate.get("window_end_ms")))
        if matching and target.is_file() and valid_clip(target, candidate):
            rows.append(old)
        elif target.exists():
            rows.append(result_row(candidate, target, status="error",
                                   error="existing output is not indexed and validated; refusing overwrite"))
        else:
            todo.append((candidate, target))

    total = len(todo)
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        futures = {pool.submit(encode, candidate, target): (candidate, target)
                   for candidate, target in todo}
        for number, future in enumerate(as_completed(futures), 1):
            candidate, target = futures[future]
            try:
                rows.append(future.result())
            except Exception as error:
                rows.append(result_row(candidate, target, status="error", error=str(error)))
            if number % 25 == 0 or number == total:
                print(f"processed {number}/{total}", flush=True)
            write_index(index, rows)
    write_index(index, rows)
    elapsed = time.perf_counter() - started
    errors = sum(row.get("status") != "ok" for row in rows)
    print(f"exported {len(rows) - errors}/{len(candidates)} clips in {elapsed:.1f}s; index={index}")
    return 1 if errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
