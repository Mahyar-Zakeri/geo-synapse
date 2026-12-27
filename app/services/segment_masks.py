# SPDX-License-Identifier: MIT
"""Run a reviewed, self-contained local ONNX segmentation model on a frozen pilot ZIP."""
import argparse
from io import BytesIO
import json
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from zipfile import BadZipFile, ZipFile

import numpy as np
from PIL import Image, __version__ as pillow_version
from pydantic import BaseModel, ConfigDict, Field, PositiveInt

from app.services.benchmark_service import digest
from app.services.retest_service import _pilot


class ModelSpec(BaseModel):
    model_config = ConfigDict(extra='forbid', allow_inf_nan=False)
    name: str = Field(min_length=1)
    license: str = Field(min_length=1)
    sha256: str = Field(pattern=r'^[a-f0-9]{64}$')
    width: PositiveInt = Field(le=4096)
    height: PositiveInt = Field(le=4096)
    mean: tuple[float, float, float]
    std: tuple[float, float, float]
    labels: list[str] = Field(min_length=2, max_length=256)


def _check_embedded(message):
    """Inspect nested graphs and attributes without resolving any external tensors."""
    if message.DESCRIPTOR.full_name == 'onnx.TensorProto' and (message.external_data or message.data_location):
        raise ValueError('Use a single ONNX file with embedded weights.')
    for field, value in message.ListFields():
        if field.message_type:
            for child in value if field.is_repeated else [value]:
                _check_embedded(child)


def _session(raw):
    try:
        import onnx
        import onnxruntime as ort
        ort.disable_telemetry_events()
    except ImportError as error:
        raise ValueError('Install requirements-segmentation.txt to run local inference.') from error
    graph = onnx.load_model_from_string(raw)
    _check_embedded(graph)
    onnx.checker.check_model(graph)
    session = ort.InferenceSession(raw, providers=['CPUExecutionProvider'])
    if len(session.get_inputs()) != 1 or len(session.get_outputs()) != 1:
        raise ValueError('Expected one RGB tensor input and one class-logit output.')
    return session, dict(onnx=onnx.__version__, onnxruntime=ort.__version__,
                         numpy=np.__version__, pillow=pillow_version, device='CPU')


def _predict(session, spec, image):
    resized = image.convert('RGB').resize((spec.width, spec.height), Image.Resampling.BILINEAR)
    pixels = np.asarray(resized, dtype=np.float32) / 255
    normalized = (pixels - np.asarray(spec.mean, dtype=np.float32)) / np.asarray(spec.std, dtype=np.float32)
    tensor = np.ascontiguousarray(normalized.transpose(2, 0, 1)[None])
    logits, = session.run(None, {session.get_inputs()[0].name: tensor})
    if (logits.ndim != 4 or logits.shape[:2] != (1, len(spec.labels)) or min(logits.shape[2:]) < 1
            or logits.dtype != np.float32 or not np.isfinite(logits).all()):
        raise ValueError('Expected finite float32 logits with shape [1, classes, height, width].')
    # Upsample scores before selecting the class. Keep only two full-resolution planes in memory.
    best = np.full((image.height, image.width), -np.inf, dtype=np.float32)
    mask = np.zeros(best.shape, dtype=np.uint8)
    for index, plane in enumerate(logits[0]):
        scores = np.asarray(Image.fromarray(plane).resize(image.size, Image.Resampling.BILINEAR))
        mask[scores > best] = index
        np.maximum(best, scores, out=best)
    return Image.fromarray(mask)


def segment(bundle, model, config, output):
    if output.exists() or output.is_symlink():
        raise FileExistsError('Choose a new mask directory.')
    spec = ModelSpec.model_validate_json(config.read_bytes())
    if min(spec.std) <= 0 or any(not label.strip() for label in spec.labels):
        raise ValueError('Provide positive standard deviations and nonempty class names.')
    raw = model.read_bytes()
    if digest(raw) != spec.sha256:
        raise ValueError('Model checksum mismatch.')
    cohort, manifest, images = _pilot(bundle)
    if len({iid.casefold() for iid in images}) != len(images):
        raise ValueError('Ambiguous case-insensitive image IDs.')
    for iid, view in images.items():
        if not re.fullmatch(r'[A-Za-z0-9_-]{1,128}', iid) or view['path'] != f'images/{iid}.jpg':
            raise ValueError('Invalid pilot image ID or path.')
    with ZipFile(bundle) as archive, TemporaryDirectory(dir=output.parent) as temporary:
        members = archive.namelist()
        if (len(members) != len(images) + 1 or
                set(members) != {'validation-manifest.json', *(v['path'] for v in images.values())}
                or digest(archive.read('validation-manifest.json')) != cohort):
            raise ValueError('Pilot ZIP members differ from the frozen manifest.')
        session, runtime = _session(raw)
        report = dict(version=1, cohort_id=cohort, station_id=manifest['station_id'], model=spec.model_dump(),
                      runtime=runtime, input='RGB/255, bilinear, NCHW', output='bilinear logits then argmax',
                      images={})
        stage = Path(temporary) / 'masks'
        stage.mkdir()
        for iid, view in images.items():
            data = archive.read(view['path'])
            if digest(data) != view['sha256']:
                raise ValueError(f'Pilot image changed: {iid}')
            with Image.open(BytesIO(data), formats=['JPEG']) as image:
                mask = _predict(session, spec, image)
            path = stage / f'{iid}.png'
            mask.save(path)
            report['images'][iid] = dict(image_sha256=view['sha256'], mask_sha256=digest(path.read_bytes()),
                                         width=mask.width, height=mask.height)
        (stage / 'provenance.json').write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding='utf-8')
        stage.rename(output)
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('bundle', type=Path, help='GeoSynapse pilot scoring ZIP.')
    parser.add_argument('model', type=Path, help='Local, self-contained ONNX file.')
    parser.add_argument('config', type=Path, help='Reviewed model spec JSON with expected SHA-256.')
    parser.add_argument('output', type=Path, help='New directory for grayscale masks and provenance.')
    args = parser.parse_args(argv)
    try:
        report = segment(args.bundle, args.model, args.config, args.output)
    except (OSError, BadZipFile, ValueError, KeyError, TypeError, Image.DecompressionBombError) as error:
        parser.error(str(error))
    print(f"Saved {len(report['images'])} masks for cohort {report['cohort_id']}.")


if __name__ == '__main__':
    main()
