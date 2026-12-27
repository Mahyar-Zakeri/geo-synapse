# SPDX-License-Identifier: MIT
"""Optional, blinded visual audit alongside an unchanged GeoSynapse validation bundle."""
import argparse
import csv
import hashlib
import json
import re
from collections import Counter, defaultdict
from pathlib import Path
from statistics import median
from zipfile import BadZipFile, ZipFile

from scipy.stats import spearmanr

from app.repository import HUMAN_GROUPS
from app.services.benchmark_service import MODELS, digest
from app.services.paired_effects import _clusters

PROTOCOL = 'visible-fixtures-v1'
FEATURES = ('vegetation_greenery', 'route_legibility', 'vitality_activity', 'visible_fixtures')
OUTCOME = 'overall_visual_quality'
PANELS = {'FEATURES': FEATURES, **{group: (OUTCOME,) for group in HUMAN_GROUPS}}
BASE = ('protocol', 'cohort_id', 'panel', 'slot', 'view_alias', 'rater_alias', 'consent')
MANIFEST = 'validation-manifest.json'


def _frozen(bundle):
    with ZipFile(bundle) as archive:
        files = archive.namelist()
        if len(set(files)) != len(files) or MANIFEST not in files:
            raise ValueError('Missing manifest or duplicate ZIP member.')
        raw = archive.read(MANIFEST)
        cohort, data = digest(raw), json.loads(raw)
        if (not isinstance(data, dict) or type(data.get('version')) is not int or data['version'] != 1
                or data.get('dataset_split', 'validation') != 'validation' or 'coverage' in data
                or data.get('models') != list(MODELS) or not isinstance(data.get('station_id'), str)
                or not data['station_id'].strip() or not isinstance(data.get('images'), list) or not data['images']):
            raise ValueError('Choose a fixed GeoSynapse validation ZIP, never a pilot.')
        seen, hashes, views = set(), set(), {}
        for v in data['images']:
            iid = v['image_id']
            if (not isinstance(iid, str) or not re.fullmatch(r'[a-zA-Z0-9_-]{1,128}', iid)
                    or iid.casefold() in seen or v['path'] != f'images/{iid}.jpg'
                    or not isinstance(v['point_id'], str) or not v['point_id'].strip()
                    or v.get('panorama_id') is not None and not isinstance(v['panorama_id'], str)):
                raise ValueError('Invalid frame ID, path or grouping key.')
            with archive.open(v['path']) as image:
                checksum = hashlib.file_digest(image, 'sha256').hexdigest()
            if checksum != v['sha256'] or checksum in hashes:
                raise ValueError('Changed or repeated image content.')
            seen.add(iid.casefold())
            hashes.add(checksum)
            alias = 'V-' + digest((cohort + '/' + iid).encode())[:20]
            if alias in views:
                raise ValueError('Conflicting view aliases.')
            views[alias] = v
        if set(files) != {MANIFEST, *(v['path'] for v in views.values())}:
            raise ValueError('ZIP members differ from the manifest.')
    return cohort, views


def _sheets(folder):
    for panel, fields in PANELS.items():
        for slot in ('1', '2', '3'):
            yield panel, slot, fields, Path(folder) / f'{panel}-{slot}.csv'


def prepare(bundle, output):
    """Blank forms only. The local coordinator key contains no participant data."""
    cohort, views = _frozen(bundle)
    output = Path(output)
    output.mkdir(mode=0o700, parents=True, exist_ok=False)
    key = {alias: v['path'] for alias, v in views.items()}
    (output / 'private-view-key.json').write_text(json.dumps(key, indent=2), encoding='utf-8')
    for panel, slot, fields, path in _sheets(output):
        with path.open('x', newline='', encoding='utf-8-sig') as file:
            writer = csv.writer(file)
            writer.writerow(BASE + fields)
            for alias in sorted(views, key=lambda a: digest((panel + slot + a).encode())):
                writer.writerow([PROTOCOL, cohort, panel, slot, alias] + [''] * (2 + len(fields)))
    return cohort


def _collect(folder, cohort, views):
    ratings = {p: {k: defaultdict(list) for k in fields} for p, fields in PANELS.items()}
    key = json.loads((Path(folder) / 'private-view-key.json').read_bytes())
    if key != {alias: v['path'] for alias, v in views.items()}:
        raise ValueError('The coordinator key differs from the frozen views.')
    expected = {path.name for *_, path in _sheets(folder)}
    if {f.name for f in Path(folder).glob('*.csv')} != expected:
        raise ValueError('Expected the nine original CSV sheets, including blank sheets.')
    assigned = set()
    for panel, slot, fields, path in _sheets(folder):
        seen, owner = set(), None
        with path.open(newline='', encoding='utf-8-sig') as file:
            reader = csv.DictReader(file, strict=True)
            if reader.fieldnames != list(BASE + fields):
                raise ValueError(f'Changed columns in {path.name}.')
            for row in reader:
                alias = row['view_alias']
                if (None in row or None in row.values() or alias not in views or alias in seen
                        or [row[k] for k in BASE[:4]] != [PROTOCOL, cohort, panel, slot]):
                    raise ValueError(f'Sheet, cohort or view mismatch in {path.name}.')
                seen.add(alias)
                code = row['rater_alias'].strip()
                if not code and not row['consent'] and not any(row[k] for k in fields):
                    continue
                if (not re.fullmatch(r'[rR][a-zA-Z0-9]{5,15}', code) or row['consent'] != 'yes'
                        or code.upper() in assigned or owner not in (None, code.upper())):
                    raise ValueError('Use a distinct study code per sheet and record consent.')
                owner = code.upper()
                for field in fields:
                    value = row[field].strip()
                    if value not in ('', 'NA', '1', '2', '3', '4', '5'):
                        raise ValueError(f'Expected integer 1–5, NA or blank in {path.name}.')
                    if value:
                        ratings[panel][field][alias].append(None if value == 'NA' else int(value))
        if seen != views.keys():
            raise ValueError('Restore omitted rows and leave unanswered cells blank.')
        if owner:
            assigned.add(owner)
    return ratings


def _summarize(views, values):
    counts = Counter(value for ratings in values.values() for value in ratings)
    complete = {a: median(scores) for a, scores in values.items() if len(scores) == 3 and None not in scores}
    return dict(slots=3 * len(views), blank=3 * len(views) - sum(counts.values()),
                unjudgeable=counts[None], scored=sum(counts.values()) - counts[None],
                complete_views=len(complete), medians=complete)


def _association(clusters, feature, outcome, common):
    pairs = defaultdict(list)
    for alias in sorted(common):
        pairs[clusters[alias]].append((feature[alias], outcome[alias]))
    x, y = [[median(row[i] for row in values) for values in pairs.values()] for i in (0, 1)]
    if len(x) < 3:
        status = 'too_few_clusters'
    elif len(set(x)) < 2 or len(set(y)) < 2:
        status = 'constant_ranks'
    else:
        status = 'descriptive'
    rho = float(spearmanr(x, y).statistic) if status == 'descriptive' else None
    return dict(paired_views=len(common), missing_views=len(clusters) - len(common),
                paired_clusters=len(x), missing_clusters=len(set(clusters.values())) - len(x),
                rho=rho, status=status)


def audit(bundle, folder):
    cohort, views = _frozen(bundle)
    clusters = _clusters(views)  # Link the full frame before removing any unanswered view.
    panels = {panel: {key: _summarize(views, values) for key, values in fields.items()}
              for panel, fields in _collect(folder, cohort, views).items()}
    predictors = {k: v['medians'] for k, v in panels['FEATURES'].items()}
    all_four = set.intersection(*(set(values) for values in predictors.values()))
    groups = {}
    for group in HUMAN_GROUPS:
        outcome = panels[group][OUTCOME]['medians']
        groups[group] = {
            field: dict(paired=_association(clusters, x, outcome, x.keys() & outcome.keys()),
                        complete_case=_association(clusters, x, outcome, all_four & outcome.keys()))
            for field, x in predictors.items()
        }
    return dict(protocol=PROTOCOL, cohort_id=cohort, views=len(views), clusters=len(set(clusters.values())),
                slots_per_view_per_panel=3, panels=panels, associations=groups,
                participant_identity_verified=False, interpretation='descriptive_only')


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='operation', required=True)
    for name in ('prepare', 'report'):
        cmd = commands.add_parser(name)
        cmd.add_argument('bundle', type=Path)
        cmd.add_argument('directory', type=Path)
        if name == 'report':
            cmd.add_argument('output', type=Path)
    args = parser.parse_args(argv)
    try:
        if args.operation == 'prepare':
            prepare(args.bundle, args.directory)
        else:
            result = audit(args.bundle, args.directory)
            with args.output.open('x', encoding='utf-8') as out:
                json.dump(result, out, allow_nan=False, indent=2)
    except (BadZipFile, OSError, KeyError, TypeError, ValueError, csv.Error) as error:
        parser.error(str(error))


if __name__ == '__main__':
    main()
