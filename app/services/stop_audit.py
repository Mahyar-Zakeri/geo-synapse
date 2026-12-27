# SPDX-License-Identifier: MIT
"""Offline check of shortlisted transit points against small local OSM XML extracts."""
import argparse
import csv
import hashlib
import json
import re
from collections import defaultdict
from pathlib import Path
from xml.etree import ElementTree as ET

from app.services.import_footways import ATTRIBUTION
from app.services.sampling_service import haversine_distance
from app.services.station_plan import SNAPSHOTS


def _tags(element):
    return {t.attrib['k']: t.attrib['v'] for t in element.findall('tag')}


def _name(value):
    return re.sub(r'[\s\u200c]+', '', value.translate(str.maketrans('كيى', 'کیی')))


def _bus(row, nodes, relations, evidence):
    expected = json.loads(row['source_ids'])
    if not isinstance(expected, list) or not expected or not all(
            isinstance(ref, str) and re.fullmatch('[0-9]+', ref) for ref in expected):
        raise ValueError('Expected BRT source codes from the open bus data.')
    lines = set(re.findall('[0-9]+', row['lines'])) & {str(i) for i in range(101, 111)}
    if not lines:
        raise ValueError('Expected a daytime BRT line in 101–110.')
    services = defaultdict(set)
    for relation in relations:
        tags = _tags(relation)
        if tags.get('route') != 'bus':
            continue
        for member in relation.findall('member'):
            if member.get('type') == 'node' and member.get('role') in (
                    'platform', 'platform_entry_only', 'platform_exit_only'):
                services[member.get('ref')].update(re.split(r'\s*[;,]\s*', tags.get('ref', '')))
    matches, alternatives = defaultdict(list), []
    for nid, tags in nodes.items():
        if not (tags.get('highway') == 'bus_stop'
                or tags.get('public_transport') == 'platform' and tags.get('bus') == 'yes'):
            continue
        if tags.get('public_transport') == 'stop_position':
            continue
        ref = tags.get('ref')
        obj = dict(evidence(nid), expected_lines=sorted(lines & services[nid]))
        if ref in expected:
            matches[ref].append(obj)
        elif obj['same_name']:
            alternatives.append(dict(obj, other_ref=ref if ref and re.fullmatch('[0-9]+', ref) else None))
    checks = []
    for ref in sorted(set(expected)):
        hits = matches[ref]
        state = ('missing_ref' if not hits else 'duplicate_ref' if len(hits) > 1 else
                 'name_review' if not hits[0]['same_name'] else
                 'route_review' if not hits[0]['expected_lines'] else 'corroborated')
        checks.append(dict(ref=ref, state=state, platforms=hits))
    supported = [x['platforms'][0] for x in checks if x['state'] == 'corroborated']
    return dict(platform_checks=checks, other_same_name_platforms=alternatives,
                unresolved_lines=sorted(lines - {line for obj in supported for line in obj['expected_lines']}),
                corroborated_platforms=len(supported),
                platforms_on_walk_ways=sum(bool(obj['walk_way_ids']) for obj in supported))


def _metro(nodes, relations, evidence):
    stations = [evidence(nid) for nid, t in nodes.items() if t.get('railway') == 'station'
                and (t.get('station') == 'subway' or t.get('subway') == 'yes')]
    exact = [s['node_id'] for s in stations if s['same_name']]
    station_id = exact[0] if len(exact) == 1 else None
    gates = {nid for nid, t in nodes.items() if t.get('railway') == 'subway_entrance'}
    roles = defaultdict(dict)
    missing = set()
    for relation in relations:
        if not station_id or _tags(relation).get('public_transport') != 'stop_area':
            continue
        members = [m for m in relation.findall('member') if m.get('type') == 'node']
        if not any(m.get('ref') == station_id and m.get('role', '') in ('', 'station') for m in members):
            continue
        for member in members:
            key, role = member.get('ref'), member.get('role', '')
            if key in gates:
                roles[key][relation.attrib['id']] = role
            elif role == 'entrance':
                missing.add(key)
    entries = [dict(evidence(nid), stop_area_roles=roles[nid],
                    explicit_entrance='entrance' in roles[nid].values()) for nid in sorted(gates)]
    return dict(stations=stations, unique_exact_node=station_id, entrances=entries,
                unresolved_entrance_members=sorted(missing),
                entrances_on_walk_ways=sum(bool(obj['walk_way_ids']) for obj in entries),
                linked_entrances=sum(obj['explicit_entrance'] for obj in entries),
                linked_on_walk_ways=sum(obj['explicit_entrance'] and bool(obj['walk_way_ids']) for obj in entries))


def audit_one(row, raw):
    text = raw.decode('utf-8-sig')
    if '<!DOCTYPE' in text:
        raise ValueError('Unexpected DTD in OSM file.')
    root = ET.fromstring(text)
    bounds = root.find('bounds')
    if root.tag != 'osm' or bounds is None:
        raise ValueError('Expected OSM snapshot with declared bounds.')
    west, south, east, north = bbox = [float(bounds.attrib[k]) for k in ('minlon', 'minlat', 'maxlon', 'maxlat')]
    lat, lon = float(row['lat']), float(row['lon'])
    if not (-180 <= west <= lon <= east <= 180 and -90 <= south <= lat <= north <= 90):
        raise ValueError('Candidate outside its OSM extract.')
    points, nodes, paths = {}, {}, defaultdict(set)
    for node in root.findall('node'):
        y, x = float(node.attrib['lat']), float(node.attrib['lon'])
        # The map endpoint includes members of ways far beyond the query bounds.
        if west <= x <= east and south <= y <= north and node.get('visible') != 'false':
            nid = node.attrib['id']
            if nid in nodes:
                raise ValueError('Duplicate node.')
            points[nid], nodes[nid] = (y, x), _tags(node)
    ways = set()
    for way in root.findall('way'):
        tags = _tags(way)
        if (tags.get('highway') not in ('footway', 'steps', 'pedestrian')
                or tags.get('area') == 'yes' or way.get('visible') == 'false'):
            continue
        refs = [nd.attrib['ref'] for nd in way.findall('nd')]
        if len(refs) > 1 and refs[0] != refs[-1]:
            for nid in nodes.keys() & set(refs):
                paths[nid].add(way.attrib['id'])
                ways.add(way.attrib['id'])

    def evidence(nid):
        name = nodes[nid].get('name:fa') or nodes[nid].get('name', '')
        return dict(node_id=nid, same_name=_name(name) == _name(row['name_fa']),
                    direct_m=round(haversine_distance(lat, lon, *points[nid]), 1),
                    walk_way_ids=sorted(paths[nid]))

    relations = [r for r in root.findall('relation') if r.get('visible') != 'false']
    info = (_bus(row, nodes, relations, evidence) if row['mode'] == 'brt'
            else _metro(nodes, relations, evidence))
    return dict(candidate_id=row['candidate_id'], mode=row['mode'], name_fa=row['name_fa'], bbox=bbox,
                snapshot_sha256=hashlib.sha256(raw).hexdigest(), walk_ways=len(ways),
                field_verified=False, **info)


def audit(candidates, directory):
    results, seen = [], set()
    with Path(candidates).open(encoding='utf-8-sig', newline='') as handle:
        for row in csv.DictReader(handle):
            if row['status'] != 'selected':
                continue
            key = row['candidate_id']
            if (not re.fullmatch(r'(metro|brt)-[0-9a-f]{16}', key) or key in seen
                    or key.split('-')[0] != row['mode'] or not _name(row['name_fa'])):
                raise ValueError('Invalid or repeated candidate.')
            seen.add(key)
            results.append(audit_one(row, (Path(directory) / f'{key}.osm').read_bytes()))
    if not results:
        raise ValueError('No selected candidates.')
    metro = [r for r in results if r['mode'] == 'metro']
    brt = [r for r in results if r['mode'] == 'brt']
    totals = dict(metro=len(metro), brt=len(brt),
                  exact_metro_candidates=sum(bool(r['unique_exact_node']) for r in metro),
                  nearby_subway_entrances=sum(len(r['entrances']) for r in metro),
                  selected_bus_refs=sum(len(r['platform_checks']) for r in brt))
    for key in ('entrances_on_walk_ways', 'linked_entrances', 'linked_on_walk_ways',
                'corroborated_platforms', 'platforms_on_walk_ways'):
        totals[key] = sum(r.get(key, 0) for r in results)
    return dict(attribution=ATTRIBUTION, license='ODbL-1.0',
                expected_sources=[f'https://github.com/{repo}/tree/{rev}' for repo, rev, _ in SNAPSHOTS.values()],
                candidates_sha256=hashlib.sha256(Path(candidates).read_bytes()).hexdigest(),
                totals=totals, candidates=results)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('candidates', type=Path)
    parser.add_argument('extracts', type=Path)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    try:
        result = audit(args.candidates, args.extracts)
        with args.output.open('x', encoding='utf-8') as output:
            json.dump(result, output, ensure_ascii=False, indent=2, allow_nan=False)
    except (ValueError, KeyError, TypeError, ET.ParseError, OSError) as exc:
        parser.error(str(exc))


if __name__ == '__main__':
    main()
