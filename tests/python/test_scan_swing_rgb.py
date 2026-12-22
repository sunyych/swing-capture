import unittest
from pathlib import Path
import sys

import numpy as np
from unittest import TestCase

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'scripts'))
from scan_swing_rgb import dense_scores, rgb_features, select_candidates


class ScanSwingRgbTest(unittest.TestCase):
    def test_feature_size_and_window_count(self):
        frames = np.zeros((40, 96, 96, 3), dtype=np.uint8)
        self.assertEqual(rgb_features(frames[:12]).shape, (17664,))
        self.assertEqual(len(dense_scores(frames, np.zeros(17665, dtype=np.float32))), 17)

    def test_sigmoid_score_and_window_end(self):
        frames = np.zeros((24, 96, 96, 3), dtype=np.uint8)
        rows = dense_scores(frames, np.zeros(17665, dtype=np.float32))
        self.assertEqual(len(rows), 1)
        self.assertAlmostEqual(rows[0]['rgb_score'], 0.5)
        self.assertAlmostEqual(rows[0]['window_end_ms'], 24 * 1000 * 11 / 60)

    def test_rejects_cache_shorter_than_one_window(self):
        with self.assertRaisesRegex(ValueError, 'at least 24 frames'):
            dense_scores(np.zeros((23, 96, 96, 3), dtype=np.uint8), np.zeros(17665, dtype=np.float32))

    def test_audio_anchors_keep_ids_and_visual_hits_avoid_coverage(self):
        scores = [{'peak_timestamp_ms': float(i*9000), 'window_start_ms': float(i*9000),
                   'window_end_ms': float(i*9000+4200), 'rgb_score': i / 7.0} for i in range(8)]
        anchors = [{'candidate_id': 'old-a', 'audio_peak_ms': 0.0},
                   {'candidate_id': 'old-b', 'audio_peak_ms': 45000.0}]
        result = select_candidates(scores, anchors, source_id='s', source_video='v.mp4', source_name='v', threshold=0.5)
        self.assertEqual(result[0]['candidate_id'], 'old-a')
        self.assertEqual(result[1]['candidate_id'], 'old-b')
        self.assertTrue(all(c['review_origin'] == 'visual' for c in result[2:]))
        self.assertTrue(all(c['candidate_id'].startswith('s_rgb_') for c in result[2:]))

    def test_exact_4400ms_boundary_is_allowed_and_results_are_chronological(self):
        scores = [
            {'peak_timestamp_ms': 9000.0, 'window_start_ms': 0.0, 'window_end_ms': 4400.0, 'rgb_score': 0.8},
            {'peak_timestamp_ms': 4400.0, 'window_start_ms': 0.0, 'window_end_ms': 4400.0, 'rgb_score': 0.9},
            {'peak_timestamp_ms': 0.0, 'window_start_ms': 0.0, 'window_end_ms': 4400.0, 'rgb_score': 0.7},
        ]
        anchors = [{'candidate_id': 'anchor', 'audio_peak_ms': 0.0}]
        result = select_candidates(scores, anchors, source_id='s', source_video='v', source_name='v')
        self.assertEqual([c['candidate_id'] for c in result], ['anchor', 's_rgb_000004400'])
        self.assertEqual([c['peak_timestamp_ms'] for c in result], sorted(c['peak_timestamp_ms'] for c in result))


if __name__ == '__main__':
    unittest.main()
