# SPDX-License-Identifier: MIT
"""Build a minimal, attributed ODbL fixture from the station plan and local OSM API files."""
import argparse
import csv
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from xml.etree import ElementTree as ET

from app.services.stop_audit import _tags, audit

COLUMNS = ('candidate_id', 'mode', 'name_fa', 'lat', 'lon', 'lines', 'source_ids', 'status')
PLATFORM_ROLES = ('platform', 'platform_entry_only', 'platform_exit_only')
LICENSE = 'https://opendatacommons.org/licenses/odbl/1-0/'


def _id(value):
    if not re.fullmatch('[0-9]+', value):
        raise ValueError('Unexpected OSM identifier.')
    return value


def _element(parent, kind, attrib, tags):
    node = ET.SubElement(parent, kind, attrib)
    for k, v in tags.items():
        ET.SubElement(node, 'tag', k=k, v=v)
    return node


def strip(raw, mode):
    text = raw.decode('utf-8-sig')
    if '<!DOCTYPE' in text or mode not in ('metro', 'brt'):
        raise ValueError('Unexpected document or transit mode.')
    original = ET.fromstring(text)
    out = ET.Element('osm', version='0.6', upload='never', copyright='© OpenStreetMap contributors',
                     attribution='https://www.openstreetmap.org/copyright', license=LICENSE)
    b = {k: original.find('bounds').attrib[k] for k in ('minlat', 'minlon', 'maxlat', 'maxlon')}
    south, west, north, east = map(float, b.values())
    ET.SubElement(out, 'bounds', b)
    all_nodes, inside, stops = {}, set(), {}
    for node in original.findall('node'):
        if node.get('visible') == 'false':
            continue
        nid = _id(node.attrib['id'])
        all_nodes[nid] = {k: node.attrib[k] for k in ('id', 'lat', 'lon')}
        y, x = float(node.attrib['lat']), float(node.attrib['lon'])
        if not (south <= y <= north and west <= x <= east):
            continue
        inside.add(nid)
        t = _tags(node)
        if mode == 'metro':
            if t.get('railway') == 'subway_entrance':
                labels = {'railway': 'subway_entrance'}
            elif t.get('railway') == 'station' and (t.get('station') == 'subway' or t.get('subway') == 'yes'):
                labels = {'railway': 'station'}
                labels.update({'station': 'subway'} if t.get('station') == 'subway' else {'subway': 'yes'})
            else:
                continue
        else:
            if t.get('public_transport') == 'stop_position':
                continue
            if t.get('highway') == 'bus_stop':
                labels = {'highway': 'bus_stop'}
            elif t.get('public_transport') == 'platform' and t.get('bus') == 'yes':
                labels = {'public_transport': 'platform', 'bus': 'yes'}
            else:
                continue
            if re.fullmatch('[0-9]+', t.get('ref', '')):
                labels['ref'] = t['ref']
        field = 'name:fa' if t.get('name:fa') else 'name'
        if t.get(field):
            labels[field] = t[field]
        stops[nid] = labels

    ways, keep = [], set(stops)
    for way in original.findall('way'):
        t = _tags(way)
        refs = [_id(nd.attrib['ref']) for nd in way.findall('nd')]
        if (way.get('visible') == 'false' or t.get('highway') not in ('footway', 'steps', 'pedestrian')
                or t.get('area') == 'yes' or len(refs) < 2 or refs[0] == refs[-1] or inside.isdisjoint(refs)):
            continue
        ways.append((_id(way.attrib['id']), refs, t['highway']))
        keep.update(refs)
    for nid, attrs in all_nodes.items():
        if nid in keep:
            _element(out, 'node', attrs, stops.get(nid, {}))
    for wid, refs, highway in ways:
        way = ET.SubElement(out, 'way', id=wid)
        for ref in refs:
            ET.SubElement(way, 'nd', ref=ref)
        ET.SubElement(way, 'tag', k='highway', v=highway)

    for relation in original.findall('relation'):
        t = _tags(relation)
        if relation.get('visible') == 'false':
            continue
        if mode == 'brt' and t.get('route') == 'bus':
            expected = sorted(set(re.split(r'[;,]\s*', t.get('ref', ''))) & {str(i) for i in range(101, 111)})
            if not expected:
                continue
            labels = {'route': 'bus', 'ref': ';'.join(expected)}
        elif mode == 'metro' and t.get('public_transport') == 'stop_area':
            labels = {'public_transport': 'stop_area'}
        else:
            continue
        members = []
        for m in relation.findall('member'):
            if m.get('type') != 'node':
                continue
            ref, role = _id(m.attrib['ref']), m.get('role', '')
            if ((mode == 'metro' and (ref in stops or role == 'entrance') and role in ('', 'station', 'entrance'))
                    or (mode == 'brt' and ref in stops and role in PLATFORM_ROLES)):
                members.append((ref, role))
        if any(ref in stops for ref, _ in members):
            rel = _element(out, 'relation', {'id': _id(relation.attrib['id'])}, labels)
            for ref, role in members:
                ET.SubElement(rel, 'member', type='node', ref=ref, role=role)
    for elem in out:
        elem.tail = '\n'
    return ET.tostring(out, encoding='unicode').replace(' />', '/>').encode() + b'\n'


def without_input_hashes(report):
    return {**{k: v for k, v in report.items() if k not in ('candidates_sha256', 'candidates')},
            'candidates': [{k: v for k, v in row.items() if k != 'snapshot_sha256'}
                           for row in report['candidates']]}


def build(candidates, extracts, output):
    initial = audit(candidates, extracts)
    if output.exists() or output.is_symlink():
        raise FileExistsError('Choose a new fixture directory.')
    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=output.parent) as temp:
        stage = Path(temp) / 'fixture'
        stage.mkdir()
        with candidates.open(encoding='utf-8-sig', newline='') as source, (
                stage / 'selected.csv').open('x', encoding='utf-8', newline='') as dest:
            writer = csv.DictWriter(dest, COLUMNS, lineterminator='\n', extrasaction='ignore')
            writer.writeheader()
            for row in csv.DictReader(source):
                if row['status'] != 'selected':
                    continue
                key = row['candidate_id']
                if not re.fullmatch(r'(metro|brt)-[0-9a-f]{16}', key):
                    raise ValueError('Bad ID.')
                filename = key + '.osm'
                (stage / filename).write_bytes(strip((extracts / filename).read_bytes(), row['mode']))
                writer.writerow(row)
        check = audit(stage / 'selected.csv', stage)
        if without_input_hashes(initial) != without_input_hashes(check):
            raise ValueError('Filtering changed the public stop audit. Review the source.')
        stage.rename(output)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('candidates', type=Path)
    parser.add_argument('extracts', type=Path)
    parser.add_argument('output', type=Path)
    args = parser.parse_args()
    build(args.candidates, args.extracts, args.output)
