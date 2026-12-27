# SPDX-License-Identifier: MIT
"""Exercise the local checkpoint routing cell without Colab, uploads or execution of external code."""
import json
from pathlib import Path
import unittest


class NotebookSplitTests(unittest.TestCase):
    def test_scoring_groups_and_point_text(self):
        notebook = Path(__file__).resolve().parents[1] / 'app/static/research/point-text-colab.ipynb'
        code, = [''.join(c['source']) for c in json.loads(notebook.read_bytes())['cells']
                 if c['cell_type']=='code' and 'run_dir.mkdir' in ''.join(c['source'])]
        block = code[code.index('split = json.loads(raw)'):code.index('run_dir.mkdir')]
        for split in ('validation', 'main', 'pilot', 'point_text', '../invalid'):
            metadata = {} if split in ('validation', 'point_text') else dict(dataset_split=split)
            state = dict(raw=json.dumps(metadata), scoring=split != 'point_text', json=json,
                         RESULTS_DIR=Path('results'), bundle_digest='abc')
            if split == '../invalid':
                with self.assertRaises(ValueError):
                    exec(block, state)
                continue
            exec(block, state)
            self.assertEqual(state['run_dir'], Path('results')/split/'abc')
            if state['scoring']:
                self.assertEqual(state['score_name'], f'{split}-scores.json')
