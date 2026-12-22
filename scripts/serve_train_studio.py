#!/usr/bin/env python3
"""Local Flask server for the SwingCapture desktop train studio."""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import threading
import time
import uuid
from collections import deque
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional

from train_studio_library import (
    DEFAULT_VIDEO_DIR,
    build_library_entries,
    fingerprint_matches,
    load_json,
    make_source_id,
    pose_outputs_ready,
    save_json,
    scan_mp4s,
)
from train_studio_samples import (
    NEGATIVE_LABEL,
    POSITIVE_LABEL,
    apply_timeline_complete_negatives,
    apply_timeline_overlap_prelabels,
    backup_assets,
    build_pose_candidates,
    build_audio_candidates,
    collect_training_samples,
    list_backups,
    materialize_timeline_candidates,
    restore_assets,
    train_gate,
    write_back_assets,
)


PROGRESS_RE = re.compile(r"\((\d+(?:\.\d+)?)%\)")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Serve the SwingCapture train studio.")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--video-dir", type=Path, default=DEFAULT_VIDEO_DIR)
    parser.add_argument("--pose-python", type=Path)
    parser.add_argument("--tf-python", type=Path)
    return parser.parse_args()


class TrainStudio:
    def __init__(
        self,
        *,
        project_root: Path,
        video_dir: Path,
        pose_python: Optional[Path],
        tf_python: Optional[Path],
    ) -> None:
        self.project_root = project_root
        self.video_dir = video_dir.expanduser()
        self.pose_python = pose_python
        self.tf_python = tf_python
        self.pose_dir = project_root / "artifacts" / "pose"
        self.review_dir = project_root / "artifacts" / "review" / "train_studio"
        self.assets_dir = project_root / "assets" / "models"
        self.train_root = project_root / "artifacts" / "models" / "swing_tflite"
        self.backup_root = project_root / "artifacts" / "models" / "backup"
        self.library_path = self.review_dir / "library.json"
        self.labels_path = self.review_dir / "labels.json"
        self.ranges_path = self.review_dir / "ranges.json"
        self.manifest_path = self.review_dir / "manifest.json"
        self.lock = threading.RLock()
        self.extract_thread: Optional[threading.Thread] = None
        self.extract_stop = threading.Event()
        self.current_extract: Optional[dict] = None
        self.train_job: Optional[dict] = None
        self.pose_dir.mkdir(parents=True, exist_ok=True)
        self.review_dir.mkdir(parents=True, exist_ok=True)
        self.refresh_library()
        self.start_extract_worker()

    def refresh_library(self) -> dict:
        with self.lock:
            stored = load_json(self.library_path, {"imported": [], "videos": {}})
            imported = [Path(item) for item in stored.get("imported", [])]
            scanned = scan_mp4s(self.video_dir)
            entries = build_library_entries([*scanned, *imported])
            videos_meta = stored.get("videos", {})
            labels = load_json(self.labels_path, {})
            ranges = load_json(self.ranges_path, {"ranges": {}, "timeline_complete": {}})
            manifest = load_json(self.manifest_path, {"sources": [], "candidates": []})
            candidates_by_source: Dict[str, List[dict]] = {}
            for candidate in manifest.get("candidates", []):
                candidates_by_source.setdefault(candidate["source_id"], []).append(candidate)

            videos = []
            for entry in entries:
                source_id = entry["source_id"]
                meta = videos_meta.get(source_id, {})
                status = "pending"
                error = entry.get("error")
                progress = 0
                if not entry.get("exists"):
                    status = "failed"
                    error = error or "视频文件不存在"
                elif entry.get("is_duplicate") and not meta.get("include_duplicate"):
                    status = "duplicate"
                elif self.current_extract and self.current_extract.get("source_id") == source_id:
                    status = "extracting"
                    progress = int(self.current_extract.get("progress") or 0)
                elif meta.get("status") == "failed":
                    status = "failed"
                    error = meta.get("error")
                elif pose_outputs_ready(self.pose_dir, source_id) and (
                    not meta.get("fingerprint") or fingerprint_matches(meta.get("fingerprint"), entry)
                ):
                    status = "ready"
                    progress = 100
                    videos_meta[source_id] = {
                        **meta,
                        "status": "ready",
                        "fingerprint": {
                            "path": entry.get("path"),
                            "size": entry.get("size"),
                            "mtime": entry.get("mtime"),
                        },
                    }
                    if source_id not in candidates_by_source:
                        self._build_candidates_locked(entry)
                        manifest = load_json(self.manifest_path, {"sources": [], "candidates": []})
                        candidates_by_source = {}
                        for candidate in manifest.get("candidates", []):
                            candidates_by_source.setdefault(candidate["source_id"], []).append(candidate)
                source_candidates = [
                    item
                    for item in candidates_by_source.get(source_id, [])
                    if item.get("candidate_kind") == "pose_candidate"
                ]
                labeled = sum(
                    1
                    for item in source_candidates
                    if (labels.get(item["candidate_id"]) or {}).get("label")
                )
                videos.append(
                    {
                        **entry,
                        "status": status,
                        "progress": progress,
                        "error": error,
                        "candidate_count": len(source_candidates),
                        "labeled_count": labeled,
                        "range_count": len(ranges.get("ranges", {}).get(source_id, [])),
                        "timeline_complete": bool(
                            ranges.get("timeline_complete", {}).get(source_id)
                        ),
                    }
                )
            payload = {
                "video_dir": str(self.video_dir),
                "video_dir_exists": self.video_dir.exists(),
                "imported": [str(path) for path in imported],
                "videos_meta": videos_meta,
                "videos": videos,
            }
            save_json(
                self.library_path,
                {
                    "imported": payload["imported"],
                    "videos": videos_meta,
                    "video_dir": payload["video_dir"],
                },
            )
            self._library_cache = payload
            return payload

    def snapshot(self) -> dict:
        with self.lock:
            library = self.refresh_library()
            labels = self._effective_labels_locked()
            ranges = load_json(self.ranges_path, {"ranges": {}, "timeline_complete": {}})
            manifest = self._training_manifest_locked(labels, ranges)
            sample_summary = collect_training_samples(
                review_dir=self.review_dir,
                candidates=manifest["candidates"],
                labels=labels,
            )
            training_running = bool(
                self.train_job and self.train_job.get("status") in {"queued", "running"}
            )
            gate = train_gate(
                sample_summary,
                tf_python=self.tf_python,
                training_running=training_running,
            )
            return {
                "library": library,
                "labels": labels,
                "ranges": ranges.get("ranges", {}),
                "timeline_complete": ranges.get("timeline_complete", {}),
                "manifest": manifest,
                "samples": {
                    "sample_count": sample_summary["sample_count"],
                    "positive_count": sample_summary["positive_count"],
                    "negative_count": sample_summary["negative_count"],
                },
                "train_gate": gate,
                "extract": self.current_extract,
                "train_job": self._serialize_train_job(),
                "backups": list_backups(self.backup_root),
                "positive_label": POSITIVE_LABEL,
                "negative_label": NEGATIVE_LABEL,
            }

    def import_paths(self, paths: List[str]) -> dict:
        with self.lock:
            stored = load_json(self.library_path, {"imported": [], "videos": {}})
            imported = list(stored.get("imported", []))
            for raw in paths:
                path = str(Path(raw).expanduser().resolve())
                if path not in imported:
                    imported.append(path)
            stored["imported"] = imported
            save_json(self.library_path, stored)
        return self.snapshot()

    def pick_and_import(self) -> dict:
        try:
            import tkinter as tk
            from tkinter import filedialog
        except Exception as exc:  # noqa: BLE001
            raise RuntimeError(f"无法打开文件选择框: {exc}") from exc
        root = tk.Tk()
        root.withdraw()
        root.attributes("-topmost", True)
        selected = filedialog.askopenfilenames(
            title="选择要导入的 MP4 视频",
            filetypes=[("MP4 video", "*.mp4"), ("All files", "*.*")],
        )
        root.destroy()
        return self.import_paths(list(selected))

    def retry_video(self, source_id: str) -> dict:
        with self.lock:
            stored = load_json(self.library_path, {"imported": [], "videos": {}})
            meta = stored.setdefault("videos", {}).setdefault(source_id, {})
            meta["status"] = "pending"
            meta.pop("error", None)
            save_json(self.library_path, stored)
        return self.snapshot()

    def include_duplicate(self, source_id: str) -> dict:
        with self.lock:
            stored = load_json(self.library_path, {"imported": [], "videos": {}})
            meta = stored.setdefault("videos", {}).setdefault(source_id, {})
            meta["include_duplicate"] = True
            meta["status"] = "pending"
            save_json(self.library_path, stored)
        return self.snapshot()

    def save_label(self, candidate_id: str, label: str) -> dict:
        if label not in {POSITIVE_LABEL, NEGATIVE_LABEL, "not_complete", "skip", ""}:
            raise ValueError(f"Unsupported label: {label}")
        with self.lock:
            labels = load_json(self.labels_path, {})
            if not label:
                labels.pop(candidate_id, None)
            else:
                labels[candidate_id] = {
                    "label": label,
                    "labelSource": "human_review",
                    "reviewedByHuman": True,
                    "updated_at": datetime.now().isoformat(timespec="seconds"),
                }
            save_json(self.labels_path, labels)
        return self.snapshot()

    def save_range(self, source_id: str, start_ms: float, end_ms: float) -> dict:
        if end_ms <= start_ms:
            raise ValueError("swing 结束时间必须晚于开始时间")
        with self.lock:
            payload = load_json(self.ranges_path, {"ranges": {}, "timeline_complete": {}})
            ranges = payload.setdefault("ranges", {}).setdefault(source_id, [])
            ranges.append(
                {
                    "range_id": uuid.uuid4().hex[:10],
                    "start_ms": float(start_ms),
                    "end_ms": float(end_ms),
                }
            )
            save_json(self.ranges_path, payload)
            labels = load_json(self.labels_path, {})
            manifest = load_json(self.manifest_path, {"candidates": []})
            labels = apply_timeline_overlap_prelabels(
                manifest.get("candidates", []),
                labels,
                payload.get("ranges", {}),
            )
            save_json(self.labels_path, labels)
        return self.snapshot()

    def delete_range(self, source_id: str, range_id: str) -> dict:
        with self.lock:
            payload = load_json(self.ranges_path, {"ranges": {}, "timeline_complete": {}})
            ranges = payload.setdefault("ranges", {}).setdefault(source_id, [])
            payload["ranges"][source_id] = [
                item for item in ranges if item.get("range_id") != range_id
            ]
            save_json(self.ranges_path, payload)
            labels = load_json(self.labels_path, {})
            manifest = load_json(self.manifest_path, {"candidates": []})
            labels = apply_timeline_overlap_prelabels(
                manifest.get("candidates", []),
                labels,
                payload.get("ranges", {}),
            )
            save_json(self.labels_path, labels)
        return self.snapshot()

    def set_timeline_complete(self, source_id: str, complete: bool) -> dict:
        with self.lock:
            payload = load_json(self.ranges_path, {"ranges": {}, "timeline_complete": {}})
            payload.setdefault("timeline_complete", {})[source_id] = bool(complete)
            save_json(self.ranges_path, payload)
            labels = self._effective_labels_locked()
            save_json(self.labels_path, labels)
        return self.snapshot()

    def video_path_for(self, source_id: str) -> Path:
        library = self.refresh_library()
        for video in library["videos"]:
            if video["source_id"] == source_id:
                path = Path(video["path"])
                if not path.exists():
                    raise FileNotFoundError(path)
                return path
        raise FileNotFoundError(source_id)

    def pose_payload_for(self, source_id: str) -> dict:
        path = self.pose_dir / f"{source_id}.pose.json"
        if not path.exists():
            raise FileNotFoundError(path)
        return json.loads(path.read_text(encoding="utf-8"))

    def start_train(self) -> dict:
        snapshot = self.snapshot()
        if not snapshot["train_gate"]["can_train"]:
            raise RuntimeError("；".join(snapshot["train_gate"]["reasons"]))
        with self.lock:
            if self.train_job and self.train_job.get("status") in {"queued", "running"}:
                return self._serialize_train_job()
            timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
            out_dir = self.train_root / timestamp
            job = {
                "id": f"train_{timestamp}",
                "status": "queued",
                "progress": 0,
                "message": "排队中",
                "error": None,
                "out_dir": str(out_dir),
                "logs": deque(maxlen=400),
                "report": None,
            }
            self.train_job = job
        thread = threading.Thread(target=self._run_train_job, args=(job,), daemon=True)
        thread.start()
        return self._serialize_train_job()

    def restore_backup(self, backup_id: str) -> dict:
        backup_dir = self.backup_root / backup_id
        restore_assets(backup_dir, self.assets_dir)
        return self.snapshot()

    def start_extract_worker(self) -> None:
        if self.extract_thread and self.extract_thread.is_alive():
            return
        self.extract_thread = threading.Thread(target=self._extract_loop, daemon=True)
        self.extract_thread.start()

    def _extract_loop(self) -> None:
        while not self.extract_stop.is_set():
            job = self._next_extract_job()
            if job is None:
                time.sleep(0.6)
                continue
            self._run_extract_job(job)

    def _next_extract_job(self) -> Optional[dict]:
        library = self.refresh_library()
        pending = [video for video in library["videos"] if video["status"] == "pending"]
        pending.sort(key=lambda item: item.get("size") or 0)
        return pending[0] if pending else None

    def _run_extract_job(self, video: dict) -> None:
        source_id = video["source_id"]
        source_path = Path(video["path"])
        with self.lock:
            self.current_extract = {
                "source_id": source_id,
                "name": video["name"],
                "progress": 1,
                "message": "开始提取骨架",
            }
        python_exe = self._pose_python()
        extract_script = self.project_root / "scripts" / "extract_pose_from_video.py"
        tmp_dir = self.pose_dir / "_tmp" / source_id
        tmp_dir.mkdir(parents=True, exist_ok=True)
        command = [
            str(python_exe),
            str(extract_script),
            str(source_path),
            "--out-dir",
            str(tmp_dir),
        ]
        try:
            process = subprocess.Popen(
                command,
                cwd=self.project_root,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                bufsize=1,
            )
            assert process.stdout is not None
            for line in process.stdout:
                match = PROGRESS_RE.search(line)
                if match:
                    with self.lock:
                        if self.current_extract:
                            self.current_extract["progress"] = int(float(match.group(1)))
                            self.current_extract["message"] = line.strip()
            return_code = process.wait()
            if return_code != 0:
                raise RuntimeError(f"骨架提取失败，退出码 {return_code}")
            produced_json = tmp_dir / f"{source_path.stem}.pose.json"
            produced_csv = tmp_dir / f"{source_path.stem}.features.csv"
            if not produced_json.exists() or not produced_csv.exists():
                raise RuntimeError("骨架提取没有生成 pose.json / features.csv")
            target_json = self.pose_dir / f"{source_id}.pose.json"
            target_csv = self.pose_dir / f"{source_id}.features.csv"
            produced_json.replace(target_json)
            produced_csv.replace(target_csv)
            with self.lock:
                stored = load_json(self.library_path, {"imported": [], "videos": {}})
                stored.setdefault("videos", {})[source_id] = {
                    "status": "ready",
                    "fingerprint": {
                        "path": video["path"],
                        "size": video.get("size"),
                        "mtime": video.get("mtime"),
                    },
                }
                save_json(self.library_path, stored)
                self._build_candidates_locked(video)
        except Exception as exc:  # noqa: BLE001
            with self.lock:
                stored = load_json(self.library_path, {"imported": [], "videos": {}})
                stored.setdefault("videos", {})[source_id] = {
                    "status": "failed",
                    "error": str(exc),
                    "fingerprint": {
                        "path": video.get("path"),
                        "size": video.get("size"),
                        "mtime": video.get("mtime"),
                    },
                }
                save_json(self.library_path, stored)
        finally:
            with self.lock:
                self.current_extract = None

    def _build_candidates_locked(self, video: dict) -> None:
        source_id = video["source_id"]
        features_csv = self.pose_dir / f"{source_id}.features.csv"
        candidates = build_pose_candidates(
            review_dir=self.review_dir,
            source_id=source_id,
            source_name=video["name"],
            source_video=Path(video["path"]),
            features_csv=features_csv,
            max_candidates=None,
        )
        audio_candidates = build_audio_candidates(
            review_dir=self.review_dir, source_id=source_id, source_name=video["name"],
            source_video=Path(video["path"]), features_csv=features_csv,
        )
        manifest = load_json(
            self.manifest_path,
            {
                "task_name": "Swing Train Studio",
                "positive_label": POSITIVE_LABEL,
                "negative_label": NEGATIVE_LABEL,
                "sources": [],
                "candidates": [],
            },
        )
        sources = [item for item in manifest.get("sources", []) if item.get("source_id") != source_id]
        sources.append(
            {
                "source_id": source_id,
                "name": video["name"],
                "path": video["path"],
            }
        )
        kept = [
            item
            for item in manifest.get("candidates", [])
            if item.get("source_id") != source_id or item.get("candidate_kind") == "timeline_swing"
        ]
        kept.extend(candidates)
        kept.extend(audio_candidates)
        manifest["sources"] = sources
        manifest["candidates"] = [
            item for item in kept if item.get("candidate_kind") != "timeline_swing"
        ]
        manifest["candidate_count"] = len(manifest["candidates"])
        manifest["source_count"] = len(sources)
        save_json(self.manifest_path, manifest)

    def scan_audio(self, source_id: str) -> dict:
        with self.lock:
            manifest = load_json(self.manifest_path, {"sources": [], "candidates": []})
            source = next((s for s in manifest.get("sources", []) if s.get("source_id") == source_id), None)
            if not source or not Path(source.get("path", "")).is_file():
                raise ValueError("Source video is not ready")
            source = dict(source)
        # ffmpeg can take minutes on long recordings; do not block studio state/label operations.
        generated = build_audio_candidates(review_dir=self.review_dir, source_id=source_id,
            source_name=source.get("name", source_id), source_video=Path(source["path"]),
            features_csv=self.pose_dir / f"{source_id}.features.csv")
        with self.lock:
            manifest = load_json(self.manifest_path, {"sources": [], "candidates": []})
            old = [c for c in manifest.get("candidates", []) if c.get("source_id") == source_id and c.get("audio_peak_ms") is not None]
            labels = load_json(self.labels_path, {})
            annotated = [c for c in old if (labels.get(c["candidate_id"]) or {}).get("label")]
            # Empty scans do not erase prior review work; successful scans replace unreviewed hits.
            if generated:
                kept_audio = list(annotated)
                for candidate in generated:
                    prior = next((saved for saved in old if saved.get("candidate_id") == candidate.get("candidate_id")), None)
                    if prior is None:
                        prior = next((saved for saved in old
                                      if abs(float(candidate["audio_peak_ms"]) - float(saved["audio_peak_ms"])) < 1.0), None)
                    if prior:
                        for key in ("rgb_score", "review_origin"):
                            if key in prior:
                                candidate[key] = prior[key]
                    if any(abs(float(candidate["audio_peak_ms"]) - float(saved["audio_peak_ms"])) < 4400
                           for saved in kept_audio):
                        continue
                    kept_audio.append(candidate)
                old_ids = {c["candidate_id"] for c in old}
                manifest["candidates"] = [c for c in manifest.get("candidates", []) if c.get("candidate_id") not in old_ids] + kept_audio
            manifest["candidate_count"] = len(manifest["candidates"])
            save_json(self.manifest_path, manifest)
        return self.snapshot()

    def _effective_labels_locked(self) -> dict:
        labels = load_json(self.labels_path, {})
        ranges = load_json(self.ranges_path, {"ranges": {}, "timeline_complete": {}})
        manifest = load_json(self.manifest_path, {"candidates": []})
        labels = apply_timeline_overlap_prelabels(
            manifest.get("candidates", []),
            labels,
            ranges.get("ranges", {}),
        )
        labels = apply_timeline_complete_negatives(
            manifest.get("candidates", []),
            labels,
            ranges.get("ranges", {}),
            ranges.get("timeline_complete", {}),
        )
        return labels

    def _training_manifest_locked(self, labels: dict, ranges: dict) -> dict:
        manifest = load_json(
            self.manifest_path,
            {
                "task_name": "Swing Train Studio",
                "positive_label": POSITIVE_LABEL,
                "negative_label": NEGATIVE_LABEL,
                "sources": [],
                "candidates": [],
            },
        )
        pose_candidates = [
            item
            for item in manifest.get("candidates", [])
            if item.get("candidate_kind") != "timeline_swing"
        ]
        timeline_candidates = materialize_timeline_candidates(
            review_dir=self.review_dir,
            ranges_by_source=ranges.get("ranges", {}),
            sources=manifest.get("sources", []),
        )
        for item in timeline_candidates:
            labels[item["candidate_id"]] = {
                "label": POSITIVE_LABEL,
                "labelSource": "timeline_range",
                "reviewedByHuman": True,
            }
        training_manifest = dict(manifest)
        training_manifest["candidates"] = [*pose_candidates, *timeline_candidates]
        training_manifest["candidate_count"] = len(training_manifest["candidates"])
        save_json(self.review_dir / "train_manifest.json", training_manifest)
        export_labels = {
            candidate_id: {**info, "label": NEGATIVE_LABEL}
            if info.get("label") == "not_complete" else info
            for candidate_id, info in labels.items()
        }
        save_json(self.review_dir / "train_labels.json", export_labels)
        return training_manifest

    def _run_train_job(self, job: dict) -> None:
        job["status"] = "running"
        job["progress"] = 5
        job["message"] = "正在准备训练样本"
        out_dir = Path(job["out_dir"])
        out_dir.mkdir(parents=True, exist_ok=True)
        try:
            snapshot = self.snapshot()
            if not snapshot["train_gate"]["can_train"] and snapshot["train_gate"]["reasons"] != ["已有训练任务在运行"]:
                # The current job itself makes the gate say a job is running.
                reasons = [
                    reason
                    for reason in snapshot["train_gate"]["reasons"]
                    if reason != "已有训练任务在运行"
                ]
                if reasons:
                    raise RuntimeError("；".join(reasons))
            tf_python = self._tf_python()
            command = [
                str(tf_python),
                str(self.project_root / "scripts" / "train_swing_tflite_classifier.py"),
                "--review-dir",
                str(self.review_dir),
                "--labels-json",
                str(self.review_dir / "train_labels.json"),
                "--manifest",
                str(self.review_dir / "train_manifest.json"),
                "--out-dir",
                str(out_dir),
                "--require-human-review",
            ]
            job["message"] = "正在训练 TFLite 模型"
            job["progress"] = 15
            process = subprocess.Popen(
                command,
                cwd=self.project_root / "scripts",
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                bufsize=1,
            )
            assert process.stdout is not None
            for line in process.stdout:
                job["logs"].append(line.rstrip("\n"))
            return_code = process.wait()
            if return_code != 0:
                raise RuntimeError(f"训练失败，退出码 {return_code}")
            job["progress"] = 85
            job["message"] = "正在备份并写回 assets/models"
            timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
            backup_dir = self.backup_root / timestamp
            backup_assets(self.assets_dir, backup_dir)
            try:
                write_back_assets(out_dir, self.assets_dir, backup_dir)
            except Exception:
                restore_assets(backup_dir, self.assets_dir)
                raise
            report_path = out_dir / "swing_classifier_report.json"
            job["report"] = load_json(report_path, {})
            job["backup_id"] = timestamp
            job["status"] = "succeeded"
            job["progress"] = 100
            job["message"] = "训练完成，模型已写回 assets/models。请重新 flutter run 安装到手机。"
        except Exception as exc:  # noqa: BLE001
            job["status"] = "failed"
            job["error"] = str(exc)
            job["message"] = str(exc)
            job["logs"].append(str(exc))

    def _serialize_train_job(self) -> Optional[dict]:
        if not self.train_job:
            return None
        job = dict(self.train_job)
        job["logs"] = list(self.train_job.get("logs") or [])
        return job

    def _pose_python(self) -> Path:
        if self.pose_python and Path(self.pose_python).exists():
            return Path(self.pose_python)
        return Path(sys.executable)

    def _tf_python(self) -> Path:
        if self.tf_python and Path(self.tf_python).exists():
            return Path(self.tf_python)
        raise RuntimeError("缺少 TFLite 训练环境 .venv-tf")


def create_app(studio: TrainStudio):
    from flask import Flask, jsonify, request, send_file, send_from_directory

    app = Flask(__name__, static_folder=None)
    template_dir = Path(__file__).parent / "templates"

    @app.get("/")
    def index():
        return send_from_directory(template_dir, "train_studio.html")

    @app.get("/train_studio.css")
    def css():
        return send_from_directory(template_dir, "train_studio.css")

    @app.get("/train_studio.js")
    def js():
        return send_from_directory(template_dir, "train_studio.js")

    @app.get("/api/state")
    def state():
        return jsonify(studio.snapshot())

    @app.post("/api/refresh")
    def refresh():
        studio.refresh_library()
        return jsonify(studio.snapshot())

    @app.post("/api/audio")
    def audio_scan():
        payload = request.get_json(silent=True) or {}
        try:
            return jsonify(studio.scan_audio(payload["source_id"]))
        except Exception as exc:  # noqa: BLE001
            return jsonify({"error": str(exc)}), 400

    @app.post("/api/import")
    def import_videos():
        payload = request.get_json(silent=True) or {}
        paths = payload.get("paths") or []
        if paths:
            return jsonify(studio.import_paths(paths))
        return jsonify(studio.pick_and_import())

    @app.post("/api/retry/<source_id>")
    def retry(source_id: str):
        return jsonify(studio.retry_video(source_id))

    @app.post("/api/include-duplicate/<source_id>")
    def include_duplicate(source_id: str):
        return jsonify(studio.include_duplicate(source_id))

    @app.post("/api/labels")
    def save_label():
        payload = request.get_json(force=True)
        try:
            return jsonify(studio.save_label(payload["candidate_id"], payload.get("label", "")))
        except Exception as exc:  # noqa: BLE001
            return jsonify({"error": str(exc)}), 400

    @app.post("/api/ranges")
    def save_range():
        payload = request.get_json(force=True)
        try:
            return jsonify(
                studio.save_range(
                    payload["source_id"],
                    float(payload["start_ms"]),
                    float(payload["end_ms"]),
                )
            )
        except Exception as exc:  # noqa: BLE001
            return jsonify({"error": str(exc)}), 400

    @app.delete("/api/ranges")
    def delete_range():
        payload = request.get_json(force=True)
        return jsonify(studio.delete_range(payload["source_id"], payload["range_id"]))

    @app.post("/api/timeline-complete")
    def timeline_complete():
        payload = request.get_json(force=True)
        return jsonify(
            studio.set_timeline_complete(payload["source_id"], bool(payload.get("complete")))
        )

    @app.get("/api/video/<source_id>")
    def video(source_id: str):
        path = studio.video_path_for(source_id)
        return send_file(path, mimetype="video/mp4", conditional=True)

    @app.get("/api/pose/<source_id>")
    def pose(source_id: str):
        return jsonify(studio.pose_payload_for(source_id))

    @app.post("/api/train/start")
    def train_start():
        try:
            job = studio.start_train()
            return jsonify({"ok": True, "job": job, "state": studio.snapshot()})
        except Exception as exc:  # noqa: BLE001
            return jsonify({"error": str(exc), "state": studio.snapshot()}), 400

    @app.get("/api/train/status")
    def train_status():
        return jsonify({"job": studio._serialize_train_job()})

    @app.post("/api/backup/restore")
    def backup_restore():
        payload = request.get_json(force=True)
        try:
            return jsonify(studio.restore_backup(payload["backup_id"]))
        except Exception as exc:  # noqa: BLE001
            return jsonify({"error": str(exc)}), 400

    return app


def main() -> None:
    args = parse_args()
    project_root = Path(__file__).resolve().parent.parent
    studio = TrainStudio(
        project_root=project_root,
        video_dir=args.video_dir,
        pose_python=args.pose_python,
        tf_python=args.tf_python,
    )
    app = create_app(studio)
    print(f"Train studio: http://{args.host}:{args.port}")
    app.run(host=args.host, port=args.port, debug=False, threaded=True)


if __name__ == "__main__":
    main()
