"""Fixed-cohort evaluation of both Qwen models with the same three scoring prompts."""
import hashlib
import json
from collections import defaultdict
from statistics import mean, median
from tempfile import SpooledTemporaryFile
from zipfile import ZipFile

from app.models.evaluation import EvaluationOutput, PROMPT_LEVELS
from app.prompts.rubrics import INDICES_METADATA
from app.repository import HUMAN_GROUPS as GROUPS
from app.services.mllm_service import MODEL_SCHEMA, OLLAMA_OPTIONS, PROMPTS
from app.services.paired_effects import prompt_effects
from app.services.response_review import review_cells
from app.services.sampling_service import haversine_distance
from app.services.stats_service import (
    calculate_ordinal_krippendorff_alpha, calculate_prediction_metrics, calculate_quadratic_weighted_kappa,
)


MODELS = ('qwen3-vl:2b-instruct', 'qwen3-vl:8b-instruct')
QC_FIELDS = ('location_verified', 'privacy_checked', 'rights_confirmed')


def observation(image):
    review = image.get('review', {})
    return dict(source=image['source'], captured_at=image.get('captured_at'),
                sidewalk_absent=review.get('sidewalk_absent', False),
                reviewed_segment_id=review.get('reviewed_segment_id', ''))


def digest(content):
    return hashlib.sha256(content).hexdigest()


def eligible(image, split='validation'):
    capture = image.get('directed_capture')
    review = image.get('review', {})
    has_observation = (review.get('sidewalk_visible') is True) != (review.get('sidewalk_absent') is True)
    return ((not capture or capture['plan']['method'] == 'preview_heading')
            and image['review_status'] == 'ACCEPTED' and image['dataset_split'] == split
            and has_observation
            and all(review.get(field) is True for field in QC_FIELDS))


def check_validation_independence(service, station_id, images):
    service.repo.check_split(station_id, 'validation', images)
    service.repo.check_panel_history({image['image_id'] for image in images})


def survey_views(service, station_id, cohort_id=None):
    images = [image for image in service.images(station_id) if eligible(image)]
    if cohort_id is not None:
        manifest = service.repo.validation_cohort(station_id, cohort_id)
        if manifest.get('dataset_split', 'validation') != 'validation':
            raise ValueError('فقط مجموعهٔ مستقل اعتبارسنجی برای این فرم قابل استفاده است.')
        current = {image['image_id']: image for image in images}
        if not all(matches_frozen_view(view, current.get(view['image_id']), service.settings.upload_dir)
                   for view in manifest['images']):
            raise ValueError('مجموعهٔ ارزیابی تغییر کرده است. پیوند فرم را با پژوهشگر بررسی کنید.')
        images = [current[view['image_id']] for view in manifest['images']]
    elif not all(matches_frozen_view(None, image, service.settings.upload_dir) for image in images):
        raise ValueError('یکی از فایل‌های تصویر تغییر کرده یا در دسترس نیست. موضوع را با پژوهشگر بررسی کنید.')
    check_validation_independence(service, station_id, images)
    return images


def human_panels(service, station_id, frozen):
    panels = {group: defaultdict(dict) for group in GROUPS}
    for record in service.repo.evaluations(station_id):
        group, iid = record['evaluator_type'], record['image_id']
        if group in panels and iid in frozen:
            panels[group][iid][record['evaluator_id']] = record
    return panels


def panel_progress(cohort_id, frozen, panels):
    """Report response slots separately from the number of judgeable references."""
    groups = {}
    for group, images in panels.items():
        remaining = {iid: 3 - len(images.get(iid, {})) for iid in frozen}
        judgeable = {key: sum(len(raters) == 3 and all(score(r, key) is not None for r in raters.values())
                              for raters in images.values()) for key in (*INDICES_METADATA, 'overall_quality')}
        groups[group] = dict(remaining_by_image=remaining, remaining=sum(remaining.values()),
                             complete_images=sum(n == 0 for n in remaining.values()),
                             reference_images=judgeable)
    missing = sum(g['remaining'] for g in groups.values())
    both = sum(all(g['remaining_by_image'][iid] == 0 for g in groups.values()) for iid in frozen)
    return dict(cohort_id=cohort_id, image_count=len(frozen), required_per_image_per_group=3,
                remaining=missing, complete_images_both_groups=both, groups=groups,
                collection_complete=bool(frozen) and missing == 0)


def pilot_coverage(service, station_id, images, split='pilot'):
    """Keep the pilot layer stable and identify main-study features explicitly."""
    if split not in ('pilot', 'main'):
        raise ValueError('پوشش مکانی فقط برای پایلوت و مطالعهٔ اصلی است.')
    station = service.station(station_id)
    grouped = defaultdict(list)
    for image in images:
        if eligible(image, split):
            grouped[image['point_id']].append(image)
    features = []
    for point in service.registry.points(station_id):
        views = grouped[point['point_id']]
        headings = sorted({round(view['azimuth_heading'], 1) % 360 for view in views})
        cardinal = [angle for angle in (0, 90, 180, 270) if angle in headings]
        distance = haversine_distance(station['center_lat'], station['center_lon'], point['latitude'], point['longitude'])
        properties = dict(station_id=station_id, point_id=point['point_id'], geometry_status=point['geometry_status'],
                          distance_m=round(distance, 1), images=len(views), directions=len(headings),
                          sidewalk_views=sum(v.get('directed_capture', {}).get('plan', {}).get('method') == 'preview_heading' for v in views),
                          headings=','.join(f'{angle:g}' for angle in headings), cardinal_count=len(cardinal),
                          observed_absences=sum(v['review'].get('sidewalk_absent', False) for v in views),
                          assigned_views=sum(bool(v['review'].get('reviewed_segment_id')) for v in views),
                          field_photos=sum(v['source'] == 'FIELD_PHOTO' for v in views),
                          unknown_dates=sum(not view.get('captured_at') for view in views),
                          sample_location_only=sum(view.get('camera_location_source') == 'sample_point' for view in views))
        if split == 'main':
            properties['dataset_split'] = split
        features.append(dict(type='Feature', properties=properties,
                             geometry=dict(type='Point', coordinates=[point['longitude'], point['latitude']])))
    return dict(type='FeatureCollection', features=features)


def build_benchmark_bundle(service, station_id, split='validation'):
    if split not in ('pilot', 'validation', 'main'):
        raise ValueError('گروه داده معتبر نیست.')
    station_images = service.images(station_id)
    images = sorted((image for image in station_images if eligible(image, split)),
                    key=lambda image: (image['point_id'], image['azimuth_heading'], image['image_id']))
    if not images:
        if split == 'pilot':
            raise ValueError('برای این ایستگاه عکس تأییدشده با برچسب پایلوت وجود ندارد.')
        if split == 'main':
            raise ValueError('برای این ایستگاه عکس تأییدشده با برچسب مطالعهٔ اصلی وجود ندارد.')
        raise ValueError('ابتدا تصاویر مستقل را در کنترل کیفیت تأیید و در گروه «اعتبارسنجی مدل» ثبت کنید.')
    if split == 'validation':
        check_validation_independence(service, station_id, images)
    manifest = dict(version=1, station_id=station_id, models=list(MODELS), prompts=PROMPTS,
                    schema=MODEL_SCHEMA, options={**OLLAMA_OPTIONS, 'temperature': 0}, images=[])
    if split in ('pilot', 'main'):
        manifest['dataset_split'] = split
        manifest['coverage'] = pilot_coverage(service, station_id, images, split)
    archive = SpooledTemporaryFile(max_size=8 * 1024 * 1024)
    try:
        with ZipFile(archive, 'w') as bundle:
            for image in images:
                try:
                    content = (service.settings.upload_dir / image['file_name']).read_bytes()
                except FileNotFoundError:
                    raise ValueError(f"فایل تصویر {image['image_id']} در دسترس نیست.") from None
                if digest(content) != image['stored_sha256']:
                    raise ValueError(f"فایل تصویر {image['image_id']} تغییر کرده است.")
                path = f"images/{image['image_id']}.jpg"
                bundle.writestr(path, content)
                manifest['images'].append({key: image.get(key) for key in
                    ('image_id', 'point_id', 'azimuth_heading', 'panorama_id')} |
                    observation(image) | {'path': path, 'sha256': image['stored_sha256']})
            raw_manifest = json.dumps(manifest, ensure_ascii=False, sort_keys=True).encode('utf-8')
            cohort_id = digest(raw_manifest)
            bundle.writestr('validation-manifest.json', raw_manifest)
        service.repo.save_validation_cohort(cohort_id, station_id, manifest)
        archive.seek(0)
        return cohort_id, archive
    except BaseException:
        archive.close()
        raise


def score(record, key):
    if key == 'overall_quality':
        return record.get(key)
    value = record.get(key) or {}
    return value.get('score') if value.get('is_judgeable') else None


def metrics(reference, prediction, *, ordinal=False):
    result = calculate_prediction_metrics(reference, prediction)
    if ordinal:
        result['qwk'] = calculate_quadratic_weighted_kappa(reference, prediction)
    return result


def validated_cells(submission, manifest, frozen):
    """Validate model identities and scores against the fixed image set."""
    if submission.get('identity_check', 'verified') != 'verified':
        raise ValueError('بررسی نهایی هویت مدل‌ها ناقص بوده یا مدل حین اجرا تغییر کرده است.')
    if 'retest' in submission and (not isinstance(submission['retest'], dict)
                                   or submission['retest'].get('status') != 'finished'):
        raise ValueError('این تکرار هنوز تمام نشده یا مشخصات مدل حین اجرا تغییر کرده است.')
    identities = submission.get('identities')
    predictions = submission.get('predictions')
    if not isinstance(identities, dict) or set(identities) != set(manifest['models']) or not all(
        isinstance(identity, dict) and all(isinstance(identity.get(field), str) and identity[field]
            for field in ('digest', 'runtime')) for identity in identities.values()
    ) or not isinstance(predictions, dict) or set(predictions) != set(manifest['models']):
        raise ValueError('مشخصات دو مدل در فایل کامل نیست.')
    cells = {}
    for model, images in predictions.items():
        if not isinstance(images, dict) or set(images) - frozen.keys():
            raise ValueError('فایل شامل امتیاز تصویری خارج از مجموعهٔ ثابت است.')
        for iid, levels in images.items():
            if not isinstance(levels, dict) or set(levels) - set(PROMPT_LEVELS):
                raise ValueError('سطح پرامپت در فایل امتیازها معتبر نیست.')
            for level, record in levels.items():
                try:
                    cells.setdefault((model, level), {})[iid] = EvaluationOutput.model_validate(record).model_dump()
                except ValueError:
                    raise ValueError(f'قالب امتیاز برای {iid}، مدل {model} و پرامپت {level} معتبر نیست.') from None
    return cells


def matches_frozen_view(image, present, upload_dir):
    """Verify the current bytes, plus the frozen observation for cohort-bound forms."""
    if not present:
        return False
    if image is not None:
        if image['sha256'] != present['stored_sha256']:
            return False
        for field in ('point_id', 'azimuth_heading', 'panorama_id'):
            if image[field] != present.get(field):
                return False
        # Earlier bundles predate the explicit observation and segment fields.
        if not all(field not in image or image[field] == value for field, value in observation(present).items()):
            return False
    path = upload_dir / present['file_name']
    try:
        if not path.is_file():
            return False
        with path.open('rb') as stream:
            return hashlib.file_digest(stream, 'sha256').hexdigest() == present['stored_sha256']
    except OSError:
        return False


def benchmark_report(service, station_id, submission, split='validation'):
    if not isinstance(submission, dict) or submission.get('version') != 1:
        raise ValueError('فایل خروجی امتیازدهی معتبر نیست.')
    cohort_id = submission.get('cohort_id')
    if not isinstance(cohort_id, str):
        raise ValueError('شناسهٔ بسته در فایل وجود ندارد.')
    manifest = service.repo.validation_cohort(station_id, cohort_id)
    if (split not in ('pilot', 'validation', 'main') or manifest.get('dataset_split', 'validation') != split
            or submission.get('dataset_split', split) != split):
        raise ValueError('فایل امتیاز را در بخش مربوط به خودش باز کنید (پایلوت، اعتبارسنجی یا مطالعهٔ اصلی).')
    frozen = {image['image_id']: image for image in manifest['images']}
    current = {image['image_id']: image for image in service.images(station_id) if eligible(image, split)}
    for iid, image in frozen.items():
        if not matches_frozen_view(image, current.get(iid), service.settings.upload_dir):
            raise ValueError('یکی از تصاویر ثابت تغییر کرده یا از گروه داده خارج شده است. وضعیت آن را در کنترل کیفیت بررسی کنید.')
    cells = validated_cells(submission, manifest, frozen)
    identities, predictions = submission['identities'], submission['predictions']
    # An old file can be read, but a missing end-of-run check cannot be inferred.
    end_check = ('legacy_unknown' if submission.get('resumed_legacy') or
                 ('identity_check' not in submission and 'retest' not in submission) else 'verified')
    if split in ('pilot', 'main'):
        service.repo.check_split(station_id, split, list(frozen.values()))
        return dict(cohort_id=cohort_id, dataset_split=split, identities=identities, manifest=manifest,
                    identity_check=end_check, response_review=review_cells(cells),
                    scores=predictions, errors=submission.get('errors', {}),
                    completed=sum(len(records) for records in cells.values()),
                    indicators={key: pilot_indicator(frozen, cells, key) for key in (*INDICES_METADATA, 'overall_quality')})
    check_validation_independence(service, station_id, [current[iid] for iid in frozen])
    human = human_panels(service, station_id, frozen)
    progress = panel_progress(cohort_id, frozen, human)
    return {
        'cohort_id': cohort_id, 'manifest': manifest, 'identities': identities,
        'panel_status': progress, 'identity_check': end_check, 'response_review': review_cells(cells),
        'human_complete_images': {group: g['complete_images'] for group, g in progress['groups'].items()},
        'scores': predictions,
        'errors': submission.get('errors', {}),
        'groups': {group: {key: compare_indicator(frozen, manifest['models'], cells, images, key)
                           for key in (*INDICES_METADATA, 'overall_quality')}
                   for group, images in human.items()},
    }


def mixed_segment_points(views):
    segments = defaultdict(set)
    for view in views:
        segments[view['point_id']].add(view.get('reviewed_segment_id') or '')
    return sorted(pid for pid, choices in segments.items() if len(choices) > 1)


def common_directions(frozen, common, excluded):
    by_point = defaultdict(lambda: defaultdict(list))
    excluded = set(excluded)
    for iid in common:
        view = frozen[iid]
        # Keep image comparisons, but avoid averaging opposing or partially assigned sidewalks.
        if view['point_id'] in excluded:
            continue
        by_point[view['point_id']][round(view['azimuth_heading'], 1) % 360].append(iid)
    return by_point


def point_mean(directions, values):
    return mean(mean(values[iid] for iid in ids) for ids in directions.values())


def four_directions(by_point):
    cardinal = (0, 90, 180, 270)
    return {point: {angle: directions[angle] for angle in cardinal} for point, directions in by_point.items()
            if set(cardinal) <= directions.keys()}


def omit_direction(full_four, values, heading):
    return [point_mean({angle: ids for angle, ids in directions.items() if angle != heading}, values)
            for directions in full_four.values()]


def pilot_indicator(frozen, cells, key):
    conditions = [(model, level) for model in MODELS for level in PROMPT_LEVELS]
    scores = {condition: {iid: score(record, key) for iid, record in cells.get(condition, {}).items()}
              for condition in conditions}
    common = [iid for iid in frozen if all(values.get(iid) is not None for values in scores.values())]
    excluded = mixed_segment_points(frozen.values())
    by_point = common_directions(frozen, common, excluded)
    full_four = four_directions(by_point)
    coverage = []
    for (model, level), values in scores.items():
        full = [point_mean(directions, values) for directions in full_four.values()]
        omission = {}
        for heading in (0, 90, 180, 270):
            reduced = omit_direction(full_four, values, heading)
            omission[heading] = calculate_prediction_metrics(full, reduced)['mae']
        coverage.append(dict(model=model, level=level, completed=len(values), omit_heading=omission,
                             judgeable=sum(value is not None for value in values.values())))
    comparisons = [(level, (MODELS[0], level), (MODELS[1], level)) for level in PROMPT_LEVELS]
    comparisons.extend((model, (model, 'BASE'), (model, 'EXPERT')) for model in MODELS)
    pairs = {}
    for label, first, second in comparisons:
        left, right = scores[first], scores[second]
        summary = metrics([left[iid] for iid in common], [right[iid] for iid in common], ordinal=True)
        summary['higher'] = sum(right[iid] > left[iid] for iid in common)
        summary['lower'] = sum(right[iid] < left[iid] for iid in common)
        summary['equal'] = len(common) - summary['higher'] - summary['lower']
        points = {}
        for point_id, directions in by_point.items():
            if len(directions) < 2:
                continue
            left_mean = point_mean(directions, left)
            right_mean = point_mean(directions, right)
            points[point_id] = dict(left_score=left_mean, right_score=right_mean,
                                    gap=abs(left_mean - right_mean), delta=right_mean - left_mean)
        pairs[label] = dict(left=first, right=second, points=points, image=summary,
                            mean_point_gap=mean(point['gap'] for point in points.values()) if points else None)
    return dict(common_image_ids=common, mixed_segment_points=excluded, used_headings={pid: sorted(group) for pid, group in by_point.items()},
                coverage=coverage, cardinal_points=sorted(full_four), pairs=pairs)


def compare_indicator(frozen, models, cells, human, key):
    conditions = [(model, level) for model in models for level in PROMPT_LEVELS]
    ratings = {iid: [score(record, key) for record in raters.values()]
               for iid, raters in human.items() if len(raters) == 3}
    reference = {iid: median(values) for iid, values in ratings.items() if None not in values}
    scores = {condition: {iid: score(record, key) for iid, record in cells.get(condition, {}).items()}
              for condition in conditions}
    common = [iid for iid in frozen if iid in reference and all(scores[c].get(iid) is not None for c in conditions)]
    excluded = mixed_segment_points(frozen.values())
    by_point = common_directions(frozen, common, excluded)
    points = {point: directions for point, directions in by_point.items() if len(directions) >= 2}
    cardinal = (0, 90, 180, 270)
    full_four = four_directions(points)

    point_reference = [point_mean(directions, reference) for directions in points.values()]
    four_reference = [point_mean(directions, reference) for directions in full_four.values()]
    image_reference = [reference[iid] for iid in common]

    def condition_summary(model, level):
        prediction = scores[model, level]
        point_scores = [point_mean(directions, prediction) for directions in points.values()]
        four_scores = [point_mean(directions, prediction) for directions in full_four.values()]
        omission = {}
        for heading in cardinal:
            reduced_scores = omit_direction(full_four, prediction, heading)
            omission[heading] = {
                'sample_count': len(four_scores),
                'mean_absolute_score_change': mean(abs(a-b) for a, b in zip(four_scores, reduced_scores)) if four_scores else None,
                **metrics(four_reference, reduced_scores),
            }
        return dict(model=model, level=level, completed=len(prediction),
                    judgeable=sum(value is not None for value in prediction.values()),
                    image=metrics(image_reference, [prediction[iid] for iid in common], ordinal=True),
                    point=metrics(point_reference, point_scores), point_scores=dict(zip(points, point_scores)),
                    four_views=metrics(four_reference, four_scores), omit_heading=omission)

    return dict(prompt_effects=prompt_effects(frozen, scores, reference, models), mixed_segment_points=excluded,
        common_image_ids=common, reference_images=len(reference), human_median_scores=reference,
        human_point_scores=dict(zip(points, point_reference)),
        ordinal_alpha=calculate_ordinal_krippendorff_alpha(list(zip(*ratings.values()))),
        images_eligible=len(frozen), points_with_one_view=sum(len(directions) == 1 for directions in by_point.values()),
        used_headings={point: sorted(directions) for point, directions in points.items()},
        cardinal_points=sorted(full_four), conditions=[condition_summary(*condition) for condition in conditions])
