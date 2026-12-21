import sys
import tempfile
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[2] / "scripts"
sys.path.insert(0, str(SCRIPTS))

from train_studio_library import build_library_entries, scan_mp4s  # noqa: E402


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


if __name__ == "__main__":
    unittest.main()
