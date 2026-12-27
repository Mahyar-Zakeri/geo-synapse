# SPDX-License-Identifier: MIT
"""Compare fixed-settings pilot passes locally without an Ollama server or research database."""
import argparse
import json
import re
from itertools import combinations, product
from pathlib import Path
from zipfile import BadZipFile, ZipFile

from app.models.evaluation import PROMPT_LEVELS
from app.prompts.rubrics import INDICES_METADATA
from app.services.benchmark_service import MODELS, digest, metrics, score, validated_cells


def _pilot(bundle):
    with ZipFile(bundle) as archive:
        raw = archive.read('validation-manifest.json')
        manifest = json.loads(raw)
        if (not isinstance(manifest, dict) or manifest.get('version') != 1
                or manifest.get('dataset_split') != 'pilot' or manifest.get('models') != list(MODELS)
                or not isinstance(manifest.get('prompts'), dict) or set(manifest['prompts']) != set(PROMPT_LEVELS)
                or not isinstance(manifest.get('images'), list) or not manifest['images']):
            raise ValueError('Expected a nonempty GeoSynapse pilot ZIP with both models and all prompts.')
        frozen = {}
        for view in manifest['images']:
            iid = view['image_id']
            if not isinstance(iid, str) or not iid or iid in frozen:
                raise ValueError('Each pilot image must have a unique ID.')
            if digest(archive.read(view['path'])) != view['sha256']:
                raise ValueError(f'Image checksum mismatch: {iid}')
            frozen[iid] = view
    return digest(raw), manifest, frozen


def _indicator(frozen, passes, condition, key):
    coverage, values = [], {}
    for number, cells in sorted(passes.items()):
        records = cells.get(condition, {})
        values[number] = {iid: value for iid, row in records.items() if (value := score(row, key)) is not None}
        valid = len(values[number])
        coverage.append({'pass': number, 'missing': len(frozen) - len(records),
                         'unjudgeable': len(records) - valid, 'judgeable': valid})

    pairs = []
    for first, second in combinations(values, 2):
        left, right = values[first], values[second]
        shared = left.keys() & right.keys()
        summary = metrics([left[i] for i in shared], [right[i] for i in shared], ordinal=True)
        equal = sum(left[i] == right[i] for i in shared)
        pairs.append(dict(first=first, second=second, **summary, equal=equal,
                          exact_agreement=equal / len(shared) if shared else None))
    common = set.intersection(*(set(row) for row in values.values()))
    stable = sum(len({row[i] for row in values.values()}) == 1 for i in common)
    return dict(coverage=coverage, pairs=pairs, all_passes_judgeable=len(common), all_passes_equal=stable)


def retest_report(bundle, submissions):
    """Pair image IDs within each condition. Never substitute missing scores or mix runs."""
    if len(submissions) < 2:
        raise ValueError('Select at least two independent pilot passes.')
    cohort_id, manifest, frozen = _pilot(bundle)
    runs, passes = {}, {}
    identities = None
    for document in submissions:
        if (not isinstance(document, dict) or document.get('version') != 1
                or document.get('cohort_id') != cohort_id):
            raise ValueError('The scoring file does not match the pilot ZIP.')
        run = document.get('retest')
        if (not isinstance(run, dict) or type(run.get('pass')) is not int or run['pass'] < 1
                or not isinstance(run.get('run_id'), str) or not re.fullmatch('[0-9a-f]{32}', run['run_id'])):
            raise ValueError('Expected a checkpoint generated with --repeats.')
        number = run['pass']
        if number in runs or run['run_id'] in runs.values():
            raise ValueError('A pass or run ID was selected twice.')
        passes[number] = validated_cells(document, manifest, frozen)
        if identities is not None and document['identities'] != identities:
            raise ValueError('Model digests and runtime versions must match across passes.')
        identities = document['identities']
        runs[number] = run['run_id']

    conditions = [
        dict(model=model, level=level, indicators={
            key: _indicator(frozen, passes, (model, level), key) for key in (*INDICES_METADATA, 'overall_quality')
        }) for model, level in product(MODELS, PROMPT_LEVELS)
    ]
    return dict(cohort_id=cohort_id, identities=identities, images_eligible=len(frozen),
                runs=[{'pass': n, 'run_id': runs[n]} for n in sorted(runs)], conditions=conditions)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('bundle', type=Path)
    parser.add_argument('runs', type=Path, nargs='+')
    parser.add_argument('--output', type=Path, help='Write a new UTF-8 report instead of printing to stdout.')
    args = parser.parse_args()
    try:
        report = retest_report(args.bundle, [json.loads(path.read_text(encoding='utf-8')) for path in args.runs])
        if args.output:
            with args.output.open('x', encoding='utf-8') as stream:
                json.dump(report, stream, indent=2)
        else:
            print(json.dumps(report, indent=2))
    except (BadZipFile, OSError, KeyError, TypeError, ValueError) as error:
        parser.error(str(error))


if __name__ == '__main__':
    main()
