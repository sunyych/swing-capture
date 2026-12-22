import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
from swing_rgb_features import HEIGHT, SAMPLE_COUNT, WIDTH, extract_rgb_features


class SwingRgbFeaturesTests(unittest.TestCase):
    def test_synthetic_frames_produce_compact_float_features_and_motion(self):
        with tempfile.TemporaryDirectory() as raw:
            video = Path(raw) / "clip.mp4"
            video.touch()
            frames = np.zeros((SAMPLE_COUNT, HEIGHT, WIDTH, 3), dtype=np.uint8)
            frames[6:, :, :, 0] = 200
            payload = frames.tobytes()
            with patch("swing_rgb_features.shutil.which", return_value="ffmpeg"), patch(
                "swing_rgb_features.subprocess.run",
                return_value=type("Result", (), {"stdout": payload})(),
            ) as run:
                features = extract_rgb_features(video, 400, 4800)
            self.assertEqual(features.dtype, np.float32)
            self.assertEqual(features.shape, (17664,))
            self.assertGreater(float(features[9216:].max()), 0.0)
            self.assertLess(float(features[0]), 0.1)
            command = run.call_args.args[0]
            self.assertLess(command.index("-ss"), command.index("-i"))

    def test_invalid_window_returns_empty_float32(self):
        features = extract_rgb_features(Path("missing.mp4"), 10, 10)
        self.assertEqual(features.dtype, np.float32)
        self.assertEqual(features.size, 0)

    def test_short_tail_is_padded_to_fixed_feature_length(self):
        with tempfile.TemporaryDirectory() as raw:
            video = Path(raw) / "tail.mp4"
            video.touch()
            one_frame = np.full((HEIGHT, WIDTH, 3), 96, dtype=np.uint8).tobytes()
            with patch("swing_rgb_features.shutil.which", return_value="ffmpeg"), patch(
                "swing_rgb_features.subprocess.run",
                return_value=type("Result", (), {"stdout": one_frame})(),
            ):
                features = extract_rgb_features(video, 9900, 10000)
            self.assertEqual(features.shape, (17664,))
            self.assertEqual(float(features[9216:].max()), 0.0)


if __name__ == "__main__":
    unittest.main()
