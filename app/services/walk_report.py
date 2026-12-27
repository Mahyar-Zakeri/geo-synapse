# SPDX-License-Identifier: MIT
"""Screen contiguous low-scoring stretches of reviewed walking networks for field checks."""
import argparse
import json
from collections import defaultdict
from html import escape
from math import cos, fsum, isfinite, radians
from pathlib import Path

from app.models.evaluation import PROMPT_LEVELS
from app.services.benchmark_service import MODELS
from app.services.network_service import INDICATORS, Network, analyze_network


def _ends(p):
    # Distinct streets may cross at identical coordinates on different levels.
    # Only a shared graph node or the very same segment cut joins two spans.
    return tuple(('node', p[f'{key}_node']) if p[f'{key}_node'] is not None
                 else ('cut', p['segment_id'], p[f'{key}_m']) for key in ('start', 'end'))


def _components(spans, threshold):
    """Connected components in the subgraph of observed spans at or below threshold."""
    incident = defaultdict(list)
    for i, p in enumerate(spans):
        if p['score'] is not None and p['score'] <= threshold:
            for node in _ends(p):
                incident[node].append(i)
    visited = set()
    for node in list(incident):
        if node not in incident:
            continue
        stack, members = [node], []
        while stack:
            for i in incident.pop(stack.pop(), ()):
                if i not in visited:
                    visited.add(i)
                    members.append(spans[i])
                    stack.extend(_ends(spans[i]))
        yield members


def _screen(spans, radius, threshold, minimum_m, annotate):
    groups = []
    for n, members in enumerate(_components(spans, threshold), 1):
        length = fsum(p['length_m'] for p in members)
        group = dict(component_id=f'{radius}-{n}', length_m=length, candidate=length >= minimum_m,
                     segment_ids=sorted({p['segment_id'] for p in members}),
                     observed_mean=fsum(p['score'] * p['length_m'] for p in members) / length)
        groups.append(group)
        if annotate:
            for p in members:
                p.update(component_id=group['component_id'], component_m=length, candidate=group['candidate'],
                         review_class='candidate' if group['candidate'] else 'short')
    return dict(threshold=threshold, low_m=fsum(g['length_m'] for g in groups), component_count=len(groups),
                candidate_count=sum(g['candidate'] for g in groups),
                candidate_m=fsum(g['length_m'] for g in groups if g['candidate'])), groups


def analyze_walk(data, report=None, *, model=None, level=None, indicator='overall_quality',
                 threshold=2.0, alternatives=(1.5, 2.5), minimum_m=20.0, coverage_floor=0.7):
    """Postprocess network_service in memory so inputs from different runs cannot be mixed."""
    thresholds = sorted(set([threshold, *alternatives]))
    if not all(1 <= t <= 5 for t in thresholds):
        raise ValueError('Score thresholds must lie in [1, 5].')
    if not (0 < coverage_floor <= 1 and isfinite(minimum_m) and minimum_m > 0):
        raise ValueError('Expected 0 < coverage floor <= 1 and positive finite minimum length.')

    summary, layers = analyze_network(data, report, model=model, level=level, indicator=indicator)
    summary['screening'] = dict(threshold=threshold, thresholds=thresholds, minimum_m=minimum_m,
                                coverage_floor=coverage_floor)
    for row in summary['scenarios']:
        radius = row['radius_m']
        spans = sorted((feature['properties'] for feature in layers[radius]['features']),
                       key=lambda p: (p['segment_id'], p['start_m']))
        missing = fsum(p['length_m'] for p in spans if p['score'] is None)
        status = ('unrated' if not row['rated_m'] else
                  'low_coverage' if row['coverage'] < coverage_floor else 'reviewable')
        ready = status == 'reviewable'
        row.update(status=status, missing_m=missing, observed_mean=row['station_score'],
                   components=None, sensitivity=None)
        if not ready:
            row['station_score'] = None
        for p in spans:
            usable = ready and p['score'] is not None
            label = 'unrated' if p['score'] is None else 'observed' if ready else 'withheld'
            p.update(review_class=label, coverage=row['coverage'], coverage_status=status,
                     threshold=threshold, minimum_m=minimum_m, coverage_floor=coverage_floor,
                     component_id=None, component_m=None, candidate=False if usable else None)
        if ready:
            row['sensitivity'] = []
            for cutoff in thresholds:
                stats, groups = _screen(spans, radius, cutoff, minimum_m, cutoff == threshold)
                row['sensitivity'].append(stats)
                if cutoff == threshold:
                    row['components'] = groups
    network = Network.model_validate(data)
    summary['entrance_lonlat'] = {name: pos[::-1] for e in network.corridors
                                 for name, pos in ((e.from_node, e.vertices[0]), (e.to_node, e.vertices[-1]))
                                 if name in network.entrances}
    return summary, layers


# A local equirectangular preview uses one frame across all three scenarios.
# Distances are taken from the network, never from the preview projection.
def _projection(layers):
    coordinates = [xy for feature in layers[max(layers)]['features']
                   for xy in feature['geometry']['coordinates']]
    xs, ys = zip(*coordinates)
    lon, lat = (max(xs) + min(xs)) / 2, (max(ys) + min(ys)) / 2
    ratio = cos(radians(lat))
    scale = 400 / max((max(xs) - min(xs)) * ratio, max(ys) - min(ys), 1e-10)
    return lambda x, y: (220 + (x - lon) * ratio * scale, 220 - (y - lat) * scale)


LABELS = {'unrated': 'بدون امتیاز', 'withheld': 'پوشش ناکافی', 'observed': 'بالاتر از آستانه',
          'short': 'کم‌امتیاز و کوتاه', 'candidate': 'پیشنهاد بازدید', 'gate': 'ورودی'}
COLORS = dict(unrated='#637186', withheld='#78519c', observed='#087f77',
              short='#a35b00', candidate='#bc3131', gate='#10233f')
STATUS = dict(unrated='فاقد امتیاز', low_coverage='پوشش ناکافی', reviewable='قابل بررسی')


def _map(layer, entrances, project):
    parts = ['<svg viewBox="0 0 440 440" role="img" aria-label="مسیرهای قابل دسترس">',
             '<text x="12" y="20">↑ N</text>']
    for feature in layer['features']:
        p = feature['properties']
        coords = (project(*xy) for xy in feature['geometry']['coordinates'])
        points = ' '.join(f'{x:.3f},{y:.3f}' for x, y in coords)
        key = p['review_class']
        dash = 'stroke-dasharray="6 4"' if key == 'unrated' else ''
        label = ' '.join((p['segment_id'], p['street_name'], p['component_id'] or '', LABELS[key]))
        parts.append(f'<polyline points="{points}" stroke="{COLORS[key]}" {dash}>'
                     f'<title>{escape(label)} · {p["length_m"]:.1f} m</title></polyline>')
    for name, pos in entrances.items():
        x, y = project(*pos)
        parts.append(f'<circle cx="{x:.3f}" cy="{y:.3f}" r="7" fill="{COLORS["gate"]}">'
                     f'<title>{escape(name)}</title></circle>')
    return ''.join(parts) + '</svg>'


def _detail(row):
    if row['sensitivity'] is None:
        return '<p>تا تکمیل پوشش، امتیاز ایستگاه و فهرست بازدید ارائه نمی‌شوند.</p>'
    records = ''.join(f'<tr><td>{s["threshold"]:g}</td><td>{s["low_m"]:.1f}</td>'
                      f'<td>{s["candidate_count"]}</td><td>{s["candidate_m"]:.1f}</td></tr>'
                      for s in row['sensitivity'])
    visits = ''.join(f'<li><bdi>{g["component_id"]}</bdi> · {g["length_m"]:.1f} متر · '
                     f'<bdi>{escape(", ".join(g["segment_ids"]))}</bdi></li>'
                     for g in row['components'] if g['candidate'])
    return (f'<p>میانگین امتیاز بخش مشاهده‌شده با وزن‌دهی بر اساس طول، از ۵ برابر {row["station_score"]:.2f} است.</p>'
            '<table><caption>حساسیت به آستانهٔ امتیاز</caption><thead><tr><th>آستانه</th>'
            '<th>طول کم‌امتیاز (متر)</th><th>تعداد پیشنهاد</th><th>طول پیشنهادی (متر)</th></tr></thead>'
            f'<tbody>{records}</tbody></table><h3>بازدید در آستانهٔ اصلی</h3>'
            f'<ul>{visits or "<li>موردی یافت نشد.</li>"}</ul>')


def render_html(summary, layers):
    """A script-free, self-contained Persian overview. Escape all source strings."""
    project = _projection(layers)
    settings = summary['screening']
    legend = ''.join(f'<span><b style="color:{color}">●</b> {LABELS[key]} </span>'
                     for key, color in COLORS.items())
    sections = []
    for row in summary['scenarios']:
        radius = row['radius_m']
        sections.append(
            f'<section><h2>{radius} متر · {STATUS[row["status"]]}</h2>'
            f'<p>پوشش {row["coverage"]:.1%} از {row["reachable_m"]:.1f} متر<br>'
            f'با امتیاز {row["rated_m"]:.1f} متر و بدون امتیاز {row["missing_m"]:.1f} متر</p>'
            + _map(layers[radius], summary['entrance_lonlat'], project) + _detail(row) + '</section>')
    condition = ' / '.join(str(summary[k]) for k in ('station_id', 'dataset_split', 'model', 'level', 'indicator')
                           if k in summary)
    return f"""<!doctype html>
<html lang="fa" dir="rtl"><head><meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>پوشش مسیرهای پیاده</title>
<style>
body{{font:16px/1.8 Tahoma,sans-serif;color:#10233f;background:#f3f6fa;margin:auto;max-width:1320px;
padding:1rem;overflow-wrap:anywhere}} h1,h2,h3,p{{margin:.6rem 0}}h1{{font-size:1.6rem}}h2{{font-size:1.2rem}}
main{{display:grid;gap:1rem;grid-template-columns:repeat(auto-fit,minmax(min(100%,320px),1fr))}}
section{{background:white;border:1px solid #dce4eb;border-radius:10px;padding:1rem;break-inside:avoid}}
span{{display:inline-block;margin-inline-end:.75rem}}table,svg{{width:100%}}svg{{background:#f6f9fb;direction:ltr}}
polyline{{stroke-width:5;fill:none;stroke-linejoin:round}}circle{{stroke:white;stroke-width:2}}
table{{font-size:.92rem;border-collapse:collapse;text-align:center}}th,td{{border-bottom:1px solid #ced8e3}}
</style></head><body>
<h1>پوشش مسیرهای پیاده و بازدید میدانی</h1><p><bdi>{escape(condition)}</bdi></p>
<p>حداقل پوشش {settings["coverage_floor"]:.1%} است. مسیرهای متصل با امتیاز حداکثر {settings["threshold"]:g}
و طول مجموع حداقل {settings["minimum_m"]:g} متر برای بازدید پیشنهاد می‌شوند.</p>
<p>{legend}</p><main>{''.join(sections)}</main>
<p>این پیشنهادها توصیفی‌اند. فاصله‌ها از نزدیک‌ترین ورودی روی شبکه محاسبه شده‌اند.
مقیاس هر سه نما یکسان است. تعداد قطعات جدا از ورودی‌ها برابر {len(summary["disconnected_segments"])} است.</p>
<footer>منبع هندسه · <bdi>{escape(summary["attribution"] or "ثبت نشده")}</bdi></footer></body></html>"""


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('network', type=Path)
    parser.add_argument('--output', required=True, type=Path)
    parser.add_argument('--report', type=Path, help='Dashboard pilot-report.json or main-report.json')
    parser.add_argument('--model', choices=MODELS)
    parser.add_argument('--level', choices=PROMPT_LEVELS)
    parser.add_argument('--indicator', choices=INDICATORS, default='overall_quality')
    parser.add_argument('--threshold', type=float, default=2)
    parser.add_argument('--alternatives', type=float, nargs='+', default=[1.5, 2.5])
    parser.add_argument('--coverage-floor', type=float, default=.7)
    parser.add_argument('--minimum-m', type=float, default=20)
    args = parser.parse_args()
    try:
        data = json.loads(args.network.read_text(encoding='utf-8-sig'))
        report = json.loads(args.report.read_text(encoding='utf-8-sig')) if args.report else None
        summary, layers = analyze_walk(data, report, model=args.model, level=args.level, indicator=args.indicator,
                                       threshold=args.threshold, alternatives=args.alternatives,
                                       coverage_floor=args.coverage_floor, minimum_m=args.minimum_m)
        html = render_html(summary, layers)
        files = {'summary.json': summary, **{f'walk-{r}m.geojson': layer for r, layer in layers.items()}}
        args.output.mkdir(parents=True, exist_ok=False)
        for name, document in files.items():
            (args.output / name).write_text(json.dumps(document, ensure_ascii=False, allow_nan=False, indent=2),
                                            encoding='utf-8')
        (args.output / 'report.html').write_text(html, encoding='utf-8')
    except (ValueError, TypeError, AttributeError, KeyError, OSError) as exc:
        parser.error(str(exc))


if __name__ == '__main__':
    main()
