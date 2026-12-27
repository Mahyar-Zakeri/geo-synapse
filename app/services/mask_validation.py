# SPDX-License-Identifier: MIT
"""Freeze reference labels, then compare vegetation masks on the same pilot pixels."""
import argparse
from io import BytesIO
import json
from pathlib import Path
import re
from statistics import mean
from zipfile import BadZipFile, ZipFile

import numpy as np
from PIL import Image

from app.services.benchmark_service import digest
from app.services.retest_service import _pilot
from app.services.segment_masks import ModelSpec


GREEN = {4: 'tree', 9: 'grass', 17: 'plant', 66: 'flower', 72: 'palm'}


def pp_mobileseg_spec():
    """Reviewed PP-MobileSeg ADE20K export. Index other classes without renaming them."""
    return ModelSpec(
        name='srom5/pp-mobileseg-base-ade20k-onnx@3d2263fef56e6e9ad46292c76df5bde354ff9261',
        license='Apache-2.0', sha256='7ce5e6dd5ca4496bab5b995dc14b6c5218d48f75c0abbb5c90093473614c033f',
        width=512, height=512, mean=(.485, .456, .406), std=(.229, .224, .225),
        labels=[GREEN.get(i, f'ade20k-{i}') for i in range(150)]
    ).model_dump(mode='json')


def _files(directory):
    files = {}
    for path in directory.iterdir():
        if path.suffix.lower() == '.png':
            if path.suffix != '.png' or path.is_symlink() or not path.is_file():
                raise ValueError('Use ordinary mask files with lowercase .png suffix.')
            files[path.stem] = path
    if not files:
        raise ValueError('No PNG masks found.')
    return files


def _pixels(path, size, *, expected_sha=None, classes=None):
    raw = path.read_bytes()
    checksum = digest(raw)
    if expected_sha is not None and expected_sha != checksum:
        raise ValueError(f'Mask checksum mismatch for {path.name}.')
    with Image.open(BytesIO(raw), formats=['PNG']) as img:
        if img.size != size or img.mode != 'L' or img.n_frames != 1 or raw[24] != 8 or 'transparency' in img.info:
            raise ValueError(f'Expected one opaque 8-bit grayscale PNG of size {size}: {path.name}.')
        mask = np.asarray(img)
    if classes is None:
        if not np.isin(mask, [0, 1, 255]).all():
            raise ValueError('Reference values must be 0 (other), 1 (vegetation) or 255 (void).')
    elif mask.max() >= classes:
        raise ValueError('Prediction contains an unknown class.')
    return checksum, mask


def freeze(bundle, references, *, source, license, protocol, allow_subset=False):
    """Bind independently labeled PNGs to actual pilot JPEGs before examining predictions."""
    if any(not isinstance(s, str) or not s.strip() for s in (source, license, protocol)):
        raise ValueError('Document the reference source, license and annotation protocol.')
    cohort, manifest, images = _pilot(bundle)
    paths = _files(references)
    if (paths.keys() - images.keys() or (not allow_subset and paths.keys() != images.keys())
            or len({iid.casefold() for iid in images}) != len(images)):
        raise ValueError('Expected matching, unambiguous pilot image IDs for all reference masks.')
    rows = {}
    with ZipFile(bundle) as archive:
        if len(set(archive.namelist())) != len(archive.namelist()):
            raise ValueError('Duplicate pilot member.')
        for iid, path in sorted(paths.items()):
            view = images[iid]
            if not re.fullmatch(r'[A-Za-z0-9_-]{1,128}', iid) or view['path'] != f'images/{iid}.jpg':
                raise ValueError('Invalid image ID or path.')
            with Image.open(BytesIO(archive.read(view['path'])), formats=['JPEG']) as img:
                checksum, _ = _pixels(path, img.size)
                rows[iid] = dict(image_sha256=view['sha256'], width=img.width, height=img.height,
                                 reference_sha256=checksum)
    return dict(version=1, cohort_id=cohort, station_id=manifest['station_id'], source=source, license=license,
                protocol=protocol, images=rows, unannotated=sorted(images.keys() - paths.keys()))


def _ratio(a, b):
    return a / b if b else None


def _metrics(tp, fp, fn, tn, void):
    n = tp + fp + fn + tn
    return dict(tp=tp, fp=fp, fn=fn, tn=tn, void=void, valid_pixels=n,
                iou=_ratio(tp, tp + fp + fn), dice=_ratio(2 * tp, 2 * tp + fp + fn),
                precision=_ratio(tp, tp + fp), recall=_ratio(tp, tp + fn),
                reference_gvi_percent=_ratio(100 * (tp + fn), n),
                predicted_gvi_percent=_ratio(100 * (tp + fp), n),
                gvi_error_pp=_ratio(100 * (fp - fn), n))


def evaluate(bundle, references, predictions, vegetation):
    if references.resolve() == predictions.resolve():
        raise ValueError('Use separate prediction and reference directories.')
    raw = (references / 'reference.json').read_bytes()
    ref = json.loads(raw)
    expected = freeze(bundle, references, source=ref['source'], license=ref['license'],
                      protocol=ref['protocol'], allow_subset=True)
    if ref != expected:
        raise ValueError('Reference files or pilot changed since freezing.')
    provenance = (predictions / 'provenance.json').read_bytes()
    pred = json.loads(provenance)
    files = _files(predictions)
    if (pred['version'] != 1 or pred['cohort_id'] != ref['cohort_id'] or pred['station_id'] != ref['station_id']
            or files.keys() != pred['images'].keys()
            or files.keys() != ref['images'].keys() | set(ref['unannotated'])):
        raise ValueError('Prediction provenance must cover the same pilot.')
    model = ModelSpec.model_validate(pred['model'])
    if not vegetation or any(type(i) is not int or not 0 <= i < len(model.labels) for i in vegetation):
        raise ValueError('Supply vegetation IDs present in the recorded model labels.')
    vegetation = sorted(set(vegetation))
    rows = {}
    for iid, info in ref['images'].items():
        item = pred['images'][iid]
        if any(item[key] != info[key] for key in ('image_sha256', 'width', 'height')):
            raise ValueError(f'Prediction used a different image for {iid}.')
        size = info['width'], info['height']
        _, truth = _pixels(references / f'{iid}.png', size, expected_sha=info['reference_sha256'])
        if not isinstance(item['mask_sha256'], str):
            raise ValueError('Missing prediction checksum.')
        _, labels = _pixels(files[iid], size, expected_sha=item['mask_sha256'], classes=len(model.labels))
        green = np.isin(labels, vegetation)
        tp = int(np.sum(green & (truth == 1)))
        fp = int(np.sum(green & (truth == 0)))
        fn = int(np.sum(truth == 1)) - tp
        tn = int(np.sum(truth == 0)) - fp
        rows[iid] = _metrics(tp, fp, fn, tn, truth.size - tp - fp - tn - fn)
    totals = _metrics(*(sum(row[k] for row in rows.values()) for k in ('tp', 'fp', 'fn', 'tn', 'void')))
    errors = [row['gvi_error_pp'] for row in rows.values() if row['valid_pixels']]
    ious = [row['iou'] for row in rows.values() if row['iou'] is not None]
    summary = dict(images_with_valid_pixels=len(errors), images_with_nonempty_union=len(ious),
                   mean_iou=mean(ious) if ious else None, gvi_mae_pp=mean(map(abs, errors)) if errors else None,
                   gvi_bias_pp=mean(errors) if errors else None)
    return dict(version=1, cohort_id=ref['cohort_id'], station_id=ref['station_id'],
                model=model.name, model_sha256=model.sha256, model_license=model.license, runtime=pred['runtime'],
                source=ref['source'], license=ref['license'], protocol=ref['protocol'],
                reference_manifest_sha256=digest(raw), prediction_manifest_sha256=digest(provenance),
                vegetation_ids=vegetation, vegetation_labels=[model.labels[i] for i in vegetation],
                unannotated=ref['unannotated'], images=rows, pooled_pixels=totals, equal_images=summary)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='action', required=True)
    spec = commands.add_parser('spec', help='Write reviewed PP-MobileSeg settings without downloading the model.')
    spec.add_argument('output', type=Path)
    seal = commands.add_parser('freeze', help='Write reference.json alongside the annotation PNGs.')
    compare = commands.add_parser('evaluate', help='Check frozen inputs and compute paired pixel metrics.')
    for sub in (seal, compare):
        sub.add_argument('bundle', type=Path)
        sub.add_argument('references', type=Path)
    for key in ('source', 'license', 'protocol'):
        seal.add_argument(f'--{key}', required=True)
    seal.add_argument('--allow-subset', action='store_true')
    compare.add_argument('predictions', type=Path)
    compare.add_argument('--vegetation', nargs='+', type=int, required=True)
    compare.add_argument('--output', type=Path)
    args = parser.parse_args(argv)
    try:
        if args.action == 'spec':
            result = pp_mobileseg_spec()
        elif args.action == 'freeze':
            args.output = args.references / 'reference.json'
            result = freeze(args.bundle, args.references, source=args.source, license=args.license,
                            protocol=args.protocol, allow_subset=args.allow_subset)
        else:
            result = evaluate(args.bundle, args.references, args.predictions, args.vegetation)
        data = json.dumps(result, indent=2, ensure_ascii=False, allow_nan=False)
        if args.output:
            with args.output.open('x', encoding='utf-8') as stream:
                stream.write(data + '\n')
        else:
            print(data)
    except (OSError, BadZipFile, ValueError, KeyError, TypeError, AttributeError, Image.DecompressionBombError) as error:
        parser.error(str(error))


if __name__ == '__main__':
    main()
