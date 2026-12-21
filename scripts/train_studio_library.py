#!/usr/bin/env python3
"""Video library helpers for the SwingCapture desktop train studio."""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Iterable, List, Optional


DEFAULT_VIDEO_DIR = Path(r"D:\Photos\Swing-Capture")
HEAD_TAIL_BYTES = 1024 * 1024


def slugify(value: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", value).strip("._-")
    return cleaned or "video"


def make_source_id(path: Path) -> str:
    resolved = str(path.expanduser().resolve())
    digest = hashlib.sha1(resolved.encode("utf-8")).hexdigest()[:10]
    return f"{slugify(path.stem)[:40]}_{digest}"


def scan_mp4s(folder: Path) -> List[Path]:
    folder = folder.expanduser()
    if not folder.exists() or not folder.is_dir():
        return []
    videos = [
        path
        for path in folder.iterdir()
        if path.is_file() and path.suffix.lower() == ".mp4"
    ]
    return sorted(videos, key=lambda item: item.name.lower())


def file_fingerprint(path: Path) -> dict:
    path = path.expanduser().resolve()
    stat = path.stat()
    hasher = hashlib.sha256()
    size = stat.st_size
    with path.open("rb") as handle:
        head = handle.read(HEAD_TAIL_BYTES)
        hasher.update(head)
        if size > HEAD_TAIL_BYTES:
            handle.seek(max(0, size - HEAD_TAIL_BYTES))
            hasher.update(handle.read(HEAD_TAIL_BYTES))
    return {
        "path": str(path),
        "size": size,
        "mtime": stat.st_mtime,
        "content_key": f"{size}:{hasher.hexdigest()}",
    }


def mark_duplicates(entries: List[dict]) -> List[dict]:
    first_by_key: dict[str, str] = {}
    marked: List[dict] = []
    for entry in entries:
        item = dict(entry)
        key = item.get("content_key")
        source_id = item["source_id"]
        if key and key in first_by_key:
            item["duplicate_of"] = first_by_key[key]
            item["is_duplicate"] = True
        else:
            if key:
                first_by_key[key] = source_id
            item["duplicate_of"] = None
            item["is_duplicate"] = False
        marked.append(item)
    return marked


def build_library_entries(paths: Iterable[Path]) -> List[dict]:
    entries: List[dict] = []
    seen: set[str] = set()
    for raw_path in paths:
        path = Path(raw_path).expanduser()
        try:
            resolved = path.resolve()
        except OSError:
            resolved = path
        key = str(resolved).lower()
        if key in seen:
            continue
        seen.add(key)
        entry = {
            "source_id": make_source_id(resolved),
            "path": str(resolved),
            "name": resolved.name,
            "exists": resolved.exists(),
        }
        if resolved.exists() and resolved.is_file():
            fingerprint = file_fingerprint(resolved)
            entry.update(fingerprint)
        else:
            entry.update(
                {
                    "size": None,
                    "mtime": None,
                    "content_key": None,
                    "error": f"Video not found: {resolved}",
                }
            )
        entries.append(entry)
    return mark_duplicates(entries)


def load_json(path: Path, default):
    if not path.exists():
        return default
    return json.loads(path.read_text(encoding="utf-8"))


def save_json(path: Path, payload) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_suffix(path.suffix + ".tmp")
    tmp_path.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
    tmp_path.replace(path)


def pose_outputs_ready(pose_dir: Path, source_id: str) -> bool:
    json_path = pose_dir / f"{source_id}.pose.json"
    csv_path = pose_dir / f"{source_id}.features.csv"
    if not (json_path.exists() and csv_path.exists() and csv_path.stat().st_size > 0):
        return False
    try:
        with json_path.open("r", encoding="utf-8") as handle:
            head = handle.read(4096)
    except OSError:
        return False
    return '"rotation_applied": true' in head


def fingerprint_matches(stored: Optional[dict], current: dict) -> bool:
    if not stored:
        return False
    return (
        stored.get("path") == current.get("path")
        and stored.get("size") == current.get("size")
        and stored.get("mtime") == current.get("mtime")
    )
