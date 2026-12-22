import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
from import_swing_review import import_scan
from train_studio_library import make_source_id


class ImportSwingReviewTests(unittest.TestCase):
    def test_idempotent_visual_import_preserves_audio_and_labels(self):
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            review = root / "review"
            pose = root / "pose"
            review.mkdir()
            pose.mkdir()
            video = root / "clip.mp4"
            video.touch()
            source_id = make_source_id(video)
            original = {
                "sources": [{"source_id": source_id, "path": str(video), "name": "clip"}],
                "candidates": [{"candidate_id": "audio-1", "source_id": source_id,
                                "audio_peak_ms": 1000, "candidate_kind": "audio_candidate"}],
            }
            (review / "manifest.json").write_text(json.dumps(original), encoding="utf-8")
            (review / "labels.json").write_text(json.dumps({"audio-1": {"label": "other"}}), encoding="utf-8")
            (pose / f"{source_id}.features.csv").write_text(
                "timestamp_ms,left_wrist_speed,right_wrist_speed,mean_wrist_speed,smoothed_wrist_speed,"
                "torso_separation_deg,upper_body_presence,hands_to_torso_distance\n"
                "0,0,0,0,0,0,1,0\n500,1,1,1,1,2,1,0.3\n1000,2,2,2,2,4,1,0.5\n"
                "1500,1,1,1,1,2,1,0.3\n2000,0,0,0,0,0,1,0\n",
                encoding="utf-8",
            )
            scan = {"candidates": [
                {"candidate_id": "audio-1", "source_id": source_id, "source_video": str(video),
                 "review_origin": "audio", "rgb_score": 0.75},
                {"candidate_id": "visual-1", "source_id": source_id, "source_video": str(video),
                 "source_name": "clip", "window_start_ms": 0, "window_end_ms": 1500,
                 "peak_timestamp_ms": 1000, "source_candidate_index": 1,
                 "review_origin": "visual", "rgb_score": 0.9},
            ]}
            scan_path = root / "scan.json"
            scan_path.write_text(json.dumps(scan), encoding="utf-8")
            first = import_scan(scan_path, review, pose)
            second = import_scan(scan_path, review, pose)
            manifest = json.loads((review / "manifest.json").read_text(encoding="utf-8"))
            labels = json.loads((review / "labels.json").read_text(encoding="utf-8"))
            self.assertEqual(first["imported"], 1)
            self.assertEqual(second["imported"], 0)
            self.assertEqual(len(manifest["candidates"]), 2)
            audio = next(item for item in manifest["candidates"] if item["candidate_id"] == "audio-1")
            visual = next(item for item in manifest["candidates"] if item["candidate_id"] == "visual-1")
            self.assertEqual(audio["rgb_score"], 0.75)
            self.assertEqual(visual["candidate_kind"], "pose_candidate")
            self.assertTrue((review / visual["csv_rel_path"]).is_file())
            self.assertEqual(labels["audio-1"]["label"], "other")
            self.assertTrue((review / "manifest.json.pre_import.bak").is_file())


if __name__ == "__main__":
    unittest.main()
