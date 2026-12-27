# SPDX-License-Identifier: MIT
"""Report low-information patterns without silently discarding or rewriting scores."""
from collections import Counter, defaultdict
import re
import unicodedata

from app.prompts.rubrics import INDICES_METADATA


def review_response(record):
    judged = {k: record[k] for k in INDICES_METADATA if record[k]['is_judgeable']}
    scores = [field['score'] for field in judged.values()]
    flags = []
    if len(scores) == len(INDICES_METADATA) and len(set(scores)) == 1:
        flags.append('uniform_all_indices')
    groups = defaultdict(list)
    for key, item in judged.items():
        normalized = unicodedata.normalize('NFKC', item['reason']).translate(str.maketrans('يكى', 'یکی'))
        groups[re.sub(r'[\W_]+', ' ', normalized).casefold().strip()].append(key)
    repeated = [keys for phrase, keys in groups.items() if phrase and len(keys) >= 3]
    if repeated:
        flags.append('repeated_reason')
    texts = [record[k]['reason'] for k in INDICES_METADATA] + [record['visual_evidence_summary']]
    if any(not re.search('[ؠ-غف-يپچژکگی]', text) or re.search('[A-Za-z�]', text) for text in texts):
        flags.append('check_language')
    return dict(flags=flags, repeated_indices=repeated, judgeable_indices=len(scores))


def review_cells(cells):
    counts, entries = Counter(), []
    total = missing_overall = 0
    for (model, level), images in sorted(cells.items()):
        for iid, record in sorted(images.items()):
            total += 1
            missing_overall += record['overall_quality'] is None
            check = review_response(record)
            if check['flags']:
                counts.update(check['flags'])
                entries.append(dict(model=model, level=level, image_id=iid, **check))
    return dict(protocol='response-review-v1', reviewed=total, flagged=len(entries),
                missing_overall=missing_overall, counts=dict(counts), entries=entries, automatic_exclusions=0)
