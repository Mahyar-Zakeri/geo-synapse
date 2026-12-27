# SPDX-License-Identifier: MIT
"""Reproduce an OSM-only fieldwork plan on a fixed public Teatr-e Shahr extract."""
import argparse
import csv
import io
from collections import Counter
import hashlib
from itertools import pairwise
import json
from math import ceil, fsum
from pathlib import Path
from xml.etree import ElementTree as ET

from app.services.import_footways import ATTRIBUTION, build_draft
from app.services.network_service import analyze_network
from app.services.sampling_service import haversine_distance
from app.services.walk_report import analyze_walk
from app.services.field_atlas import render_atlas

SNAPSHOT = Path(__file__).resolve().parents[2] / 'docs/open-data/teatr.xml'
SHA256 = 'fff7d02107644cbbb70d55e34eb1d3100847094da4a1736aaad5920732ab422f'
STATION = 'TEH_METRO_TEATR_SHAHR'
STOPS = {'7645440', '7645441'}
# This gate connects only through an escalator tagged one-way, with no explicit
# surface path in this snapshot. A map gap is not evidence for closing it.
RECHECK = '4443793550'


def _tags(element):
    return {e.get('k'): e.get('v') for e in element.findall('tag')}


def _point(line, distance):
    for a, b in pairwise(line):
        length = haversine_distance(*a[::-1], *b[::-1])
        if length > 0 and distance <= length:
            return [x + (y - x) * distance / length for x, y in zip(a, b)]
        distance -= length
    raise ValueError('Field target outside line.')


def targets(layer):
    """Use the midpoint of each <=25m interval, retaining short and clipped edges."""
    points = []
    for feature in layer['features']:
        p = feature['properties']
        line = feature['geometry']['coordinates']
        count = ceil(p['length_m'] / 25)
        step = p['length_m'] / count
        for i in range(count):
            offset = (i + 0.5) * step
            props = dict(attribution=ATTRIBUTION, target_id=f'TEATR-F{len(points)+1:03}',
                         segment_id=p['segment_id'], start_m=p['start_m'] + i * step,
                         end_m=p['start_m'] + (i + 1) * step, route_id=p['route_id'],
                         crossing=p['crossing'], osm_lit=p['osm_lit'], status='verify_before_capture')
            points.append(dict(type='Feature', properties=props,
                               geometry=dict(type='Point', coordinates=_point(line, offset))))
    return dict(type='FeatureCollection', features=points)


def audit(snapshot=SNAPSHOT):
    raw = snapshot.read_bytes().replace(b'\r\n', b'\n')
    if hashlib.sha256(raw).hexdigest() != SHA256:
        raise ValueError('This gate and way review applies only to the pinned extract.')
    root = ET.fromstring(raw)
    ways = {w.get('id'): _tags(w) for w in root.findall('way')}
    gates = {n.get('id'): n for n in root.findall('node') if _tags(n).get('railway') == 'subway_entrance'}
    stops = {r.get('id'): {m.get('ref') for m in r.findall('member')
                           if m.get('type') == 'node' and m.get('role') == 'entrance'}
             for r in root.findall('relation') if _tags(r).get('public_transport') == 'stop_area'}
    if stops.keys() != STOPS or any(members != gates.keys() for members in stops.values()):
        raise ValueError('Reconcile station entrance membership.')
    draft = build_draft(snapshot, STATION, sorted(gates.keys() - {RECHECK}))
    review = draft['review_required']
    # Keep review_required on the exported draft. Only geometry is analyzed,
    # without scores, on the reviewed subset of this exact snapshot.
    geometry = {k: draft[k] for k in ('station_id', 'entrances', 'corridors', 'attribution')}
    summary, layers = analyze_walk(geometry)
    summary.update(snapshot_sha256=SHA256, status='map_only_requires_field_check',
                   stop_areas=sorted(stops), excluded_gate=RECHECK, input_ways=len(ways),
                   retained_ways=len(review['retained_ways']), omissions=dict(Counter(review['omitted_ways'].values())),
                   segments=len(draft['corridors']))
    entrances = []
    for gate, node in sorted(gates.items()):
        active = gate in draft['entrances']
        props = dict(entrance=gate, name=_tags(node)['name'], attribution=ATTRIBUTION,
                     included=active, status='check_on_site' if active else 'missing_surface_link')
        if active:
            single, _ = analyze_network(dict(geometry, entrances=[gate]))
            props.update({f"walk_{r['radius_m']}m": r['reachable_m'] for r in single['scenarios']})
        entrances.append(dict(type='Feature', properties=props,
                              geometry=dict(type='Point', coordinates=[float(node.get(k)) for k in ('lon','lat')])))
    for scenario in summary['scenarios']:
        features = layers[scenario['radius_m']]['features']
        for feature in features:
            p = feature['properties']
            tags = ways[p['route_id'].rsplit('/', 1)[-1]]
            p.update(osm_lit=tags.get('lit'), crossing=tags.get('footway') == 'crossing',
                     osm_surface=tags.get('surface'), field_verified=False)
        rows = [f['properties'] for f in features]
        scenario.update(mapped_crossing_m=fsum(p['length_m'] for p in rows if p['crossing']),
                        missing_lit_m=fsum(p['length_m'] for p in rows if p['osm_lit'] is None))
    plan = targets(layers[300])
    summary['field_targets'] = len(plan['features'])
    return summary, layers, plan, dict(type='FeatureCollection', features=entrances), draft


def field_sheet(plan):
    """Leave every observed field blank until a visit, including evidence and rights."""
    stream = io.StringIO(newline='')
    fields = ['target_id', 'segment_id', 'planned_lat', 'planned_lon', 'plan_start_m', 'plan_end_m',
              'mapped_crossing', 'status', 'visit_date', 'actual_lat', 'actual_lon', 'sidewalk_side',
              'reviewed_segment_id', 'visible_start_m', 'visible_end_m', 'image_id', 'heading_deg',
              'privacy_checked', 'rights_confirmed', 'exclusion_reason', 'source_url', 'attribution']
    writer = csv.DictWriter(stream, fieldnames=fields, lineterminator='\n')
    writer.writeheader()
    for feature in plan['features']:
        point = feature['properties']
        lon, lat = feature['geometry']['coordinates']
        writer.writerow(dict(target_id=point['target_id'], segment_id=point['segment_id'],
                             planned_lat=f'{lat:.7f}', planned_lon=f'{lon:.7f}',
                             plan_start_m=f"{point['start_m']:.3f}", plan_end_m=f"{point['end_m']:.3f}",
                             mapped_crossing=int(point['crossing']), status=point['status'],
                             source_url=point['route_id'], attribution=point['attribution']))
    return stream.getvalue()


def documents():
    summary, layers, plan, entrances, draft = audit()
    files = {'summary.json': summary, 'entrances.geojson': entrances, 'targets.geojson': plan,
             'review-draft.json': draft, **{f'walk-{r}m.geojson': v for r, v in layers.items()}}
    html = render_atlas(summary, layers, plan, entrances)
    return files, html


def export(directory):
    files, html = documents()
    directory.mkdir(parents=True, exist_ok=False)
    for name, data in files.items():
        (directory / name).write_text(json.dumps(data, ensure_ascii=False, allow_nan=False, indent=2), encoding='utf-8')
    (directory / 'fieldwork.csv').write_bytes(field_sheet(files['targets.geojson']).encode('utf-8-sig'))
    (directory / 'report.html').write_text(html, encoding='utf-8')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', required=True, type=Path)
    export(parser.parse_args().output)
