"""Length-weighted summaries and seeded permutation inference in metre distances."""
import math
from numbers import Real

import numpy as np
from scipy.sparse import csr_matrix
from scipy.spatial import cKDTree

from app.prompts.rubrics import INDICES_METADATA


def aggregate_segment_scores(evaluations_by_segment, segments_metadata):
    result = []
    for segment in segments_metadata:
        records = evaluations_by_segment.get(segment['segment_id'], [])
        scores = [r['overall_quality'] for r in records if r.get('overall_quality') is not None]
        mean = sum(scores)/len(scores) if scores else None
        indices, counts = {}, {}
        for key in INDICES_METADATA:
            values = [r[key]['score'] for r in records if r.get(key, {}).get('is_judgeable') and r[key]['score'] is not None]
            indices[key] = sum(values)/len(values) if values else None
            counts[key] = len(values)
        result.append(dict(segment_id=segment['segment_id'], street_name=segment['street_name'],
            length_meters=segment['length_meters'], valid_images_count=len(scores),
            mean_overall_quality=mean, indices_means=indices, indices_counts=counts,
            quality_class='INSUFFICIENT_DATA' if mean is None else 'LOW_QUALITY' if mean < 3 else 'MODERATE_QUALITY' if mean < 4 else 'HIGH_QUALITY',
            geometry=dict(start=segment['start'], end=segment['end'],
                vertices=segment.get('vertices', [segment['start'], segment['end']]))))
    return result


def calculate_station_weighted_score(segments):
    valid = [s for s in segments if s['mean_overall_quality'] is not None]
    length = sum(s['length_meters'] for s in valid)
    total = sum(s['length_meters'] for s in segments)
    return dict(station_score=sum(s['mean_overall_quality']*s['length_meters'] for s in valid)/length if length else None,
        evaluated_corridors_length_meters=length, total_corridors_length_meters=total,
        length_coverage_fraction=length/total if total else 0, total_segments_evaluated=len(valid))


_MIN_SUPPORTED = 20
_RADII = (100, 150, 200)
_ALPHA = .05


def _validate(values, coordinates, permutations, seed, radii):
    def number(x):
        return isinstance(x, Real) and not isinstance(x, bool) and math.isfinite(x)

    if (type(permutations) is not int or permutations < 1 or type(seed) is not int or seed < 0
            or any(not number(r) or r <= 0 for r in radii)):
        raise ValueError('Expected positive draws and radii, and a nonnegative integer seed.')
    if len(values) != len(coordinates) or any(not number(v) or not 1 <= v <= 5 for v in values):
        raise ValueError('Provide one finite quality score from 1 to 5 for each point.')
    points = []
    for pair in coordinates:
        if not isinstance(pair, (list, tuple, np.ndarray)) or np.shape(pair) != (2,) or not all(map(number, pair)):
            raise ValueError('Expected pairs of finite latitude and longitude.')
        lat, lon = map(float, pair)
        if not (-90 <= lat <= 90 and -180 <= lon <= 180):
            raise ValueError('Invalid WGS84 coordinates.')
        points.append((lat, 0. if abs(lat) == 90 else -180. if lon == 180 else lon))
    return np.asarray(values, dtype=float), points


def _sphere(points):
    """Cartesian unit vectors permit sparse spherical radius queries across the date line."""
    lat, lon = np.radians(points).T
    return cKDTree(np.column_stack([np.cos(lat)*np.cos(lon), np.cos(lat)*np.sin(lon), np.sin(lat)]))


def _chord(radius):
    return 2 * math.sin(min(math.pi, radius / 6371000) / 2) + 1e-15


def _permutations(x, graph, degree, draws, seed):
    """Use the same unrestricted permutations for both statistics, in bounded batches."""
    n = len(x)
    centered = (x - x.mean()) / x.std()
    inverse = 1 / degree
    expected = -1 / (n - 1)
    norm = centered @ centered
    lag = graph @ centered
    moran = float(centered @ (lag * inverse) / norm)
    # Add the focal observation for Gi* only. Compare absolute numerators because
    # the binary weights, variance and denominator are fixed across permutations.
    count = degree + 1
    denom = np.sqrt(count * (n - count) / (n - 1))
    local = centered + lag
    z = np.divide(local, denom, out=np.zeros(n), where=denom > 0)
    local_hits = np.zeros(n, dtype=np.int64)
    global_hits = 0
    rng = np.random.default_rng(seed)
    batch = max(1, min(256, 262144 // n))
    for start in range(0, draws, batch):
        width = min(batch, draws - start)
        shuffled = rng.permuted(np.broadcast_to(centered, (width, n)), axis=1).T.copy()
        perm_lag = graph @ shuffled
        simulated = np.einsum('ij,ij,i->j', shuffled, perm_lag, inverse) / norm
        global_hits += int(np.count_nonzero(abs(simulated - expected) >= abs(moran - expected) - 1e-12))
        local_hits += np.count_nonzero(abs(perm_lag + shuffled) >= abs(local[:, None]) - 1e-12, axis=1)
    return moran, (global_hits + 1) / (draws + 1), z, (local_hits + 1) / (draws + 1)


def _radius(x, tree, radius, draws, seed, initial_status):
    n = len(x)
    overall = dict(sample_count=n, supported_count=None, isolated_points=None, status=initial_status,
                   morans_i=None, expected_i=None, p_value=None, adjusted_p_value=None,
                   radius_meters=radius, permutations=0, seed=seed, correction='Holm')
    local = [dict(point_index=i, neighbor_count=None, gi_z_score=None, p_value=None, adjusted_p_value=None,
                  correction='Holm', status=initial_status, cluster_type='NOT_TESTED')
             for i in range(n) if n >= _MIN_SUPPORTED]
    result = {'radius_meters': radius, 'global': overall, 'local': local}
    if initial_status:
        return result
    chord = _chord(radius)
    degrees = tree.query_ball_point(tree.data, chord, return_length=True) - 1
    keep = np.flatnonzero(degrees)
    count = len(keep)
    overall.update(supported_count=count, isolated_points=n-count)
    if not count:
        status = 'NO_NEIGHBORS'
    elif count < _MIN_SUPPORTED:
        status = 'INSUFFICIENT_SUPPORT'
    elif np.ptp(x[keep]) <= 1e-12:
        status = 'CONSTANT_VALUES'
    elif np.all(degrees[keep] == count - 1):
        status = 'COMPLETE_GRAPH'
    else:
        status = 'OK'
    overall['status'] = status
    for row, k in zip(local, degrees):
        reason = 'ISOLATED' if k == 0 else 'ALL_NEIGHBORS' if k == count - 1 else status
        row.update(neighbor_count=int(k), status=reason)
    if status != 'OK':
        return result
    # Isolates are outside the population for centering and permutation as well.
    a, b = tree.query_pairs(chord, output_type='ndarray').T
    directed = csr_matrix((np.ones(len(a)), (a, b)), shape=(n, n))
    graph = (directed + directed.T)[keep][:, keep]
    moran, p, z, probs = _permutations(x[keep], graph, degrees[keep], draws, seed)
    overall.update(morans_i=moran, expected_i=-1/(count-1), p_value=p, permutations=draws)
    for index, score, probability in zip(keep, z, probs):
        row = local[index]
        if row['status'] == 'OK':
            row.update(gi_z_score=float(score), p_value=float(probability))
    return result


def _holm(rows, draws):
    tested = sorted((r for r in rows if r['p_value'] is not None), key=lambda r: r['p_value'])
    family = len(tested)
    floor = min(1., family / (draws + 1)) if family else None
    running = 0.
    for rank, r in enumerate(tested):
        running = max(running, min(1., r['p_value'] * (family - rank)))
        r['adjusted_p_value'] = running
        if 'gi_z_score' in r:
            if floor >= _ALPHA:
                r['cluster_type'] = 'RESOLUTION_LIMIT'
            elif running >= _ALPHA:
                r['cluster_type'] = 'NOT_SIGNIFICANT'
            else:
                r['cluster_type'] = 'HOTSPOT_HIGH_QUALITY' if r['gi_z_score'] > 0 else 'COLDSPOT_LOW_QUALITY'
    return dict(tested=family, min_adjusted_p=floor,
                resolution_sufficient=floor < _ALPHA if family else None)


def _analyze(values, coordinates, radii, permutations, seed):
    x, points = _validate(values, coordinates, permutations, seed, radii)
    status = ('INSUFFICIENT_DATA' if len(x) < _MIN_SUPPORTED else
              'DUPLICATE_COORDINATES' if len(set(points)) < len(points) else None)
    tree = None if status else _sphere(points)
    results = [_radius(x, tree, r, permutations, seed, status) for r in radii]
    global_family = _holm([s['global'] for s in results], permutations)
    local_family = _holm([r for s in results for r in s['local']], permutations)
    return dict(radii=results, correction='Holm', global_family=global_family, local_family=local_family,
                permutations=permutations, seed=seed, alpha=_ALPHA, distance='spherical_metres',
                status='EXPLORATORY' if global_family['tested'] else 'NO_INFERENCE')


def calculate_global_morans_i(values, coordinates, permutations=999, seed=42, radius_meters=150):
    return _analyze(values, coordinates, (radius_meters,), permutations, seed)['radii'][0]['global']


def calculate_getis_ord_gi(values, coordinates, permutations=999, seed=42, radius_meters=150):
    return _analyze(values, coordinates, (radius_meters,), permutations, seed)['radii'][0]['local']


def spatial_sensitivity(values, coordinates, permutations=None, seed=42):
    """Explore three distance bands with separate global and local Holm families."""
    if permutations is None:
        # With 3*n tests and only 999 draws, Holm cannot reject at .05 for n >= 17.
        permutations = min(19999, 999 + 60 * len(values))
    return _analyze(values, coordinates, _RADII, permutations, seed)
