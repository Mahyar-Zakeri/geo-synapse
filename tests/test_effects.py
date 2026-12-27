# SPDX-License-Identifier: MIT
"""Human-reference effects use a paired sample and resample dependent views together."""
import json
import unittest
from unittest.mock import patch

from app.services import paired_effects
from app.services.paired_effects import prompt_effects


MODELS = ('small', 'large')


def fixture(count):
    frozen = {f'i{i}': dict(point_id=f'p{i}', panorama_id=None) for i in range(count)}
    reference = {iid: 3 for iid in frozen}
    levels = {'small': {'BASE': 1, 'EXPERT': 3}, 'large': {'BASE': 3, 'EXPERT': 4}}
    scores = {(model, level): dict.fromkeys(frozen, value)
              for model, prompts in levels.items() for level, value in prompts.items()}
    return frozen, scores, reference


class PromptEffectTests(unittest.TestCase):
    def test_primary_pairs_share_one_sample_without_guided(self):
        frozen, scores, reference = fixture(8)
        del scores['small', 'EXPERT']['i1']
        scores['large', 'BASE']['i2'] = None
        del reference['i3']
        scores['large', 'GUIDED'] = {'i0': None}
        result = prompt_effects(frozen, scores, reference, MODELS)
        for model, expected in [('small', -2), ('large', 1)]:
            row = result[model]
            self.assertEqual((row['image_count'], row['cluster_count']), (5, 5))
            self.assertEqual(row['delta_mae'], expected)
            self.assertEqual(row['ci95'], [expected, expected])
        json.dumps(result, allow_nan=False)

    def test_missing_images_bridge_points_but_blank_panorama_does_not(self):
        frozen, scores, reference = fixture(7)
        frozen['i0']['point_id'] = frozen['i1']['point_id']
        frozen['i1']['panorama_id'] = frozen['i2']['panorama_id'] = 'shared'
        frozen['i2']['point_id'] = frozen['i3']['point_id']
        frozen['i4']['panorama_id'] = ''
        frozen['i5']['panorama_id'] = ' '
        frozen['i6']['panorama_id'] = 'p4'  # Point and panorama IDs have separate namespaces.
        reference.pop('i1')
        scores['small', 'EXPERT']['i2'] = None
        row = prompt_effects(frozen, scores, reference, MODELS)['small']
        self.assertEqual((row['image_count'], row['cluster_count']), (5, 4))
        self.assertEqual(row['delta_mae'], -2)
        self.assertIsNone(row['ci95'])
        self.assertEqual(row['ci_status'], 'too_few_clusters')
        self.assertEqual(row['bootstrap_draws'], 0)

    def test_empty_comparison_is_not_zero_error(self):
        frozen, scores, reference = fixture(6)
        del scores['large', 'EXPERT']
        for row in prompt_effects(frozen, scores, reference, MODELS).values():
            self.assertEqual((row['image_count'], row['cluster_count']), (0, 0))
            self.assertIsNone(row['delta_mae'])
            self.assertIsNone(row['ci95'])

    def test_unequal_cluster_sizes_use_image_weighting_and_joint_draws(self):
        frozen, scores, reference = fixture(8)
        for i in range(4):
            iid = f'i{i}'
            frozen[iid]['panorama_id'] = 'one-panorama'
            scores['small', 'BASE'][iid] = 3
            scores['large', 'EXPERT'][iid] = 3
        result = prompt_effects(frozen, scores, reference, MODELS)
        first, second = result['small'], result['large']
        self.assertEqual((first['image_count'], first['cluster_count']), (8, 5))
        self.assertEqual((first['delta_mae'], second['delta_mae']), (-1, .5))
        self.assertEqual(first['ci95'], [-2 * x for x in reversed(second['ci95'])])
        self.assertLess(first['ci95'][0], first['delta_mae'])
        self.assertGreater(first['ci95'][1], first['delta_mae'])
        with patch.object(paired_effects, '_BATCH_INDICES', 97):
            reordered = dict(reversed(list(frozen.items())))
            self.assertEqual(result, prompt_effects(reordered, scores, reference, MODELS))
