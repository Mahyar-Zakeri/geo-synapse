# SPDX-License-Identifier: MIT
"""Prepare a review-only pedestrian graph from a small local OSM XML extract."""
import argparse
import json
from collections import Counter
from itertools import pairwise
from pathlib import Path
from xml.etree import ElementTree as ET

from app.services.network_service import Network

ATTRIBUTION = '© OpenStreetMap contributors, ODbL 1.0 https://www.openstreetmap.org/copyright'


def _tags(element):
    return {tag.attrib['k']: tag.attrib['v'] for tag in element.findall('tag')}


def _restriction(tags):
    for key, value in tags.items():
        if key in ('access', 'foot') and value not in ('yes', 'designated'):
            return 'access'
        if key.startswith(('foot:', 'access:')) or key in ('opening_hours', 'construction', 'proposed'):
            return 'conditional_or_uncertain'
        if key.startswith('oneway') or key in ('conveying', 'direction', 'barrier'):
            if value != 'no':
                return 'barrier_or_directional'
    return None


def _id(value):
    value = str(value)
    if not value.isascii() or not value.isdecimal() or value.startswith('0'):
        raise ValueError('Expected positive OSM IDs.')
    return value


def build_draft(path, station_id, entrances):
    """Preserve bends, splitting only at explicit entrance and shared node IDs."""
    xml = Path(path).read_text(encoding='utf-8-sig')
    if '<!DOCTYPE' in xml:
        raise ValueError('OSM extracts must not include a DTD.')
    root = ET.fromstring(xml)
    if root.tag != 'osm':
        raise ValueError('Expected an OSM XML snapshot.')
    gates = {_id(node) for node in entrances}
    nodes, blocked = {}, set()
    for node in root.findall('node'):
        nid = _id(node.attrib['id'])
        if nid in nodes:
            raise ValueError(f'Duplicate OSM node {nid}.')
        lat, lon = float(node.attrib['lat']), float(node.attrib['lon'])
        if not (-90 <= lat <= 90 and -180 <= lon <= 180):
            raise ValueError(f'Invalid coordinates at node {nid}.')
        nodes[nid] = [lat, lon]
        if node.get('visible') == 'false' or _restriction(_tags(node)):
            blocked.add(nid)

    restricted = set()
    for relation in root.findall('relation'):
        tags = _tags(relation)
        if tags.get('type', '').startswith('restriction') or any(k.startswith('restriction') for k in tags):
            restricted.update(m.get('ref') for m in relation.findall('member') if m.get('type') == 'way')

    ways, omitted, visits = {}, {}, Counter()
    for way in root.findall('way'):
        wid = _id(way.attrib['id'])
        if wid in ways or wid in omitted:
            raise ValueError(f'Duplicate OSM way {wid}.')
        tags = _tags(way)
        refs = [_id(nd.attrib['ref']) for nd in way.findall('nd')]
        if tags.get('highway') not in ('footway', 'pedestrian', 'steps'):
            omitted[wid] = 'not_explicit_footway'
        elif wid in restricted or way.get('visible') == 'false':
            omitted[wid] = 'restricted_or_hidden'
        elif reason := _restriction(tags):
            omitted[wid] = reason
        elif len(refs) < 2 or any(ref not in nodes for ref in refs):
            omitted[wid] = 'incomplete'
        elif tags.get('area', 'no') != 'no' or refs[0] == refs[-1]:
            omitted[wid] = 'area_or_closed'
        elif blocked.intersection(refs):
            omitted[wid] = 'restricted_node'
        elif any(nodes[a] == nodes[b] for a, b in pairwise(refs)):
            omitted[wid] = 'zero_length_leg'
        else:
            ways[wid] = (tags, refs)
            visits.update(refs)
    if not gates or gates - visits.keys():
        raise ValueError(f'Choose entrances on retained footways. Missing IDs: {sorted(gates - visits.keys())}.')

    corridors = []
    for wid, (tags, refs) in ways.items():
        cuts = [i for i, ref in enumerate(refs) if i in (0, len(refs)-1) or ref in gates or visits[ref] > 1]
        for start, end in pairwise(cuts):
            corridors.append(dict(segment_id=f'OSM_W{wid}_{start}', from_node=refs[start], to_node=refs[end],
                                  route_id=f'https://www.openstreetmap.org/way/{wid}',
                                  street_name=tags.get('name:fa', tags.get('name', '')),
                                  vertices=[nodes[n] for n in refs[start:end+1]]))
    network = Network(station_id=station_id, entrances=sorted(gates), corridors=corridors, attribution=ATTRIBUTION)
    draft = network.model_dump(exclude_unset=True)
    # The strict Network schema refuses drafts until a reviewer removes this field.
    draft['review_required'] = dict(omitted_ways=omitted, retained_ways={wid: tags['highway'] for wid, (tags, _) in ways.items()})
    return draft


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('extract', type=Path)
    parser.add_argument('--station-id', required=True)
    parser.add_argument('--entrance', action='append', required=True, help='Repeat for each verified OSM node ID.')
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    try:
        draft = build_draft(args.extract, args.station_id, args.entrance)
        args.output.parent.mkdir(parents=True, exist_ok=True)
        with args.output.open('x', encoding='utf-8') as stream:
            json.dump(draft, stream, ensure_ascii=False, indent=2)
        omissions = draft['review_required']['omitted_ways']
        print(f"Review required: {len(draft['corridors'])} candidate segments, {len(omissions)} omitted ways.")
    except (ET.ParseError, KeyError, ValueError, OSError) as exc:
        parser.error(str(exc))


if __name__ == '__main__':
    main()
