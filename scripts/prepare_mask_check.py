# SPDX-License-Identifier: MIT
"""Recreate segmentation-only controls from local, checksum-pinned public files."""
import argparse
from io import BytesIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile

import numpy as np
from PIL import Image

from app.models.evaluation import PROMPT_LEVELS
from app.services.benchmark_service import MODELS, digest
from app.services.mask_validation import freeze


# Digest of concatenated lowercase, hexadecimal source digests in the order below.
EXPECTED = {'tehran': 'c26014afc4f3feac4b1e73a8725463bace2f7f4bf9378d995fe98bce646a7318',
            'vegann': '9fbc507a440ef8b85af81ffce668975b5b4e7ca8d10af9199a7abd2d80b49b56'}


def prepare(name, sources, output):
    if output.exists() or output.is_symlink():
        raise FileExistsError('Use a new output directory.')
    if digest(''.join(digest(raw) for raw in sources).encode()) != EXPECTED[name]:
        raise ValueError('Source checksums or order changed. Use the original files in MASK_VALIDATION.md.')
    with TemporaryDirectory(dir=output.parent) as temporary:
        root = Path(temporary) / 'control'
        root.mkdir()
        bundle, references = root / 'control.zip', root / 'references'
        if name == 'vegann':
            references.mkdir()
        images = []
        with ZipFile(bundle, 'w') as archive:
            for i in range(6 if name == 'vegann' else 2):
                iid = f'{name}-{i}'
                path = f'images/{iid}.jpg'
                if name == 'vegann':
                    buffer = BytesIO()
                    with Image.open(BytesIO(sources[2 * i])) as image:
                        image.save(buffer, format='JPEG', quality=95, subsampling=0)
                    raw = buffer.getvalue()
                    with Image.open(BytesIO(sources[2 * i + 1])) as labels:
                        pixels = np.asarray(labels)
                        if not np.isin(pixels, [0, 255]).all():
                            raise ValueError('Unexpected VegAnn annotation values.')
                        Image.fromarray(pixels // 255).save(references / f'{iid}.png')
                else:
                    raw = sources[i]
                archive.writestr(path, raw)
                images.append(dict(image_id=iid, path=path, sha256=digest(raw)))
            manifest = dict(version=1, station_id=name, dataset_split='pilot', models=list(MODELS),
                            prompts=dict.fromkeys(PROMPT_LEVELS, 'segmentation only'), images=images)
            archive.writestr('validation-manifest.json', json.dumps(manifest))
        if name == 'vegann':
            record = freeze(bundle, references,
                            source='Madec et al., VegAnn, HF ab6dd12a8c6b136376c57386e94a814bb13605c5 train 0:6',
                            license='CC BY 1.0, Zenodo 7636408',
                            protocol='VegAnn plant 255 -> 1; soil/residue 0 -> 0. Source PNG to JPEG Q95 4:4:4.')
            (references / 'reference.json').write_text(json.dumps(record), encoding='utf-8')
        root.rename(output)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    src = parser.add_mutually_exclusive_group(required=True)
    src.add_argument('--tehran', nargs=2, type=Path, help='Two original Commons JPEGs, numbered first.')
    src.add_argument('--vegann', type=Path, help='First Parquet shard of the pinned VegAnn dataset.')
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    try:
        if args.tehran:
            prepare('tehran', [p.read_bytes() for p in args.tehran], args.output)
        else:
            import pyarrow.parquet as pq
            rows = pq.ParquetFile(args.vegann).read_row_group(0, columns=['image', 'mask']).slice(0, 6)
            raw = [row[key]['bytes'] for row in rows.to_pylist() for key in ('image', 'mask')]
            prepare('vegann', raw, args.output)
    except (OSError, ImportError, ValueError, KeyError, TypeError) as error:
        parser.error(str(error))


if __name__ == '__main__':
    main()
