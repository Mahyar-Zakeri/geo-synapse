"""Preview an explicit, bidirectional pedestrian network. Never snap or mutate study points."""
from collections import defaultdict
from heapq import heappop, heappush
from math import isfinite
from statistics import mean

from app.services.sampling_service import haversine_distance


def coordinate(pair):
    if not (isinstance(pair, list) and len(pair) == 2
            and all(type(v) in (int, float) and -180 <= v <= 180 and isfinite(v) for v in pair)
            and -90 <= pair[1] <= 90):
        raise ValueError('مختصات را در WGS84 به ترتیب طول و عرض جغرافیایی وارد کنید.')
    return tuple(pair)


def shortest_paths(graph, entrances):
    distances = {}
    queue = [(0, key, pt) for key, pt in sorted(entrances.items())]
    while queue:
        d, key, node = heappop(queue)
        if node in distances:
            continue
        distances[node] = (d, key)
        for neighbor, length in graph[node]:
            if neighbor not in distances:
                heappush(queue, (d + length, key, neighbor))
    return distances


def feature(kind, coordinates, **properties):
    return dict(type='Feature', geometry=dict(type=kind, coordinates=coordinates), properties=properties)


def analyze_network(station_id, network, step=25, scores=None, allowed_images=()):
    if (network.get('type') != 'FeatureCollection' or not isinstance(network.get('features'), list)
            or not 1 <= len(network['features']) <= 10000 or not 5 <= step <= 100):
        raise ValueError('فایل GeoJSON باید بین ۱ و ۱۰٬۰۰۰ عارضه داشته باشد. گام مجاز ۵ تا ۱۰۰ متر است.')
    if network.get('station_id', station_id) != station_id:
        raise ValueError('این شبکه برای ایستگاه دیگری است.')
    graph, entrances, segments = defaultdict(list), {}, {}
    used, allowed = set(), set(allowed_images)
    for row in network['features']:
        if (not isinstance(row, dict) or row.get('type') != 'Feature'
                or not isinstance(row.get('properties'), dict) or not isinstance(row.get('geometry'), dict)):
            raise ValueError('ساختار عارضه، هندسه یا مشخصات معتبر نیست.')
        props, geom = row['properties'], row['geometry']
        coords = geom.get('coordinates')
        kind = geom.get('type')
        if kind not in ('Point','LineString'):
            raise ValueError('فقط نقطهٔ ورودی و خط قطعهٔ پیاده قابل پردازش است.')
        entrance = kind == 'Point'
        field = 'entrance_id' if entrance else 'segment_id'
        key = props.get(field)
        if (not isinstance(key, str) or not key.strip() or key != key.strip() or len(key) > 100
                or key in (entrances if entrance else segments)):
            raise ValueError(f'مقدار {field} باید متنی، یکتا و بدون فاصله در ابتدا و انتها باشد.')
        if entrance:
            entrances[key] = coordinate(coords)
            continue
        if not isinstance(coords, list) or not 2 <= len(coords) <= 5000:
            raise ValueError('هر قطعه باید حداقل دو رأس داشته باشد.')
        line = [coordinate(c) for c in coords]
        parts = [haversine_distance(a[1], a[0], b[1], b[0]) for a,b in zip(line, line[1:])]
        length = sum(parts)
        if not all(parts) or length > 10000 or line[0] == line[-1]:
            raise ValueError(f'رأس تکراری، حلقهٔ بسته یا طول بیش از ۱۰ کیلومتر در قطعهٔ {key}')
        ids = props.get('image_ids', [])
        if (not isinstance(ids, list) or any(not isinstance(i,str) or i not in allowed for i in ids)
                or len(set(ids)) != len(ids) or used.intersection(ids)):
            raise ValueError(f'شناسهٔ عکس تکراری یا تأییدنشده در قطعهٔ {key}')
        used.update(ids)
        graph[line[0]].append((line[-1], length))
        graph[line[-1]].append((line[0], length))
        segments[key] = line, parts, length, ids, props
    if not entrances or not segments or any(pt not in graph for pt in entrances.values()):
        raise ValueError('ورودی و قطعه لازم است. مختصات هر ورودی باید دقیقاً بر انتهای یکی از قطعات منطبق باشد.')
    distances = shortest_paths(graph, entrances)
    access = {100:0., 200:0., 300:0.}
    rows = [feature('Point', pt, entrance_id=key) for key, pt in entrances.items()]
    samples = []
    total = connected = covered = weighted = 0.
    isolated = 0
    for key, (line, parts, length, ids, props) in segments.items():
        total += length
        reachable = line[0] in distances
        values = [(scores or {}).get(i) for i in ids]
        values = [v for v in values if v is not None]
        quality = mean(values) if values else None
        extra = dict(segment_id=key, length_m=round(length,3), image_ids=ids, valid_views=len(values),
                     connected=reachable, quality=quality, distance_m=None, entrance=None,
                     quality_class=('INSUFFICIENT_DATA' if quality is None else 'LOW_QUALITY'
                                    if quality < 3 else 'MODERATE_QUALITY' if quality < 4 else 'HIGH_QUALITY'))
        for field in ('sidewalk_side','route_id','street_name'):
            if isinstance(props.get(field), str):
                extra[field] = props[field]
        if reachable:
            connected += length
            a, b = distances[line[0]], distances[line[-1]]
            d, entrance = min(a,b)
            extra.update(distance_m=round(d,3), entrance=entrance)
            if quality is not None:
                weighted += quality * length
                covered += length
            for radius in access:
                access[radius] += min(length, max(0, radius-a[0]) + max(0, radius-b[0]))
            # Centre the regular grid on each edge, including a midpoint on short edges.
            count = max(1, int(length // step))
            if len(samples) + count > 30000:
                raise ValueError('بیش از ۳۰ هزار نمونه. گام بزرگ‌تر یا شبکهٔ کوچک‌تری انتخاب کنید.')
            j, start = 0, 0.
            for i in range(count):
                x = (length-(count-1)*step)/2 + i*step
                while j+1 < len(parts) and x > start + parts[j]:
                    start += parts[j]
                    j += 1
                point = [u+(v-u)*(x-start)/parts[j] for u,v in zip(line[j],line[j+1])]
                dist, source = min((a[0]+x,a[1]), (b[0]+length-x,b[1]))
                samples.append(feature('Point', point, segment_id=key, offset_m=round(x,3),
                                       distance_m=round(dist,3), entrance=source, proposed=True))
        else:
            isolated += 1
        rows.append(feature('LineString',line,**extra))
    return dict(network=dict(type='FeatureCollection', station_id=station_id, features=rows),
                samples=dict(type='FeatureCollection', station_id=station_id, step_m=step, features=samples),
                summary=dict(segments=len(segments), entrances=len(entrances), disconnected=isolated,
                    length_m=total, connected_m=connected, accessible_length_m=access,
                    scored_m=covered, coverage=covered/connected if connected else None,
                    weighted_quality=weighted/covered if covered else None))
