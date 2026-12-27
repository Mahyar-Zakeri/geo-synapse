# SPDX-License-Identifier: MIT
"""Offline pedestrian service areas and observed length coverage from reviewed corridors."""
import argparse
import json
from collections import defaultdict
from heapq import heappop, heappush
from itertools import accumulate, pairwise, product
from math import inf
from pathlib import Path
from statistics import mean
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

from app.models.evaluation import PROMPT_LEVELS
from app.prompts.rubrics import INDICES_METADATA
from app.services.benchmark_service import MODELS, score, validated_cells
from app.services.sampling_service import haversine_distance

RADII = (100, 200, 300)
INDICATORS = (*INDICES_METADATA, 'overall_quality')
Identifier = Annotated[str, Field(min_length=1)]
SegmentID = Annotated[str, Field(pattern=r"^[A-Za-z0-9_-]+$")]


class Input(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True, allow_inf_nan=False, str_strip_whitespace=True)


class Corridor(Input):
    segment_id: SegmentID
    from_node: Identifier
    to_node: Identifier
    street_name: str = ''
    route_id: str = ''
    sidewalk: str = ''
    vertices: list[Annotated[list[float], Field(min_length=2, max_length=2)]] = Field(min_length=2)


class Assignment(Input):
    image_id: Identifier
    segment_id: SegmentID
    start_m: float = Field(ge=0)
    end_m: float = Field(gt=0)


class Network(Input):
    station_id: Identifier
    attribution: str = ''
    entrances: list[Identifier] = Field(min_length=1)
    corridors: list[Corridor] = Field(min_length=1)
    cohort_id: Identifier | None = None
    dataset_split: Literal['pilot', 'main'] | None = None
    assignments: list[Assignment] = Field(default_factory=list)


def _graph(network):
    adjacency = defaultdict(list)
    positions, offsets = {}, {}
    geometries = set()
    for edge in network.corridors:
        path = tuple(map(tuple, edge.vertices))
        if any(not (-90 <= lat <= 90 and -180 <= lon <= 180) for lat, lon in path):
            raise ValueError('Expected WGS84 [latitude, longitude] vertices.')
        if edge.segment_id in offsets or path in geometries or path[::-1] in geometries:
            raise ValueError('Duplicate segment ID or geometry.')
        geometries.add(path)
        for node, location in ((edge.from_node, path[0]), (edge.to_node, path[-1])):
            if positions.setdefault(node, location) != location:
                raise ValueError(f'Inconsistent endpoint for {node}.')
        lengths = [haversine_distance(*a, *b) for a, b in pairwise(path)]
        if min(lengths) <= 0:
            raise ValueError(f'Zero-length leg in {edge.segment_id}.')
        offsets[edge.segment_id] = list(accumulate(lengths, initial=0.0))
        length = offsets[edge.segment_id][-1]
        adjacency[edge.from_node].append((edge.to_node, length))
        adjacency[edge.to_node].append((edge.from_node, length))

    if set(network.entrances) - positions.keys():
        raise ValueError('An entrance must be a named endpoint in the graph.')
    distances = dict.fromkeys(positions, inf)
    queue = []
    for node in set(network.entrances):
        distances[node] = 0
        heappush(queue, (0, node))
    while queue:
        distance, node = heappop(queue)
        if distance != distances[node]:
            continue
        for neighbor, length in adjacency[node]:
            if distance + length < distances[neighbor]:
                distances[neighbor] = distance + length
                heappush(queue, (distances[neighbor], neighbor))
    return distances, offsets


def _paired_scores(network, report, model, level, indicator):
    # Only use the same judgeable images as the dashboard's six-condition comparison.
    manifest = report['manifest']
    # Legacy pilot maps predate the explicit field. Main always requires three
    # matching split labels on the network, the comparison and its frozen ZIP.
    split = network.dataset_split or 'pilot'
    if (manifest.get('version') != 1 or manifest.get('dataset_split') != split
            or report.get('dataset_split', 'pilot') != split
            or manifest['station_id'] != network.station_id or manifest.get('models') != list(MODELS)
            or not network.cohort_id
            or network.cohort_id != report['cohort_id']):
        raise ValueError('The reviewed network must match the station, study split and cohort.')
    if model not in MODELS or level not in PROMPT_LEVELS or indicator not in INDICATORS:
        raise ValueError('Select a model, prompt level and indicator.')
    images = {view['image_id']: view for view in manifest['images']}
    if len(images) != len(manifest['images']) or not images:
        raise ValueError('Empty or duplicate manifest images.')
    for item in network.assignments:
        if item.image_id not in images:
            raise ValueError('An assigned image is outside the scoring cohort.')
        reviewed = images[item.image_id].get('reviewed_segment_id')
        if reviewed is not None and (not isinstance(reviewed, str) or reviewed.strip() not in ('', item.segment_id)):
            raise ValueError(f'Assignment conflicts with the reviewed segment for {item.image_id}.')
    submission = dict(identities=report['identities'], predictions=report['scores'])
    cells = validated_cells(submission, manifest, images)
    paired = {}
    for iid in images:
        values = {c: score(cells.get(c, {}).get(iid, {}), indicator) for c in product(MODELS, PROMPT_LEVELS)}
        if None not in values.values():
            paired[iid] = values[model, level]
    if set(paired) != set(report['indicators'][indicator]['common_image_ids']):
        raise ValueError('Paired scores differ from the dashboard report.')
    return paired


def _reachable(length, start_distance, end_distance, radius):
    """Union the two reachable ends. A loop can leave an unreachable middle."""
    left = max(0, radius - start_distance)
    right = max(0, radius - end_distance)
    if left + right >= length:
        yield 0, length
    else:
        if left:
            yield 0, left
        if right:
            yield length - right, length


def _line(vertices, offsets, start, end):
    def position(distance):
        for i, (a, b) in enumerate(pairwise(offsets)):
            if distance <= b:
                fraction = (distance - a) / (b - a)
                return [x + fraction * (y - x) for x, y in zip(vertices[i], vertices[i+1])]

    middle = [p for p, d in zip(vertices, offsets) if start < d < end]
    # Station JSON uses [lat, lon], GeoJSON uses [lon, lat].
    return [p[::-1] for p in [position(start), *middle, position(end)]]


def _scenario(network, distances, offsets, intervals, radius, metadata):
    features = []
    total = rated = weighted = 0.0
    for edge in network.corridors:
        marks = offsets[edge.segment_id]
        views = intervals[edge.segment_id]
        spans = _reachable(marks[-1], distances[edge.from_node], distances[edge.to_node], radius)
        for lo, hi in spans:
            # Split at observation boundaries so overlapping images never multiply length.
            cuts = sorted({lo, hi} | {d for a, b, _ in views for d in (a, b) if lo < d < hi})
            for start, end in pairwise(cuts):
                values = [value for a, b, value in views if a <= start and end <= b]
                length = end - start
                total += length
                quality = mean(values) if values else None
                if quality is not None:
                    rated += length
                    weighted += length * quality
                properties = dict(metadata, radius_m=radius, segment_id=edge.segment_id,
                                  sidewalk=edge.sidewalk, route_id=edge.route_id,
                                  start_node=edge.from_node if start == 0 else None,
                                  end_node=edge.to_node if end == marks[-1] else None,
                                  street_name=edge.street_name, start_m=start, end_m=end, length_m=length,
                                  valid_views=len(values), score=quality)
                geometry = dict(type='LineString', coordinates=_line(edge.vertices, marks, start, end))
                features.append(dict(type='Feature', properties=properties, geometry=geometry))
    summary = dict(radius_m=radius, reachable_m=total, rated_m=rated, coverage=rated / total if total else None,
                   station_score=weighted / rated if rated else None)
    return summary, dict(type='FeatureCollection', features=features)


def analyze_network(data, report=None, *, model=None, level=None, indicator='overall_quality'):
    """Return station summaries and clipped GeoJSON layers without altering the runtime."""
    network = Network.model_validate(data)
    distances, offsets = _graph(network)
    intervals = defaultdict(list)
    metadata = dict(station_id=network.station_id, attribution=network.attribution)
    summary = dict(entrances=network.entrances, disconnected_segments=[
        e.segment_id for e in network.corridors if distances[e.from_node] == inf
    ], scenarios=[])
    if report is None:
        if network.assignments or network.cohort_id or network.dataset_split or model or level or indicator != 'overall_quality':
            raise ValueError('Supply a dashboard pilot or main comparison to analyze assignments.')
    else:
        if not network.assignments:
            raise ValueError('Assign images to observed intervals first.')
        paired = _paired_scores(network, report, model, level, indicator)
        seen = set()
        for item in network.assignments:
            if item.image_id in seen:
                raise ValueError('Each image can be assigned only once.')
            seen.add(item.image_id)
            if (item.segment_id not in offsets or item.start_m >= item.end_m
                    or item.end_m > offsets[item.segment_id][-1]):
                raise ValueError(f'Invalid observed interval for {item.image_id}.')
            if item.image_id in paired:
                intervals[item.segment_id].append((item.start_m, item.end_m, paired[item.image_id]))
        identity = report['identities'][model]
        metadata.update(cohort_id=network.cohort_id, dataset_split=report['manifest']['dataset_split'],
                        model=model, level=level, indicator=indicator,
                        model_digest=identity['digest'], runtime=identity['runtime'])
        summary.update(assigned_images=len(seen), paired_images=len(paired), paired_assigned_images=len(seen & paired.keys()))

    summary.update(metadata)
    layers = {}
    for radius in RADII:
        row, layers[radius] = _scenario(network, distances, offsets, intervals, radius, metadata)
        summary['scenarios'].append(row)
    return summary, layers


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('network', type=Path)
    parser.add_argument('--output', type=Path, required=True, help='New directory for summary and QGIS layers')
    parser.add_argument('--report', type=Path, help='Dashboard pilot-report.json or main-report.json')
    parser.add_argument('--model', choices=MODELS)
    parser.add_argument('--level', choices=PROMPT_LEVELS)
    parser.add_argument('--indicator', choices=INDICATORS, default='overall_quality')
    args = parser.parse_args()
    try:
        data = json.loads(args.network.read_text(encoding='utf-8-sig'))
        report = json.loads(args.report.read_text(encoding='utf-8-sig')) if args.report else None
        summary, layers = analyze_network(data, report, model=args.model, level=args.level, indicator=args.indicator)
        args.output.mkdir(parents=True, exist_ok=False)
        files = {'summary.json': summary, **{f'walk-{radius}m.geojson': layer for radius, layer in layers.items()}}
        for filename, value in files.items():
            (args.output / filename).write_text(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False),
                                                encoding='utf-8')
    except (ValueError, KeyError, TypeError, AttributeError, OSError) as exc:
        parser.error(str(exc))


if __name__ == '__main__':
    main()
