# SPDX-License-Identifier: MIT
"""Synthetic responses only. No participant or inference data required."""
import json
import unittest
from copy import deepcopy

from pydantic import ValidationError

from app.models.evaluation import EvaluationOutput
from app.prompts.expert_prompt import EXPERT_PROMPT_SYSTEM
from app.prompts.rubrics import INDICES_METADATA
from app.services.proposal_scoring import proposal_rubric, score_evaluation


PHYSICAL = ('effective_sidewalk_width', 'route_continuity', 'physical_obstacles',
            'surface_quality', 'crossing_conditions')
VISUAL = ('vegetation_greenery', 'route_legibility', 'vitality_activity',
          'visual_enclosure', 'visual_clutter')


def response():
    values = (5, 3, 4, 1, None, 2, 1, 1, 3, 5)
    ratings = {
        key: dict(score=value, is_judgeable=value is not None,
                  reason='تقاطع بیرون قاب است.' if value is None else 'شاهد آزمایشی')
        for key, value in zip(PHYSICAL + VISUAL, values, strict=True)
    }
    return dict(ratings, overall_quality=4, visual_evidence_summary='برداشت مستقل از تصویر')


class ProposalScoringTests(unittest.TestCase):
    def test_survey_and_expert_prompt_use_the_same_anchors(self):
        groups = proposal_rubric()
        self.assertEqual(set(groups), {'physical', 'visual'})
        for category, expected in (('physical', PHYSICAL), ('visual', VISUAL)):
            indicators = groups[category]['indicators']
            self.assertEqual(tuple(row['key'] for row in indicators), expected)
            for row in indicators:
                source = INDICES_METADATA[row['key']]
                self.assertEqual(row['name_fa'], source['name_fa'])
                self.assertEqual(row['rubric'], source['rubric'])
                self.assertEqual(set(row['rubric']), {1, 2, 3, 4, 5})
                for level in (1, 3, 5):
                    self.assertIn(row['rubric'][level], EXPERT_PROMPT_SYSTEM)
        groups['physical']['indicators'][0]['rubric'].clear()
        self.assertEqual(len(INDICES_METADATA[PHYSICAL[0]]['rubric']), 5)

    def test_separate_denominators_and_independent_overall(self):
        record = dict(response(), evaluator_id='private_fixture', prompt_text='hidden_fixture')
        original = deepcopy(record)
        result = score_evaluation(record)
        self.assertEqual(record, original)
        self.assertNotIn('private_fixture', json.dumps(result))
        self.assertNotIn('hidden_fixture', json.dumps(result))
        self.assertEqual(result['physical']['judgeable_count'], 4)
        self.assertEqual(result['physical']['mean'], 13 / 4)
        self.assertEqual(result['visual']['judgeable_count'], 5)
        self.assertEqual(result['visual']['mean'], 12 / 5)
        self.assertEqual(result['overall_quality'], 4)
        self.assertEqual(result['visual_evidence_summary'], record['visual_evidence_summary'])
        for category in ('physical', 'visual'):
            for row in result[category]['indicators']:
                for field in ('is_judgeable', 'score', 'reason'):
                    self.assertEqual(row[field], record[row['key']][field])

    def test_unknown_is_neither_zero_nor_midpoint(self):
        record = response()
        for key in PHYSICAL:
            record[key] = dict(is_judgeable=False, score=None, reason='مسیر پنهان است.')
        record['overall_quality'] = None
        result = score_evaluation(EvaluationOutput.model_validate(record))
        self.assertIsNone(result['physical']['mean'])
        self.assertEqual(result['physical']['judgeable_count'], 0)
        self.assertIsNone(result['overall_quality'])
        self.assertEqual(result['visual']['mean'], 12 / 5)

    def test_invalid_or_implicit_abstentions_are_not_accepted(self):
        for score, judgeable in ((0, True), (6, True), ('2', True), (True, True), (3, False), (None, True)):
            with self.subTest(score=score, judgeable=judgeable), self.assertRaises(ValidationError):
                record = response()
                record['surface_quality'].update(score=score, is_judgeable=judgeable)
                score_evaluation(record)
        record = response()
        del record['crossing_conditions']
        with self.assertRaises(ValidationError):
            score_evaluation(record)
