# SPDX-License-Identifier: MIT
"""Plan field observations on pedestrian links. No station or photo mutations.

Use [lat, lon] internally and GeoJSON [lon, lat] at the boundary. A map
projection is a planning origin only. It never certifies access to a station.
"""
import json
import math
import re
from bisect import bisect_right
from collections import Counter, defaultdict
from dataclasses import dataclass
from functools import lru_cache
from itertools import pairwise, product
from time import monotonic

import requests

from app.services.import_footways import ATTRIBUTION, _restriction
from app.services.network_service import Network, RADII, _graph, _scenario
from app.services.sampling_service import haversine_distance as distance
from app.services.station_service import validate_coordinates
from app.services.teatr_audit import STOPS, audit

MIN_SPACING = 5
# Coordinates are persisted to 7 decimal places. Two independently rounded
# positions may be 1.6 cm closer than planned at an exact five-metre interval.
ROUNDING_M = 0.016
MAX_SNAP = 60
OVERPASS = 'https://overpass-api.de/api/interpreter'
OSM_MAP = 'https://api.openstreetmap.org/api/0.6/map.json'
MAX_OSM_BYTES = 3_000_000
NO_LINKS = 'مسیر پیادهٔ متصل پیدا نشد. یک مسیر از ورودی ایستگاه رسم کنید یا GeoJSON وارد کنید.'


@dataclass
class _Line:
    key: str
    name: str
    vertices: list
    nodes: list


def _pair(value):
    if (not isinstance(value, list) or len(value) != 2
            or any(type(v) not in (float, int) or not -180 <= v <= 180 for v in value)
            or not -90 <= value[1] <= 90):
        raise ValueError('مختصات GeoJSON باید به ترتیب طول و عرض جغرافیایی باشد.')
    # Mixed integer and decimal coordinates still denote the same vertex.
    return float(value[1]) or 0.0, float(value[0]) or 0.0


def _features(network):
    if (not isinstance(network, dict) or network.get('type') != 'FeatureCollection'
            or not isinstance(network.get('features'), list)
            or not 1 <= len(network['features']) <= 5000):
        raise ValueError('یک FeatureCollection با حداکثر ۵۰۰۰ عارضه وارد کنید.')
    count = 0
    for i, row in enumerate(network['features'], 1):
        if (not isinstance(row, dict) or row.get('type') != 'Feature'
                or not isinstance(row.get('geometry'), dict)
                or (row.get('properties') is not None and not isinstance(row['properties'], dict))):
            raise ValueError('ساختار عارضهٔ GeoJSON معتبر نیست.')
        props, geom = row.get('properties') or {}, row['geometry']
        coords = geom.get('coordinates')
        if geom.get('type') == 'Point':
            yield props, _pair(coords)
            continue
        if geom.get('type') != 'LineString' or not isinstance(coords, list) or len(coords) < 2:
            raise ValueError('مسیر باید LineString با حداقل دو رأس و ورودی باید Point باشد.')
        count += len(coords)
        if count > 20000:
            raise ValueError('شبکه بیش از ۲۰۰۰۰ رأس دارد.')
        key, name = props.get('segment_id', f'ROUTE_{i}'), props.get('street_name', '')
        if (not isinstance(key, str) or not re.fullmatch('[A-Za-z0-9_-]{1,100}', key)
                or not isinstance(name, str) or len(name) > 200):
            raise ValueError('شناسه یا نام مسیر معتبر نیست.')
        vertices = [_pair(c) for c in coords]
        yield props, _Line(key, name.strip(), vertices, [str(v) for v in vertices])


def _nearest(line, centre):
    """Project locally onto each leg and compare the geodesic offsets in metres."""
    scale = math.cos(math.radians(centre[0]))
    best = (math.inf,)
    for i, (a, b) in enumerate(pairwise(line.vertices)):
        y, x = b[0] - a[0], (b[1] - a[1]) * scale
        if not (x or y):
            raise ValueError('مسیر دارای دو رأس متوالی یکسان است.')
        t = ((centre[0] - a[0]) * y + (centre[1] - a[1]) * scale * x) / (x*x + y*y)
        t = max(0.0, min(t, 1.0))
        p = tuple(u + t * (v - u) for u, v in zip(a, b))
        best = min(best, (distance(*centre, *p), i, p))
    return best


def snap_point(network, latitude, longitude, max_distance_m=12):
    """Snap exclusively to the clipped layer. Preserve offsets on two-ended spans."""
    centre = validate_coordinates(latitude, longitude)
    nearest = None
    for props, line in _features(network):
        if isinstance(line, _Line):
            d, index, p = _nearest(line, centre)
            if nearest is None or d < nearest[0]:
                nearest = d, index, p, line, props
    if nearest is None or nearest[0] > max_distance_m:
        raise ValueError('نقطه را روی یکی از مسیرهای نمایش‌داده‌شده بگذارید.')
    d, index, p, line, props = nearest
    start = props.get('start_m', 0)
    if type(start) not in (int, float) or not 0 <= start <= 1e7:
        raise ValueError('فاصلهٔ آغاز مسیر معتبر نیست.')
    within = sum(distance(*a, *b) for a, b in pairwise(line.vertices[:index + 1]))
    within += distance(*line.vertices[index], *p)
    walking = None
    if 'start_distance_m' in props and 'end_distance_m' in props:
        walking = round(min(props['start_distance_m'] + within,
                            props['end_distance_m'] + max(0, props['length_m'] - within)), 3)
    return dict(latitude=round(p[0], 7), longitude=round(p[1], 7), segment_id=line.key,
                street_name=line.name, offset_m=round(start + within, 3),
                snap_m=round(d, 2), distance_m=walking)


def ensure_spacing(points, latitude, longitude, ignore_id=None, min_m=MIN_SPACING):
    centre = validate_coordinates(latitude, longitude)
    for p in points:
        if ignore_id is not None and p.get('point_id') == ignore_id:
            continue
        if distance(*centre, p['latitude'], p['longitude']) < min_m - ROUNDING_M:
            raise ValueError(f'نقطه‌ای در فاصلهٔ کمتر از {min_m} متر وجود دارد. همان نقطه را ویرایش کنید.')


@lru_cache(maxsize=1)
def _teatr():
    # audit() verifies the exact snapshot digest and its reviewed entrance set.
    draft = audit()[-1]
    return {k: draft[k] for k in ('entrances', 'corridors', 'attribution')}


def _map_bbox(lat, lon):
    # One station and the largest supported radius, including projection margin.
    if abs(lat) > 85:
        raise ValueError
    dy = (max(RADII) + MAX_SNAP) / 111000
    dx = dy / math.cos(math.radians(lat))
    if abs(lon) + dx > 180:
        raise ValueError
    return ','.join(f'{x:.5f}' for x in (lon-dx, lat-dy, lon+dx, lat+dy))


def _read_elements(response):
    if response.status_code != 200:
        raise ValueError
    raw = bytearray()
    for chunk in response.iter_content(65536):
        if len(raw) + len(chunk) > MAX_OSM_BYTES:
            raise ValueError
        raw.extend(chunk)
    data = json.loads(raw)
    if data.get('remark') or not isinstance(data.get('elements'), list):
        raise ValueError
    return data['elements']


def _request_osm(lat, lon):
    options = dict(stream=True, allow_redirects=False, timeout=(4, 16),
                   headers={'User-Agent': 'GeoSynapse/2.0 (pedestrian field planning)'})
    query = (f'[out:json][timeout:12];way(around:{max(RADII) + MAX_SNAP},{lat:.7f},{lon:.7f})'
             '["highway"~"^(footway|steps|pedestrian)$"]->.walk;'
             '(.walk;node(w.walk);rel(bw.walk)["type"~"^restriction"];);out body;')
    try:
        with requests.post(OVERPASS, data={'data': query}, **options) as response:
            if not 500 <= response.status_code < 600:
                return _read_elements(response), 'overpass'
    except (requests.Timeout, requests.ConnectionError):
        pass
    # No second request for denials, throttling, empty data or invalid payloads.
    with requests.get(OSM_MAP, params={'bbox': _map_bbox(lat, lon)}, **options) as response:
        return _read_elements(response), 'osm_map'


@lru_cache(maxsize=12)
def _load_osm(lat, lon, time_bucket):
    # Query all radii once. Cache only geometry, never editor names or change logs.
    try:
        elements, provider = _request_osm(lat, lon)
        lines = _osm_lines(elements)
        gates = {str(e['id']) for e in elements if e['type'] == 'node'
                 and e.get('tags', {}).get('railway') == 'subway_entrance'}
        if provider == 'osm_map':
            # Full map replies also include stop areas. Require the two original
            # stop areas to still identify each retained Teatr entrance.
            areas = {str(e['id']): {str(m['ref']) for m in e['members']
                                    if m['type'] == 'node' and m.get('role') == 'entrance'}
                     for e in elements if e['type'] == 'relation' and str(e.get('id')) in STOPS
                     and e.get('tags', {}).get('public_transport') == 'stop_area'}
            for area in STOPS:
                gates.intersection_update(areas.get(area, ()))
        return lines, provider, gates.intersection(n for line in lines for n in line.nodes)
    except (requests.RequestException, ValueError, KeyError, TypeError, AttributeError) as exc:
        raise ValueError('دریافت شبکهٔ پیاده از OSM ممکن نشد. از رسم دستی یا GeoJSON استفاده کنید.') from exc


def _osm_lines(elements):
    nodes, excluded = {}, set()
    for e in elements:
        if e['type'] == 'node' and not _restriction(e.get('tags', {})):
            nodes[e['id']] = _pair([e['lon'], e['lat']])
        tags = e.get('tags', {})
        if e['type'] == 'relation' and (tags.get('type', '').startswith('restriction')
                                        or any(k.startswith('restriction') for k in tags)):
            excluded.update(m['ref'] for m in e['members'] if m['type'] == 'way')
    lines = []
    for e in elements:
        if e['type'] != 'way' or e['id'] in excluded:
            continue
        refs, tags = e['nodes'], e.get('tags', {})
        if (tags.get('highway') not in ('footway', 'pedestrian', 'steps') or _restriction(tags)
                or tags.get('area', 'no') != 'no' or len(refs) < 2 or refs[0] == refs[-1]
                or not all(ref in nodes for ref in refs)
                or any(nodes[a] == nodes[b] for a, b in pairwise(refs))):
            continue
        # Distinct OSM nodes can share coordinates on different levels.
        lines.append(_Line(f"OSM_W{e['id']}", tags.get('name:fa', tags.get('name', ''))[:200],
                           [nodes[n] for n in refs], list(map(str, refs))))
    return lines


def _make_graph(station, source, network):
    sid = station['station_id']
    centre = validate_coordinates(station['center_lat'], station['center_lon'])
    gates, lines, attribution = set(), [], ''
    provider = source
    teatr = (distance(*centre, 35.7012551, 51.4052694) <= 15
             and not any('brt' in str(station.get(k, '')).lower()
                         for k in ('station_id', 'mode', 'transit', 'transit_type', 'type')))
    if source == 'local':
        if station.get('corridors'):
            network = dict(type='FeatureCollection', features=[
                dict(type='Feature', properties=dict(segment_id=e['segment_id'], street_name=e.get('street_name', '')),
                     geometry=dict(type='LineString', coordinates=[v[::-1] for v in
                                   (e.get('vertices') or [e['start'], e['end']])]))
                for e in station['corridors']])
        elif teatr:
            return Network(station_id=sid, **_teatr()), 0.0, False, 'teatr_snapshot'
        else:
            raise ValueError('برای این ایستگاه شبکهٔ محلی نداریم. OSM، رسم دستی یا GeoJSON را انتخاب کنید.')
    if source == 'osm':
        lines, provider, entrances = _load_osm(*centre, int(monotonic() // 300))
        if teatr:
            gates = entrances.intersection(_teatr()['entrances'])
        attribution = ATTRIBUTION
    else:
        if not isinstance(network, dict) or network.get('station_id', sid) != sid:
            raise ValueError('شبکه برای ایستگاه انتخابی نیست.')
        for _, item in _features(network):
            if isinstance(item, _Line):
                if len(item.key) > 88:
                    raise ValueError('حداکثر طول شناسهٔ مسیر ورودی ۸۸ نویسه است.')
                lines.append(item)
            else:
                if distance(*item, *centre) > 150:
                    raise ValueError('ورودی انتخابی بیش از ۱۵۰ متر از مرکز ایستگاه فاصله دارد.')
                gates.add(str(item))
        if isinstance(network.get('attribution'), str):
            attribution = network['attribution'][:500]
    if not lines:
        raise ValueError(NO_LINKS)
    if len({line.key for line in lines}) != len(lines):
        raise ValueError('شناسهٔ قطعه‌ها باید یکتا باشد.')

    snap, approximate = 0.0, not gates
    if not gates:
        (snap, j, p), i = min((_nearest(line, centre), i) for i, line in enumerate(lines))
        if snap > MAX_SNAP:
            raise ValueError(NO_LINKS)
        line = lines[i]
        for k in (j, j+1):
            if distance(*p, *line.vertices[k]) < 0.01:
                gates.add(line.nodes[k])
                break
        else:
            # Split only the projected leg. Never invent a station connector or
            # attach a second path solely because it crosses the same location.
            gates.add('origin')
            lines = list(lines)
            lines[i] = _Line(line.key, line.name, line.vertices[:j+1] + [p] + line.vertices[j+1:],
                             line.nodes[:j+1] + ['origin'] + line.nodes[j+1:])

    visits = Counter(node for line in lines for node in line.nodes)
    if not gates.issubset(visits):
        raise ValueError('ورودی باید دقیقاً روی یکی از رأس‌های مسیر باشد.')
    corridors = []
    for line in lines:
        cuts = [k for k, n in enumerate(line.nodes)
                if k in (0, len(line.nodes)-1) or visits[n] > 1 or n in gates]
        for a, b in pairwise(cuts):
            key = line.key if len(cuts) == 2 else f'{line.key}_{a}'
            corridors.append(dict(segment_id=key, street_name=line.name,
                                  from_node=line.nodes[a], to_node=line.nodes[b],
                                  vertices=[list(v) for v in line.vertices[a:b+1]]))
    return Network(station_id=sid, entrances=sorted(gates), corridors=corridors,
                   attribution=attribution), snap, approximate, provider


class _Spacing:
    """Index neighbours in Earth-centred metre cells, including longitude wrap."""

    def __init__(self, points):
        self.cells = defaultdict(list)
        for p in points:
            pt = p['latitude'], p['longitude']
            self.cells[self._cell(*pt)].append(pt)

    @staticmethod
    def _cell(lat, lon):
        a, b = math.radians(lat), math.radians(lon)
        k = 6371000 / MIN_SPACING
        return tuple(math.floor(k*v) for v in (math.cos(a)*math.cos(b), math.cos(a)*math.sin(b), math.sin(a)))

    def reserve(self, pt):
        location = self._cell(*pt)
        axes = [range(v-1, v+2) for v in location]
        if any(distance(*pt, *other) < MIN_SPACING - ROUNDING_M for key in product(*axes)
               for other in self.cells.get(key, ())):
            return False
        self.cells[location].append(pt)
        return True


def available_samples(samples, points):
    """Recheck a stored plan against the current station inside its write lock."""
    spacing = _Spacing(points)
    for sample in samples:
        if spacing.reserve((sample['latitude'], sample['longitude'])):
            yield sample


def _samples(graph, distances, marks, radius_m, step_m, points):
    # Regular levels of shortest walking distance, not a new grid at each bend.
    spacing = _Spacing(points)
    candidates = []
    skipped = 0
    for edge in graph.corridors:
        lo, hi = distances[edge.from_node], distances[edge.to_node]
        offsets = marks[edge.segment_id]
        length = offsets[-1]
        if min(lo, hi) > radius_m:
            continue
        for d in range(step_m, radius_m + 1, step_m):
            for x in sorted({d - lo, length - (d - hi)}):
                if not 0 <= x <= length or min(lo+x, hi+length-x) < d-1e-6:
                    continue
                i = min(len(offsets)-2, bisect_right(offsets, x)-1)
                t = (x - offsets[i]) / (offsets[i+1] - offsets[i])
                pt = tuple(round(a + (b-a)*t, 7) for a, b in zip(edge.vertices[i], edge.vertices[i+1]))
                if not spacing.reserve(pt):
                    skipped += 1
                    continue
                candidates.append(dict(latitude=pt[0], longitude=pt[1], segment_id=edge.segment_id,
                                       street_name=edge.street_name, offset_m=round(x, 3), distance_m=d, snap_m=0.0))
                if len(candidates) > 3000:
                    raise ValueError('تعداد نقاط پیشنهادی زیاد است. گام بزرگ‌تری انتخاب کنید.')
    return sorted(candidates, key=lambda p: p['distance_m']), skipped


def plan_routes(station, *, source='local', network=None, radius_m=100, step_m=25, points=()):
    """Return the connected network and optional targets without writing to storage."""
    if (source not in ('local', 'osm', 'geojson') or (source == 'geojson') != (network is not None)
            or radius_m not in RADII or type(step_m) is not int or not 5 <= step_m <= 100):
        raise ValueError('منبع، شعاع شبکه یا فاصلهٔ نمونه‌گیری معتبر نیست.')
    graph, snap, approximate, provider = _make_graph(station, source, network)
    distances, offsets = _graph(graph)
    metadata = dict(station_id=graph.station_id, attribution=graph.attribution)
    summary, layer = _scenario(graph, distances, offsets, defaultdict(list), radius_m, metadata)
    edges = {e.segment_id: e for e in graph.corridors}
    for feature in layer['features']:
        props = feature['properties']
        edge = edges[props['segment_id']]
        for side in ('start', 'end'):
            x = props[f'{side}_m']
            props[f'{side}_distance_m'] = min(distances[edge.from_node] + x,
                                               distances[edge.to_node] + offsets[edge.segment_id][-1] - x)
    locations = {node: pt[::-1] for e in graph.corridors
                 for node, pt in ((e.from_node, e.vertices[0]), (e.to_node, e.vertices[-1]))}
    samples, skipped = _samples(graph, distances, offsets, radius_m, step_m, points)
    layer.update(metadata)
    summary.update(metadata, source=source, provider=provider, step_m=step_m, snap_m=round(snap, 2),
                   approximate_entrance=approximate, entrances=len(graph.entrances),
                   entrance_lonlat=[locations[gate] for gate in graph.entrances],
                   skipped_nearby=skipped, disconnected=sum(math.isinf(distances[e.from_node])
                                                           for e in graph.corridors))
    return dict(network=layer, samples=samples, summary=summary)
