# SPDX-License-Identifier: MIT
"""Explore Persian point descriptions or precomputed semantic masks offline."""
import argparse
import hashlib
from io import BytesIO
import json
from pathlib import Path
import re
import unicodedata

from PIL import Image
from scipy.stats import spearmanr

from app.models.evaluation import IndexRating, PROMPT_LEVELS


# Prefer specific phrases. A vehicle or pole in view alone does not imply obstruction.
ISSUES = {
    # Each entry pairs a topic in visibility limits with a more specific candidate phrase.
    'surface_damage': (r'سطح|کف|ناهمواری|چاله', r'ناهمواری|خرابی (?:سطح|کف|پیاده رو)|شکستگی (?:کف|کفپوش)|چاله'),
    'obstruction': (r'مانع|موانع|سد معبر|مسدود', r'سد معبر|مانع (?:عبور|حرکت)|مسیر (?:را )?مسدود|مسدود شدن (?:راه|مسیر)'),
    'parked_motorcycle': (r'موتور', r'موتور ?سیکلت(?: های?)? پارک شده|پارک موتور ?سیکلت'),
    'narrow_width': (r'عرض|باریک', r'محدودیت عرض|(?:پیاده رو|مسیر) باریک|کاهش عرض|'
                     r'عرض(?: موثر| مؤثر| آزاد)?(?: پیاده رو| مسیر)?(?: را)? (?:بسیار )?(?:محدود|کم|کاهش|ناکافی)'),
    'sparse_greenery': (r'گیاه|درخت|سبز', r'کمبود پوشش گیاهی|پوشش گیاهی (?:بسیار )?(?:محدودی?|اندک|ناچیز|کم|پراکنده)'),
    'ramp_issue': (r'رمپ', r'رمپ (?:خراب|مسدود|نامناسب)|فقدان رمپ'),
    'crossing_issue': (r'عبور|تقاطع|گذرگاه|خط کشی', r'عبور (?:از تقاطع )?دشوار|گذرگاه (?:عابر )?ناامن|خط کشی (?:ناقص|محو)'),
}
UNCERTAIN = re.compile(
    r'\b(?:هیچ|نیست\w*|ندار\w*|نبود\w*|نشد\w*|نکرد\w*|نمی\w*|نه|بدون|فاقد|عدم|'
    r'برطرف|رفع|نامشخص|نامعلوم|مبهم|غیر ?قابل|شاید|احتمال\w*|اگر|ممکن|ظاهرا|خارج از قاب)\b|[؟?]'
)


def normalize_fa(text):
    text = unicodedata.normalize('NFKC', text).translate(str.maketrans('كيى\u200c', 'کیی '))
    return ' '.join(re.sub(r'[\u0640\u064b-\u065f]', '', text).split())


def review_labels(text):
    """Return model excerpts for manual review. Unknown covers missing and conflicting clues."""
    parts = [text.get(field, '') for field in ('physical_fa', 'visual_fa')]
    if not any(parts):
        parts = [text.get('description_fa', '')]
    sentences = [s.strip() for part in parts for s in re.split(r'[.؛;!\n]|(?<=[؟?])', part) if s.strip()]
    normalized = [(s, normalize_fa(s)) for s in sentences]
    limits = [normalize_fa(text.get('unjudgeable_fa', ''))]
    limits.extend(s for _, s in normalized if UNCERTAIN.search(s))
    labels = {}
    for key, (topic, phrase) in ISSUES.items():
        pattern = re.compile(r'\b(?:' + phrase + r')\b')
        hits = [raw for raw, s in normalized if pattern.search(s)]
        ambiguous = any(re.search(topic, s) or pattern.search(s) for s in limits)
        candidate = hits and text.get('evidence_image_ids') and not ambiguous
        labels[key] = dict(status='candidate' if candidate else 'unknown', excerpts_fa=hits,
                           reviewer_decision=None)
    return labels


def review_report(document):
    run = document['run']
    if document.get('schema_version') != 1 or run.get('description_protocol') != 7:
        raise ValueError('Expected a point-text v7 results file.')
    points, partial = document['points'], document.get('partial_points', {})
    if points.keys() & partial.keys():
        raise ValueError('A point cannot be both complete and partial.')
    rows = []
    for point_id, point in sorted((points | partial).items()):
        if point['point_id'] != point_id or set(point['texts']) - set(PROMPT_LEVELS):
            raise ValueError(f'Invalid point ID or prompt level for {point_id}.')
        views = {view['image_id'] for view in point['views']}
        for level in PROMPT_LEVELS:
            result = point['texts'].get(level, {})
            refs = result.get('evidence_image_ids', [])
            if not isinstance(refs, list) or set(refs) - views:
                raise ValueError(f'Unknown image reference for {point_id}/{level}.')
            rows.append(dict(station_id=document['station_id'], point_id=point_id, level=level,
                             model=run['model']['name'], has_result=bool(result), evidence_image_ids=refs,
                             limits_fa=result.get('unjudgeable_fa', ''), labels=review_labels(result)))
    return dict(rule_version=1, manifest_sha256=run['manifest_sha256'], model=run['model'],
                bundle_point_count=document.get('bundle_point_count'), review=rows)


def mask_report(directory, vegetation, ignore):
    vegetation, ignore = set(vegetation), set(ignore)
    if not vegetation or vegetation & ignore or (vegetation | ignore) - set(range(256)):
        raise ValueError('Use disjoint 8-bit IDs with at least one vegetation class.')
    images = {}
    for path in sorted(directory.glob('*.png')):
        raw = path.read_bytes()
        with Image.open(BytesIO(raw), formats=['PNG']) as mask:
            if mask.format != 'PNG' or mask.mode not in ('L', 'P') or mask.n_frames != 1:
                raise ValueError(f'Expected a single grayscale or palette-index PNG for {path.name}.')
            # PNG IHDR bit depth. Pillow expands 2/4-bit grayscale, changing class IDs.
            if mask.mode == 'L' and raw[24] != 8:
                raise ValueError(f'Use 8-bit grayscale labels for {path.name}.')
            histogram = mask.histogram()
            green = sum(histogram[i] for i in vegetation)
            ignored = sum(histogram[i] for i in ignore)
            valid = sum(histogram) - ignored
            images[path.stem] = dict(mask_sha256=hashlib.sha256(raw).hexdigest(),
                                     valid_pixels=valid, ignored_pixels=ignored, vegetation_pixels=green,
                                     gvi_percent=100 * green / valid if valid else None)
    if not images:
        raise ValueError('No .png masks found in the input directory.')
    report = dict(vegetation_ids=sorted(vegetation), ignore_ids=sorted(ignore), images=images)
    provenance = directory / 'provenance.json'
    if provenance.exists():
        manifest = json.loads(provenance.read_text(encoding='utf-8'))
        if (manifest['version'] != 1 or not manifest['cohort_id']
                or images.keys() != manifest['images'].keys()
                or any(mask['mask_sha256'] != manifest['images'][iid]['mask_sha256']
                       for iid, mask in images.items())):
            raise ValueError('Mask set differs from segmentation provenance.')
        if max(vegetation) >= len(manifest['model']['labels']):
            raise ValueError('Vegetation class is not in the recorded model labels.')
        report.update(cohort_id=manifest['cohort_id'], model_sha256=manifest['model']['sha256'])
    return report


def greenery_associations(images, scores):
    """Compare all model/prompt cells on a common set of judgeable views."""
    predictions = scores['predictions']
    if scores['version'] != 1 or len(predictions) != 2 or set(predictions) != scores['identities'].keys():
        raise ValueError('Expected paired scores from run_validation_scores.py.')
    if scores.get('identity_check', 'verified') != 'verified':
        raise ValueError('The scoring run did not pass the final model identity check.')
    if 'retest' in scores and scores['retest'].get('status') != 'finished':
        raise ValueError('Use a finished retest pass.')
    shared = {iid for iid, mask in images.items() if mask['gvi_percent'] is not None}
    cells = {}
    for model, results in predictions.items():
        for level in PROMPT_LEVELS:
            values = {}
            for iid, levels in results.items():
                if level in levels:
                    rating = IndexRating.model_validate(levels[level]['vegetation_greenery'])
                    if rating.is_judgeable:
                        values[iid] = rating.score
            shared.intersection_update(values)
            cells[model, level] = values
    ids = sorted(shared)
    gvi = [images[iid]['gvi_percent'] for iid in ids]
    associations = []
    for (model, level), values in cells.items():
        ratings = [values[iid] for iid in ids]
        rho = None
        if len(ids) >= 5 and min(len(set(gvi)), len(set(ratings))) > 1:
            rho = float(spearmanr(gvi, ratings).statistic)
        associations.append(dict(model=model, level=level, rho=rho))
    return dict(cohort_id=scores['cohort_id'], image_ids=ids, sample_count=len(ids), spearman=associations)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)
    text = commands.add_parser('text', help='Prepare a human review queue from point-text v7.')
    text.add_argument('results', type=Path)
    gvi = commands.add_parser('gvi', help='Measure vegetation in user-supplied class masks.')
    gvi.add_argument('directory', type=Path)
    gvi.add_argument('--vegetation', nargs='+', required=True, type=int)
    gvi.add_argument('--ignore', nargs='*', required=True, type=int, help='List void IDs or leave empty to count all pixels.')
    gvi.add_argument('--scores', type=Path, help='Optional paired pilot or validation scores JSON.')
    args = parser.parse_args(argv)
    try:
        if args.command == 'text':
            report = review_report(json.loads(args.results.read_text(encoding='utf-8')))
        else:
            report = mask_report(args.directory, args.vegetation, args.ignore)
            if args.scores:
                scores = json.loads(args.scores.read_text(encoding='utf-8'))
                if 'cohort_id' in report and report['cohort_id'] != scores['cohort_id']:
                    raise ValueError('Different cohorts for segmentation and scoring.')
                report['greenery'] = greenery_associations(report['images'], scores)
    except (OSError, ValueError, KeyError, TypeError, AttributeError, Image.DecompressionBombError) as error:
        parser.error(f'Invalid evidence input: {error}')
    print(json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False))


if __name__ == '__main__':
    main()
