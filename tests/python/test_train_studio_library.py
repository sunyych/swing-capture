import sys
import tempfile
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[2] / "scripts"
sys.path.insert(0, str(SCRIPTS))

from train_studio_library import (  # noqa: E402
    build_library_entries,
    pose_outputs_ready,
    scan_mp4s,
)


class TrainStudioLibraryTests(unittest.TestCase):
    def test_scan_lists_mp4_and_ignores_other_files(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            folder = Path(raw)
            (folder / "swing_a.mp4").write_bytes(b"aaaa")
            (folder / "notes.txt").write_text("nope", encoding="utf-8")
            (folder / "clip.MOV").write_bytes(b"bbbb")
            names = [path.name for path in scan_mp4s(folder)]
            self.assertEqual(names, ["swing_a.mp4"])

    def test_duplicate_detection_flags_identical_files(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            folder = Path(raw)
            first = folder / "one.mp4"
            second = folder / "two.mp4"
            payload = b"same-bytes-for-duplicate-check" * 20
            first.write_bytes(payload)
            second.write_bytes(payload)
            entries = build_library_entries([first, second])
            self.assertFalse(entries[0]["is_duplicate"])
            self.assertTrue(entries[1]["is_duplicate"])
            self.assertEqual(entries[1]["duplicate_of"], entries[0]["source_id"])

    def test_pose_ready_requires_applied_rotation(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            folder = Path(raw)
            source_id = "clip"
            (folder / f"{source_id}.features.csv").write_text("timestamp_ms\n0\n", encoding="utf-8")
            pose = folder / f"{source_id}.pose.json"
            pose.write_text('{"frame_size": {"width": 1280, "height": 720}}', encoding="utf-8")
            self.assertFalse(pose_outputs_ready(folder, source_id))
            pose.write_text(
                '{\n  "rotation_applied": true,\n  "frames": []\n}\n',
                encoding="utf-8",
            )
            self.assertTrue(pose_outputs_ready(folder, source_id))


if __name__ == "__main__":
    unittest.main()
