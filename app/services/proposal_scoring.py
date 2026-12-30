# SPDX-License-Identifier: MIT
"""Separate physical and visual findings from one image, one rater and one run."""
from collections.abc import Mapping
from statistics import mean

from app.models.evaluation import EvaluationOutput
from app.prompts.rubrics import INDICES_METADATA


GROUP_NAMES = {'physical': 'کیفیت کالبدی', 'visual': 'کیفیت بصری'}


def _groups(output: EvaluationOutput | None = None) -> dict:
    groups = {key: dict(name_fa=name, indicators=[]) for key, name in GROUP_NAMES.items()}
    for key, meta in INDICES_METADATA.items():
        details = (getattr(output, key).model_dump() if output is not None
                   else {'rubric': meta['rubric'].copy()})
        groups[meta['category']]['indicators'].append(dict(key=key, name_fa=meta['name_fa'], **details))
    return groups


def proposal_rubric() -> dict:
    """Return the same ordinal guide the survey and expert prompt use."""
    return _groups()


def score_evaluation(record: EvaluationOutput | Mapping) -> dict:
    """Project a saved response without copying participant IDs or prompt metadata.

    Group means describe only the judgeable items in this response. The proposal's
    independent overall rating and every explicit abstention remain unchanged.
    """
    if isinstance(record, EvaluationOutput):
        record = record.model_dump()
    output = EvaluationOutput.model_validate({
        key: record[key] for key in EvaluationOutput.model_fields if key in record
    })
    groups = _groups(output)
    for group in groups.values():
        scores = [item['score'] for item in group['indicators'] if item['is_judgeable']]
        group.update(judgeable_count=len(scores), mean=mean(scores) if scores else None)
    return dict(groups, overall_quality=output.overall_quality,
                visual_evidence_summary=output.visual_evidence_summary)
