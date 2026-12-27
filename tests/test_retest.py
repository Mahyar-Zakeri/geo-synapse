# SPDX-License-Identifier: MIT
"""Synthetic pilot bundles with isolated, deterministic Ollama substitutes."""
import contextlib
import copy
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from zipfile import ZipFile

import requests

from app.prompts.rubrics import INDICES_METADATA
from app.services.benchmark_service import MODELS, digest
from app.services.mllm_service import MODEL_SCHEMA, OLLAMA_OPTIONS, PROMPTS
from app.services.retest_service import main, retest_report
from app.static.research import run_validation_scores as runner


def rating(value):
    return {**{key: dict(score=value, is_judgeable=True, reason='شاهد') for key in INDICES_METADATA},
            'overall_quality': value, 'visual_evidence_summary': 'نمونه'}


class RetestTests(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.output = Path(directory) / 'repeats'
        self.bundle = Path(directory) / 'pilot.zip'
        self.make_bundle()
        self.identity = {model: {'digest': model, 'runtime': 'fixture'} for model in MODELS}
        self.identify = self.enterContext(patch.object(runner, 'identities', return_value=self.identity))
        self.evaluate = self.enterContext(patch.object(runner, 'evaluate', return_value=rating(3)))
        self.enterContext(contextlib.redirect_stdout(io.StringIO()))

    def make_bundle(self, split='pilot', corrupt=False):
        images = []
        with ZipFile(self.bundle, 'w') as archive:
            for iid in ('a', 'b', 'c'):
                path = f'images/{iid}.jpg'
                archive.writestr(path, b'changed' if corrupt else iid.encode())
                images.append(dict(image_id=iid, path=path, sha256=digest(iid.encode())))
            manifest = dict(version=1, dataset_split=split, models=list(MODELS), prompts=PROMPTS,
                            schema=MODEL_SCHEMA, options=OLLAMA_OPTIONS, images=images)
            archive.writestr('validation-manifest.json', json.dumps(manifest, sort_keys=True))

    def saved(self):
        return [json.loads(path.read_text(encoding='utf-8')) for path in sorted(self.output.glob('run-*.json'))]

    def test_independent_calls_and_resume(self):
        self.evaluate.side_effect = [rating(3), requests.ConnectionError('offline')]
        with self.assertRaises(requests.ConnectionError):
            runner.run_repeats(self.bundle, self.output, 3)
        partial, = self.saved()
        self.assertEqual(partial['retest']['status'], 'running')
        self.evaluate.side_effect = None
        runner.run_repeats(self.bundle, self.output, 3)
        documents = self.saved()
        self.assertEqual(len(documents), 3)
        self.assertEqual(len({row['retest']['run_id'] for row in documents}), 3)
        self.assertEqual(documents[0]['retest']['run_id'], partial['retest']['run_id'])
        self.assertEqual(documents[0]['errors'], {})
        for doc in documents:
            self.assertEqual(len(doc['elapsed_seconds']), 18)
            self.assertTrue(all(seconds >= 0 for seconds in doc['elapsed_seconds'].values()))
        self.assertEqual(self.evaluate.call_count, 3 * 3 * 6 + 1)
        self.evaluate.reset_mock()
        runner.run_repeats(self.bundle, self.output, 3)
        self.evaluate.assert_not_called()
        self.assertEqual(self.saved(), documents)
        self.assertEqual(len(retest_report(self.bundle, documents)['conditions']), 6)

    def test_cli_pairs_only_matching_judgeable_images(self):
        runner.run_repeats(self.bundle, self.output, 3)
        documents = self.saved()
        second = documents[1]['predictions'][MODELS[0]]
        second['a']['BASE'] = rating(1)
        second['b']['BASE']['overall_quality'] = None
        del second['c']['BASE']
        third = documents[2]['predictions'][MODELS[0]]
        third['a']['BASE']['overall_quality'] = None
        for index, row in enumerate(documents, 1):
            (self.output / f'run-{index:02d}.json').write_text(json.dumps(row), encoding='utf-8')
        args = ['retest', str(self.bundle), *map(str, sorted(self.output.glob('*.json'), reverse=True))]
        with patch('sys.argv', args), contextlib.redirect_stdout(io.StringIO()) as stream:
            main()
        result = json.loads(stream.getvalue())
        base = result['conditions'][0]['indicators']
        self.assertEqual(len(base), 11)
        self.assertEqual(base['visual_clutter']['pairs'][0]['sample_count'], 2)
        overall = base['overall_quality']
        self.assertEqual(overall['coverage'][1], {'pass': 2, 'missing': 1, 'unjudgeable': 1, 'judgeable': 1})
        self.assertEqual(overall['all_passes_judgeable'], 0)
        ab, ac, bc = overall['pairs']
        self.assertEqual((ab['sample_count'], ab['mae'], ab['rmse'], ab['exact_agreement']), (1, 2, 2, 0))
        self.assertEqual((ac['sample_count'], ac['equal'], ac['qwk']), (2, 2, None))
        self.assertEqual((bc['sample_count'], bc['mae'], bc['exact_agreement']), (0, None, None))
        self.assertEqual(result['conditions'][1]['indicators']['overall_quality']['all_passes_equal'], 3)
        target = self.output / 'report.json'
        with patch('sys.argv', [*args, '--output', str(target)]):
            main()
            with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                main()
        self.assertEqual(json.loads(target.read_text(encoding='utf-8')), result)

    def test_reject_duplicate_invalid_changed_and_incomplete_runs(self):
        runner.run_repeats(self.bundle, self.output, 2)
        first, second = self.saved()
        with self.assertRaises(ValueError):
            retest_report(self.bundle, [first])
        for mutation in (
            lambda d: d['retest'].update(run_id=first['retest']['run_id']),
            lambda d: d['retest'].update({'pass': 1}),
            lambda d: d['retest'].update(status='running'),
            lambda d: d.pop('retest'),
            lambda d: d.update(cohort_id='other'),
            lambda d: d['identities'][MODELS[0]].update(digest='different'),
            lambda d: d['identities'][MODELS[0]].update(runtime='different'),
            lambda d: d['predictions'][MODELS[0]].update(other={}),
            lambda d: d['predictions'][MODELS[0]]['a'].update(OTHER=rating(1)),
            lambda d: d['predictions'][MODELS[0]]['a']['BASE'].update(overall_quality=9),
        ):
            modified = copy.deepcopy(second)
            mutation(modified)
            with self.subTest(mutation=mutation), self.assertRaises(ValueError):
                retest_report(self.bundle, [first, modified])
        self.make_bundle(corrupt=True)
        with self.assertRaisesRegex(ValueError, 'checksum'):
            retest_report(self.bundle, [first, second])

    def test_changed_models_invalidate_checkpoint(self):
        self.identify.side_effect = [self.identity, {}, self.identity]
        with self.assertRaisesRegex(ValueError, 'changed'):
            runner.run_repeats(self.bundle, self.output, 2)
        self.assertEqual(self.saved()[0]['retest']['status'], 'invalid')
        with self.assertRaisesRegex(ValueError, 'Invalidated'):
            runner.run_repeats(self.bundle, self.output, 2)

    def test_drift_between_passes_stops_before_next_generation(self):
        self.identify.side_effect = [self.identity, self.identity, {}]
        with self.assertRaisesRegex(ValueError, 'between passes'):
            runner.run_repeats(self.bundle, self.output, 2)
        self.assertEqual(self.evaluate.call_count, 18)
        self.assertEqual(len(self.saved()), 1)

    def test_failed_responses_are_missing_not_zero(self):
        self.evaluate.side_effect = ValueError('invalid output')
        runner.run_repeats(self.bundle, self.output, 2)
        documents = self.saved()
        self.assertEqual(len(documents[0]['errors']), 18)
        report = retest_report(self.bundle, documents)
        stats = report['conditions'][0]['indicators']['overall_quality']
        self.assertEqual(stats['coverage'][0]['missing'], 3)
        self.assertIsNone(stats['pairs'][0]['mae'])

    def test_regular_scoring_and_retest_stay_separate(self):
        self.output.mkdir()
        path = self.output / 'run-01.json'
        original = runner.run(self.bundle, path)
        self.assertNotIn('retest', original)
        self.assertEqual(runner.run(self.bundle, path), original)
        self.assertEqual(self.evaluate.call_count, 18)
        with self.assertRaisesRegex(ValueError, 'different pass'):
            runner.run_repeats(self.bundle, self.output, 2)
        self.make_bundle(split='validation')
        with self.assertRaisesRegex(ValueError, 'pilot'):
            runner.run_repeats(self.bundle, self.output, 2)
