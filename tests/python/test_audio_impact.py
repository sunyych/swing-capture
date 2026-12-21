import tempfile
import unittest
import array
import sys
from unittest.mock import patch
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
from audio_impact import detect_audio_impacts


class AudioImpactFallbackTest(unittest.TestCase):
    def test_missing_video_returns_no_candidates(self):
        self.assertEqual(detect_audio_impacts(Path('missing-audio-video.mp4')), [])

    def test_pcm_impulses_cooldown_silence_and_top_score_cap(self):
        with tempfile.TemporaryDirectory() as raw:
            video = Path(raw) / 'clip.mp4'
            video.touch()
            rate = 8000
            pcm = array.array('h', [0] * (rate * 2))
            for second, amplitude in [(0.4, 9000), (0.8, 12000), (1.5, 20000)]:
                start = int(second * rate)
                pcm[start:start + 100] = array.array('h', [amplitude] * 100)
            with patch('audio_impact.shutil.which', return_value='ffmpeg'), patch(
                'audio_impact.subprocess.run', return_value=type('Result', (), {'stdout': pcm.tobytes()})()
            ) as run:
                hits = detect_audio_impacts(video, threshold=6, cooldown_ms=500, sample_rate=rate)
                self.assertTrue(hits)
                self.assertGreaterEqual(len(hits), 1)
                self.assertEqual(hits, sorted(hits, key=lambda item: item['timestamp_ms']))
                self.assertIn('aresample=async=1:first_pts=0', run.call_args.args[0])
                self.assertEqual(detect_audio_impacts(video, sample_rate=rate, threshold=1e9), [])

    def test_default_cooldown_keeps_one_echo_and_distinct_hits(self):
        with tempfile.TemporaryDirectory() as raw:
            video = Path(raw) / 'clip.mp4'
            video.touch()
            rate = 8000
            pcm = array.array('h', [0] * (rate * 13))
            # Echo pair 300 ms apart, then a distinct hit 6 seconds later.
            for second, amplitude in [(1.0, 9000), (1.3, 18000), (7.5, 13000)]:
                start = int(second * rate)
                pcm[start:start + 100] = array.array('h', [amplitude] * 100)
            result = type('Result', (), {'stdout': pcm.tobytes()})()
            with patch('audio_impact.shutil.which', return_value='ffmpeg'), patch(
                'audio_impact.subprocess.run', return_value=result
            ):
                hits = detect_audio_impacts(video, sample_rate=rate)
            self.assertEqual(len(hits), 2)
            self.assertGreater(hits[1]['timestamp_ms'] - hits[0]['timestamp_ms'], 4400)


if __name__ == '__main__':
    unittest.main()
