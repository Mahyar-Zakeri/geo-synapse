# SPDX-License-Identifier: MIT
"""Paired change in image-level MAE, resampling connected point/panorama groups."""
import numpy as np


_DRAWS = 2000
_SEED = 42
_MIN_CLUSTERS = 5  # Pragmatic reporting guard, not a sample-size justification.
_BATCH_INDICES = 65536


def _clusters(frozen):
    """Join before filtering. Even a non-judgeable image can link two groups."""
    parent = {iid: iid for iid in frozen}

    def root(iid):
        while parent[iid] != iid:
            parent[iid] = parent[parent[iid]]
            iid = parent[iid]
        return iid

    first = {}
    for iid, image in frozen.items():
        for field in ('point_id', 'panorama_id'):
            value = image.get(field)
            if value is not None and str(value).strip():
                other = first.setdefault((field, value), iid)
                parent[root(iid)] = root(other)
    return {iid: root(iid) for iid in frozen}


def _intervals(sizes, sums):
    """Sample whole clusters jointly for all models; retain the per-image denominator."""
    count = len(sizes)
    rng = np.random.default_rng(_SEED)
    replicates = np.empty((_DRAWS, sums.shape[1]))
    batch = max(1, _BATCH_INDICES // count)
    for start in range(0, _DRAWS, batch):
        out = replicates[start:start + batch]
        selected = rng.integers(count, size=(len(out), count))
        denominators = sizes[selected].sum(axis=1)
        for column in range(sums.shape[1]):
            out[:, column] = sums[:, column][selected].sum(axis=1) / denominators
    return np.percentile(replicates, [2.5, 97.5], axis=0).T.tolist()


def prompt_effects(frozen, scores, reference, models):
    """MAE(EXPERT) minus MAE(BASE). Negative values favor EXPERT.

    Both models use the same images with a human reference and both primary
    prompts. The exploratory GUIDED condition does not determine eligibility.
    """
    models = tuple(models)
    clusters = _clusters(frozen)
    required = [scores.get((model, level), {}) for model in models for level in ('BASE', 'EXPERT')]
    common = [iid for iid in sorted(frozen) if reference.get(iid) is not None
              and all(row.get(iid) is not None for row in required)]
    # Stable first appearance in sorted images makes draws invariant to input order.
    positions = {cluster: index for index, cluster in enumerate(dict.fromkeys(clusters[iid] for iid in common))}
    count = len(positions)
    sizes = np.zeros(count, dtype=np.int64)
    sums = np.zeros((count, len(models)))
    for iid in common:
        index = positions[clusters[iid]]
        sizes[index] += 1
        for column, model in enumerate(models):
            base = abs(scores[model, 'BASE'][iid] - reference[iid])
            expert = abs(scores[model, 'EXPERT'][iid] - reference[iid])
            sums[index, column] += expert - base

    enough = count >= _MIN_CLUSTERS
    intervals = _intervals(sizes, sums) if enough else [None] * len(models)
    return {
        model: dict(delta_mae=float(sums[:, column].sum() / len(common)) if common else None,
                    image_count=len(common), cluster_count=count, ci95=intervals[column],
                    ci_status='ok' if enough else 'too_few_clusters',
                    bootstrap_draws=_DRAWS if enough else 0, seed=_SEED)
        for column, model in enumerate(models)
    }
