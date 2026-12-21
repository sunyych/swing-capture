import sys
import tempfile
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[2] / "scripts"
sys.path.insert(0, str(SCRIPTS))

from train_studio_samples import (  # noqa: E402
    apply_timeline_complete_negatives,
    apply_timeline_overlap_prelabels,
    backup_assets,
    build_pose_candidates,
    candidate_limit_for_duration_ms,
    collect_training_samples,
    dedup_training_windows,
    materialize_timeline_candidates,
    restore_assets,
    train_gate,
    write_back_assets,
)
from serve_train_studio import TrainStudio  # noqa: E402


FEATURE_HEADER = (
    "timestamp_ms,upper_body_presence,torso_separation_deg,left_wrist_speed,"
    "right_wrist_speed,mean_wrist_speed,smoothed_wrist_speed,hands_to_torso_distance\n"
)


def write_features(path: Path, rows: int = 40) -> None:
    lines = [FEATURE_HEADER]
    for idx in range(rows):
        timestamp = idx * 100
        speed = 0.2 if idx < 15 or idx > 25 else 3.5
        lines.append(
            f"{timestamp},0.9,12.0,{speed},{speed},{speed},{speed},0.3\n"
        )
    path.write_text("".join(lines), encoding="utf-8")


class TrainStudioSampleTests(unittest.TestCase):
    def test_timeline_range_writes_csv_slice(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            review_dir = Path(raw)
            source_id = "clip_abc"
            scored = review_dir / "scored"
            scored.mkdir()
            write_features(scored / f"{source_id}.features.csv")
            candidates = materialize_timeline_candidates(
                review_dir=review_dir,
                ranges_by_source={
                    source_id: [{"range_id": "r1", "start_ms": 1000, "end_ms": 1800}]
                },
                sources=[{"source_id": source_id, "name": "clip.mp4", "path": "clip.mp4"}],
            )
            self.assertEqual(len(candidates), 1)
            csv_path = review_dir / candidates[0]["csv_rel_path"]
            text = csv_path.read_text(encoding="utf-8")
            self.assertIn("1000", text)
            self.assertIn("1800", text)
            self.assertNotIn("900,", text)

    def test_overlap_prelabel_marks_candidate_swing(self) -> None:
        candidates = [
            {
                "candidate_id": "c1",
                "source_id": "s1",
                "candidate_kind": "pose_candidate",
                "window_start_ms": 1000,
                "window_end_ms": 2000,
            }
        ]
        labels = apply_timeline_overlap_prelabels(
            candidates,
            {},
            {"s1": [{"start_ms": 1200, "end_ms": 1900}]},
        )
        self.assertEqual(labels["c1"]["label"], "baseball_swing")
        self.assertEqual(labels["c1"]["labelSource"], "timeline_overlap")

    def test_timeline_complete_labels_non_overlapping_candidates_other(self) -> None:
        candidates = [
            {
                "candidate_id": "c1",
                "source_id": "s1",
                "window_start_ms": 0,
                "window_end_ms": 500,
            },
            {
                "candidate_id": "c2",
                "source_id": "s1",
                "window_start_ms": 2000,
                "window_end_ms": 2600,
            },
        ]
        labels = apply_timeline_complete_negatives(
            candidates,
            {},
            {"s1": [{"start_ms": 100, "end_ms": 400}]},
            {"s1": True},
        )
        self.assertNotIn("c1", labels)
        self.assertEqual(labels["c2"]["label"], "other")

    def test_dedup_keeps_timeline_window(self) -> None:
        kept = dedup_training_windows(
            [
                {
                    "candidate_id": "auto",
                    "source_id": "s1",
                    "candidate_kind": "pose_candidate",
                    "window_start_ms": 1000,
                    "window_end_ms": 2200,
                },
                {
                    "candidate_id": "time",
                    "source_id": "s1",
                    "candidate_kind": "timeline_swing",
                    "window_start_ms": 1100,
                    "window_end_ms": 2100,
                },
            ]
        )
        self.assertEqual([item["candidate_id"] for item in kept], ["time"])

    def test_train_gate_rejects_small_or_single_class_sets(self) -> None:
        tf_python = Path(__file__)
        small = train_gate(
            {"sample_count": 4, "positive_count": 2, "negative_count": 2},
            tf_python=tf_python,
            training_running=False,
        )
        self.assertFalse(small["can_train"])
        single = train_gate(
            {"sample_count": 24, "positive_count": 24, "negative_count": 0},
            tf_python=tf_python,
            training_running=False,
        )
        self.assertFalse(single["can_train"])

    def test_write_back_restores_backup_when_copy_fails(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            assets = root / "assets"
            backup = root / "backup"
            trained = root / "trained"
            assets.mkdir()
            trained.mkdir()
            for name, content in {
                "swing_classifier.tflite": b"old-model",
                "swing_classifier_labels.json": b"old-labels",
                "swing_classifier_report.json": b"old-report",
            }.items():
                (assets / name).write_bytes(content)
            backup_assets(assets, backup)
            (trained / "swing_classifier.tflite").write_bytes(b"new-model")
            (trained / "swing_classifier_labels.json").write_bytes(b"new-labels")
            with self.assertRaises(FileNotFoundError):
                write_back_assets(trained, assets, backup)
            self.assertEqual((assets / "swing_classifier.tflite").read_bytes(), b"old-model")
            restore_assets(backup, assets)
            self.assertEqual((assets / "swing_classifier_report.json").read_bytes(), b"old-report")

    def test_build_pose_candidates_creates_feature_csv(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            features = root / "clip.features.csv"
            write_features(features, rows=50)
            candidates = build_pose_candidates(
                review_dir=root / "review",
                source_id="clip",
                source_name="clip.mp4",
                source_video=root / "clip.mp4",
                features_csv=features,
            )
            self.assertGreaterEqual(len(candidates), 1)
            summary = collect_training_samples(
                review_dir=root / "review",
                candidates=candidates,
                labels={candidates[0]["candidate_id"]: {"label": "other"}},
            )
            self.assertEqual(summary["sample_count"], 1)

    def test_not_complete_counts_as_other_training_sample(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            features = root / "clip.features.csv"
            write_features(features, rows=50)
            candidates = build_pose_candidates(
                review_dir=root / "review", source_id="clip", source_name="clip.mp4",
                source_video=root / "clip.mp4", features_csv=features,
            )
            candidate = candidates[0]
            summary = collect_training_samples(
                review_dir=root / "review", candidates=[candidate],
                labels={candidate["candidate_id"]: {"label": "not_complete"}},
            )
            self.assertEqual(summary["negative_count"], 1)
            self.assertEqual(summary["samples"][0]["label"], "other")

    def test_not_complete_persists_raw_and_exports_as_other(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            studio = TrainStudio(project_root=root, video_dir=root / "videos", pose_python=None, tf_python=None)
            try:
                studio.save_label("candidate_1", "not_complete")
                self.assertEqual(
                    __import__("json").loads(studio.labels_path.read_text(encoding="utf-8"))["candidate_1"]["label"],
                    "not_complete",
                )
                studio.manifest_path.write_text(
                    __import__("json").dumps({"sources": [], "candidates": []}), encoding="utf-8"
                )
                studio._training_manifest_locked(
                    {"candidate_1": {"label": "not_complete", "labelSource": "human_review"}},
                    {"ranges": {}, "timeline_complete": {}},
                )
                exported = __import__("json").loads(
                    (studio.review_dir / "train_labels.json").read_text(encoding="utf-8")
                )
                self.assertEqual(exported["candidate_1"]["label"], "other")
            finally:
                studio.extract_stop.set()

    def test_long_video_keeps_more_than_one_swing_candidate(self) -> None:
        self.assertEqual(candidate_limit_for_duration_ms(4_000), 24)
        self.assertGreater(candidate_limit_for_duration_ms(43 * 60 * 1000), 24)
        self.assertLessEqual(candidate_limit_for_duration_ms(3 * 60 * 60 * 1000), 400)


if __name__ == "__main__":
    unittest.main()
