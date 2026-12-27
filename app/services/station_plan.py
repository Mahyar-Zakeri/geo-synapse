# SPDX-License-Identifier: MIT
"""Reproducible station shortlists. Locations are candidates, not verified entrances."""
import argparse
import csv
import hashlib
import json
import math
import re
from collections import Counter, defaultdict
from itertools import combinations
from pathlib import Path
from statistics import median

from app.services.sampling_service import haversine_distance

SNAPSHOTS = {
    'metro': (
        'mostafa-kheibary/tehran-metro-data', '28090ddc1f93e1ff381187d53fa837fe49996d34',
        '3d6fd11ac21440e877dde7bafb7f98b9086453e301d8c7ef04db9f54ea1ed750'),
    'bus': (
        'mosayeb-a/tehran-bus-data', '41e970fd2ede9d9be55d99b84cf363dd36aa06a0',
        '64c67d8ba9a68eb66eec7340f3b799df70ee005ce5ea09ab74eb92654dd3cef3'),
}
MODES = ('metro', 'brt')
# Study window only. This does not represent the municipality boundary.
WINDOW = (35.55, 51.15, 35.85, 51.60)
PILOT = (35.7012551, 51.4052694)


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, allow_nan=False).encode()).hexdigest()


def open_stations(metro_file, bus_file):
    """Use the two pinned ODbL datasets without executing external code."""
    datasets, sources = {}, {}
    for kind, file in [('metro', metro_file), ('bus', bus_file)]:
        repo, rev, checksum = SNAPSHOTS[kind]
        raw = Path(file).read_bytes()
        if hashlib.sha256(raw).hexdigest() != checksum:
            raise ValueError(f'{kind} does not match the pinned snapshot')
        datasets[kind] = json.loads(raw)
        sources[kind] = dict(source=f'https://github.com/{repo}/blob/{rev}/data/stations.json',
                             sha256=checksum, records=len(datasets[kind]), license='ODbL-1.0')
    rows = []
    for key, item in datasets['metro'].items():
        rows.append(dict(id=key, type='metro', name_fa=item['translations']['fa'],
                         lat=item['latitude'], lon=item['longitude'], disabled=item['disabled'],
                         line=','.join(map(str, item['lines']))))
    for key, item in datasets['bus'].items():
        lines = sorted({p['line'] for p in item['positions'] if 101 <= p['line'] <= 110})
        if lines:
            rows.append(dict(id=key, type='brt', name_fa=item['name'], line=','.join(map(str, lines)),
                             lat=float(item['latitude']), lon=float(item['longitude'])))
    sources['bus']['daytime_brt_records'] = len(rows) - len(datasets['metro'])
    return rows, sources


def inventory(rows):
    points = {(r['lat'], r['lon']) for r in rows}
    counts = Counter((r['type'], r['lat'], r['lon']) for r in rows)
    return dict(records=len(rows), by_mode=dict(Counter(r['type'] for r in rows)),
                unique_coordinates=len(points), same_mode_coordinate_repeats=len(rows) - len(counts),
                shared_coordinates=len(counts) - len(points), sha256_normalized=digest(sorted(map(digest, rows))))


def built_in():
    from app.api.routes import get_transit_stations
    rows = get_transit_stations()
    other = Path(__file__).resolve().parents[2] / 'data/tehran_transit.json'
    return rows, {'dashboard': inventory(rows), 'comparison_only': inventory(json.loads(other.read_bytes())),
                  'license': 'unspecified in upstream station lists, local analysis only'}


def _distance(a, b):
    return haversine_distance(a['lat'], a['lon'], b['lat'], b['lon'])


def _clusters(rows, radius):
    """Deterministic greedy complete-link clusters, no transitive chains."""
    groups = defaultdict(list)
    for r in sorted(rows, key=lambda x: (x['lat'], x['lon'], x['id'])):
        name = re.sub(r'[\s\u200c]+', '', r['name_fa'].translate(str.maketrans('كيى', 'کیی')))
        key = r['type'], name
        for group in groups[key]:
            if all(_distance(r, member) <= radius for member in group):
                group.append(r)
                break
        else:
            groups[key].append([r])
    return [group for bucket in groups.values() for group in bucket]


def _representative(group):
    anchor = min(group, key=lambda a: (sum(_distance(a, b) for b in group), a['id']))
    ids = sorted(r['id'] for r in group)
    mode = anchor['type']
    return dict(candidate_id=mode + '-' + digest(ids)[:16], mode=mode, name_fa=anchor['name_fa'],
                lat=anchor['lat'], lon=anchor['lon'], lines=' | '.join(sorted({r['line'] for r in group})),
                members=len(ids), source_ids=json.dumps(ids, ensure_ascii=False), status='reserve',
                quadrant=None, rank=None, selection_probability=None, nearest_selected_m=None)


def _allocate(sizes, n):
    if type(n) is not int or not len(sizes) <= n <= sum(sizes.values()) or not sizes:
        raise ValueError('per-mode quota must cover each occupied quadrant and fit the eligible frame')
    allocations = dict.fromkeys(sorted(sizes), 1)
    for _ in range(n - len(sizes)):
        available = [q for q in allocations if allocations[q] < sizes[q]]
        target = max(available, key=lambda q: sizes[q] * n - allocations[q] * sum(sizes.values()))
        allocations[target] += 1
    return allocations


def _sensitivity(population):
    """Planning scenarios for one mean difference per station under SRS without replacement."""
    scenarios = []
    for sd in (0.25, 0.5, 1.0):
        for half_width in (0.1, 0.2):
            n0 = (1.96 * sd / half_width)**2
            scenarios.append(dict(assumed_sd=sd, target_half_width=half_width,
                                  stations=math.ceil(population * n0 / (population - 1 + n0))))
    return scenarios


def plan(rows, *, per_mode=5, seed=42, bounds=WINDOW, pilot_buffer_m=600, group_m=100):
    south, west, north, east = bounds
    if not (-90 <= south < north <= 90 and -180 <= west < east <= 180):
        raise ValueError('bad study window')
    if not (0 <= pilot_buffer_m <= 100000 and 0 <= group_m <= 500):
        raise ValueError('invalid pilot buffer or grouping threshold')
    seen, kept, dropped = {}, [], []
    for r in rows:
        mode, lat, lon = r['type'], r['lat'], r['lon']
        if (mode not in MODES or type(lat) not in (int, float) or type(lon) not in (int, float)
                or not (-90 <= lat <= 90 and -180 <= lon <= 180)):
            raise ValueError('invalid mode or coordinate')
        if not all(isinstance(r[k], str) and r[k].strip() for k in ('name_fa', 'line')):
            raise ValueError('invalid name or line')
        sid = r.get('id', digest(r)[:20])
        if not isinstance(sid, str) or not sid.strip():
            raise ValueError('missing source id')
        key = mode, sid
        if key in seen:
            if seen[key] != r:
                raise ValueError('conflicting source id')
            reason = 'repeat'
        elif r.get('disabled'):
            reason = 'disabled_in_source'
        elif not (south <= lat <= north and west <= lon <= east):
            reason = 'outside_window'
        elif pilot_buffer_m and haversine_distance(lat, lon, *PILOT) <= pilot_buffer_m:
            reason = 'pilot_buffer'
        else:
            reason = None
        seen[key] = r
        if reason:
            dropped.append(dict(mode=mode, source_id=sid, reason=reason))
        else:
            kept.append(dict(r, id=sid))

    candidates = sorted(map(_representative, _clusters(kept, group_m)), key=lambda a: a['candidate_id'])
    for a, b in combinations(candidates, 2):
        if a['mode'] == b['mode'] and _distance(a, b) <= 25:
            a['status'] = b['status'] = 'review_nearby'
    eligible = [a for a in candidates if a['status'] == 'reserve']
    if not eligible:
        raise ValueError('empty eligible frame')
    lat0, lon0 = (median(r[k] for r in eligible) for k in ('lat', 'lon'))
    for r in eligible:
        r['quadrant'] = ('N' if r['lat'] >= lat0 else 'S') + ('E' if r['lon'] >= lon0 else 'W')
    modes = {}
    for mode in MODES:
        subset = [r for r in eligible if r['mode'] == mode]
        sizes = Counter(r['quadrant'] for r in subset)
        quotas = _allocate(sizes, per_mode)
        for quadrant, quota in quotas.items():
            pool = [r for r in subset if r['quadrant'] == quadrant]
            order = sorted(pool, key=lambda r: digest([seed, r['candidate_id']]))
            for rank, row in enumerate(order, 1):
                row.update(rank=rank, selection_probability=quota / len(pool))
                if rank <= quota:
                    row['status'] = 'selected'
        sample = [r for r in subset if r['status'] == 'selected']
        for r in subset:
            r['nearest_selected_m'] = round(min(_distance(r, s) for s in sample), 1)
        by_mode = [r for r in kept if r['type'] == mode]
        modes[mode] = dict(
            screened_rows=len(by_mode),
            cluster_counts_by_threshold_m={str(m): len(_clusters(by_mode, m))
                                           for m in sorted({0, 50, 100, 150, 200, group_m})},
            held_for_review=sum(r['mode'] == mode and r['status'] == 'review_nearby' for r in candidates),
            eligible=len(subset), counts=dict(sizes), quotas=quotas, selected=len(sample),
            median_nearest_selected_m=median(r['nearest_selected_m'] for r in subset),
            max_nearest_selected_m=max(r['nearest_selected_m'] for r in subset),
            precision_scenarios_srs=_sensitivity(len(subset)))
    selected = [r for r in candidates if r['status'] == 'selected']
    near_pairs = [[a['candidate_id'], b['candidate_id']] for a, b in combinations(selected, 2)
                  if _distance(a, b) <= 600]
    return dict(protocol='station-plan-v1', seed=seed, per_mode=per_mode, bounds=list(bounds),
                pilot_center=list(PILOT), pilot_buffer_m=pilot_buffer_m, group_m=group_m,
                median_center=[lat0, lon0], selected_pairs_within_600m=near_pairs,
                inventory=inventory(rows), modes=modes, candidates=candidates,
                excluded=sorted(dropped, key=lambda r: (r['mode'], r['source_id'], r['reason'])))


def _safe_cell(value):
    if isinstance(value, str) and value.lstrip(' \t\n\r\ufeff').startswith(('=', '+', '-', '@')):
        return "'" + value
    return value


def export(report, out):
    folder = Path(out)
    folder.mkdir(parents=True, exist_ok=False)
    def dump(filename, obj):
        (folder / filename).write_text(json.dumps(obj, ensure_ascii=False, indent=2, allow_nan=False) + '\n',
                                       encoding='utf-8')
    candidates = report['candidates']
    dump('plan.json', report)
    dump('candidates.geojson', dict(type='FeatureCollection', sources=report['sources'], features=[
        dict(type='Feature', id=r['candidate_id'], properties=r,
             geometry=dict(type='Point', coordinates=[r['lon'], r['lat']])) for r in candidates]))
    with (folder / 'candidates.csv').open('w', newline='', encoding='utf-8-sig') as f:
        writer = csv.writer(f)
        writer.writerow(candidates[0].keys())
        for row in candidates:
            writer.writerow([_safe_cell(row[k]) for k in candidates[0]])
    summary = ['# فهرست پیشنهادی برای بازدید', '',
               'این نقاط مرکز تقریبی هستند. ورودی‌ها، کیفیت مسیر و وجود عکس هنوز تأیید نشده‌اند.', '',
               '| شیوه | نام | ربع | شناسه |', '|---|---|---|---|']
    for r in candidates:
        if r['status'] == 'selected':
            name = re.sub(r'[^\w\u200c\s()،.-]', '', r['name_fa'])
            summary.append(f"| {r['mode']} | {' '.join(name.split())} | {r['quadrant']} | {r['candidate_id']} |")
    for mode, info in report['modes'].items():
        summary.extend(['', f"در گروه {mode} از {info['eligible']} نامزد، {info['selected']} مورد انتخاب شد. "
                        f"بیشترین فاصلهٔ مستقیم تا نزدیک‌ترین نمونهٔ همین گروه {info['max_nearest_selected_m']} متر است."])
    summary.extend(['', 'فاصلهٔ مستقیم، شاخص دسترسی عابر نیست. طرح برای برآورد دقت مدل به دادهٔ پایلوت نیاز دارد.',
                    '', '## منابع', ''])
    if 'metro' in report['sources']:
        for item in report['sources'].values():
            summary.append(f"- [{item['source'].split('/blob/')[0]}]({item['source']}) · "
                           "[ODbL 1.0](https://opendatacommons.org/licenses/odbl/1-0/)")
    else:
        summary.append('فهرست محلی داشبورد با مجوز نامشخص. فقط برای بررسی داخلی استفاده شود.')
    (folder / 'summary-fa.md').write_text('\n'.join(summary) + '\n', encoding='utf-8')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--metro', type=Path)
    parser.add_argument('--bus', type=Path)
    parser.add_argument('--built-in', action='store_true')
    parser.add_argument('--bounds', type=float, nargs=4, default=WINDOW, metavar=('S', 'W', 'N', 'E'))
    parser.add_argument('--pilot-buffer-m', type=float, default=600)
    parser.add_argument('--group-m', type=float, default=100)
    parser.add_argument('--seed', type=int, default=42)
    parser.add_argument('--per-mode', type=int, default=5)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    if args.built_in and not (args.metro or args.bus):
        rows, sources = built_in()
    elif args.metro and args.bus and not args.built_in:
        rows, sources = open_stations(args.metro, args.bus)
    else:
        parser.error('pass --metro FILE --bus FILE together or use --built-in alone')
    report = plan(rows, per_mode=args.per_mode, seed=args.seed, bounds=args.bounds,
                  pilot_buffer_m=args.pilot_buffer_m, group_m=args.group_m)
    report['sources'] = sources
    export(report, args.output)
    print(json.dumps({k: v['selected'] for k, v in report['modes'].items()}))


if __name__ == '__main__':
    main()
