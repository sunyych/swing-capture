import json
import tempfile
import sys
import unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))

from scripts.export_swing_clips import load_candidates, safe_candidate_id


class ExportSwingClipsTests(unittest.TestCase):
    def test_safe_candidate_id(self):
        self.assertEqual(safe_candidate_id("src_rgb_001"), "src_rgb_001")
        for value in ("../escape", "a/b", "", ".", "x y"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                safe_candidate_id(value)

    def test_audio_manifest_filters_source_and_audio(self):
        rows = [
            {"candidate_id": "a", "source_id": "one", "source_video": "v.mp4", "window_start_ms": 0, "window_end_ms": 1000, "audio_peak_ms": 250},
            {"candidate_id": "b", "source_id": "one", "source_video": "v.mp4", "window_start_ms": 1000, "window_end_ms": 2000},
            {"candidate_id": "c", "source_id": "two", "source_video": "w.mp4", "window_start_ms": 0, "window_end_ms": 1000, "audio_peak_ms": 300},
        ]
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "manifest.json"
            path.write_text(json.dumps({"manifest": {"candidates": rows}}), encoding="utf-8")
            result = load_candidates(path, "one", audio_only=True)
        self.assertEqual([row["candidate_id"] for row in result], ["a"])


if __name__ == "__main__":
    unittest.main()
