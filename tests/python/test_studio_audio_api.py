import json
import tempfile
import unittest
import sys
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'scripts'))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from serve_train_studio import TrainStudio, create_app
from test_train_studio_samples import write_features


class StudioAudioApiTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.video = self.root / 'clip.mp4'
        self.video.write_bytes(b'fixture')
        with patch.object(TrainStudio, 'start_extract_worker'):
            self.studio = TrainStudio(project_root=self.root, video_dir=self.root / 'empty', pose_python=None, tf_python=None)
        self.app = create_app(self.studio)
        self.client = self.app.test_client()
        self.studio.review_dir.mkdir(parents=True, exist_ok=True)
        self.studio.pose_dir.mkdir(parents=True, exist_ok=True)
        self.source_id = 'source1'
        self.studio.manifest_path.write_text(json.dumps({'sources':[{'source_id':self.source_id,'name':'clip','path':str(self.video)}], 'candidates':[{'candidate_id':'pose1','source_id':self.source_id,'candidate_kind':'pose_candidate'}]}), encoding='utf-8')
        write_features(self.studio.pose_dir / f'{self.source_id}.features.csv', rows=100)
        self.studio.labels_path.write_text(json.dumps({'pose1':{'label':'baseball_swing','labelSource':'human'}}), encoding='utf-8')

    def tearDown(self):
        self.temp.cleanup()

    def test_scan_is_idempotent_preserves_labels_and_window(self):
        with patch('train_studio_samples.detect_audio_impacts', return_value=[{'timestamp_ms':2000,'impact_score':9.0}]):
            first = self.client.post('/api/audio', json={'source_id':self.source_id})
            second = self.client.post('/api/audio', json={'source_id':self.source_id})
        self.assertEqual(first.status_code, 200)
        self.assertEqual(second.status_code, 200)
        manifest = json.loads(self.studio.manifest_path.read_text(encoding='utf-8'))
        audios = [c for c in manifest['candidates'] if c.get('audio_peak_ms') is not None]
        self.assertEqual(len(audios), 1)
        self.assertEqual(audios[0]['audio_peak_ms'], 2000)
        self.assertLess(audios[0]['window_start_ms'], 2000)
        self.assertGreater(audios[0]['window_end_ms'], 2000)
        labels = json.loads(self.studio.labels_path.read_text(encoding='utf-8'))
        self.assertEqual(labels['pose1']['label'], 'baseball_swing')

    def test_zero_peaks_creates_no_audio_candidates(self):
        with patch('train_studio_samples.detect_audio_impacts', return_value=[]):
            response = self.client.post('/api/audio', json={'source_id':self.source_id})
        self.assertEqual(response.status_code, 200)
        manifest = json.loads(self.studio.manifest_path.read_text(encoding='utf-8'))
        self.assertFalse(any(c.get('audio_peak_ms') is not None for c in manifest['candidates']))


if __name__ == '__main__':
    unittest.main()
