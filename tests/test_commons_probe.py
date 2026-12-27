# SPDX-License-Identifier: MIT
import copy
import json
import unittest
from unittest.mock import patch
from types import SimpleNamespace

from app.prompts.rubrics import INDICES_METADATA
from app.services.response_review import review_cells, review_response
from scripts.commons_probe import assess, request_body, run, PHOTOS


def sample():
    return {k:dict(score=4, is_judgeable=True, reason='دلیل تکراری') for k in INDICES_METADATA} | {
        'overall_quality': 3, 'visual_evidence_summary': 'مسیر باز است.'}


def completion(row, reason='stop'):
    return dict(choices=[dict(message=dict(content=json.dumps(row)), finish_reason=reason)])


class CommonsTests(unittest.TestCase):
    def test_flags_and_measurements_do_not_mutate_the_original(self):
        example = sample()
        original = copy.deepcopy(example)
        review = review_cells({('test', 'BASE'): {'a': example}})
        self.assertEqual(review['flagged'], 1)
        self.assertEqual(review['counts'], {'uniform_all_indices': 1, 'repeated_reason': 1})
        self.assertEqual(review['automatic_exclusions'], 0)
        self.assertEqual(original, example)
        check = assess(completion(example))
        self.assertTrue(check['protocol_valid'])
        self.assertEqual(check['scores']['overall_quality'], 3)
        self.assertEqual(len(check['quality_checks']['repeated_indices'][0]), 10)

    def test_nulls_and_language(self):
        example = sample()
        for key in INDICES_METADATA:
            example[key].update(is_judgeable=False, score=None)
        self.assertEqual(review_response(example)['flags'], [])
        example['visual_evidence_summary'] = 'English'
        self.assertFalse(assess(completion(example))['persian_screen'])

    def test_truncated_inconsistent_and_oversized_responses(self):
        example = sample()
        self.assertIsNone(assess(completion(example, 'length'))['scores'])
        example['route_legibility']['score'] = None
        self.assertFalse(assess(completion(example))['protocol_valid'])
        example['route_legibility'].update(score=4, reason='ا'*201)
        self.assertFalse(assess(completion(example))['protocol_valid'])

    def test_controlled_inputs_required_before_starting_server(self):
        args = SimpleNamespace(views=['a', 'b'], weights='w', projector='p', size='8b')
        with patch('scripts.commons_probe.checksum', return_value='changed'), self.assertRaisesRegex(ValueError, 'original'):
            run(args)
        with patch('scripts.commons_probe.checksum', side_effect=[*PHOTOS,'wrong','wrong']), self.assertRaisesRegex(ValueError, 'GGUF'):
            run(args)

    def test_same_image_different_prompt(self):
        bodies = [request_body(b'demo', level) for level in ('BASE','GUIDED','EXPERT')]
        self.assertEqual(len({b['messages'][0]['content'][1]['text'] for b in bodies}), 3)
        for b in bodies:
            self.assertEqual(b['temperature'], 0)
            self.assertEqual(b['messages'][0]['content'][0]['image_url']['url'], 'data:image/jpeg;base64,ZGVtbw==')
