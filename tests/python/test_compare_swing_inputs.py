import json
import tempfile
import unittest
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'scripts'))
from compare_swing_inputs import load_samples, leakage_groups


class CompareSwingInputsTest(unittest.TestCase):
    def test_label_selection_excludes_skip_and_maps_not_complete_negative(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)
            candidates=[{'candidate_id':str(i),'source_id':'s','window_start_ms':i*5000,'window_end_ms':i*5000+4400} for i in range(3)]
            (root/'manifest.json').write_text(json.dumps({'candidates':candidates}))
            (root/'labels.json').write_text(json.dumps({'0':{'label':'baseball_swing','reviewedByHuman':True},'1':{'label':'not_complete','labelSource':'human_review'},'2':{'label':'skip','reviewedByHuman':True}}))
            data=load_samples(root)
            self.assertEqual([x['label'] for x in data],[1,0])

    def test_generated_timeline_label_is_excluded(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)
            (root/'manifest.json').write_text(json.dumps({'candidates':[{'candidate_id':'x','source_id':'s'}]}))
            (root/'labels.json').write_text(json.dumps({'x':{'label':'baseball_swing','labelSource':'timeline_overlap','reviewedByHuman':True}}))
            self.assertEqual(load_samples(root), [])

    def test_long_overlaps_share_fold_group(self):
        samples=[{'source_id':'long','window_start_ms':i*30000,'window_end_ms':i*30000+4400} for i in range(5)]
        samples += [{'source_id':'long','window_start_ms':59900,'window_end_ms':64400}]
        groups=leakage_groups(samples,long_video_ms=100000)
        self.assertEqual(groups[1],groups[5])
        self.assertNotEqual(groups[0],groups[2])


if __name__=='__main__': unittest.main()
