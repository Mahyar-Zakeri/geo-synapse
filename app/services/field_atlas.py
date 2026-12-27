# SPDX-License-Identifier: MIT
"""Standalone Persian field map for the pinned Teatr-e Shahr geometry."""
from html import escape
from pathlib import Path
from string import Template

from app.services.walk_report import _projection


def fa(number):
    return str(number).translate(str.maketrans('0123456789.,', '۰۱۲۳۴۵۶۷۸۹٫٬'))


def _paths(layer, project):
    for feature in layer['features']:
        p = feature['properties']
        points = ' '.join('%.2f,%.2f' % project(x, y) for x, y in feature['geometry']['coordinates'])
        kind = 'crossing' if p['crossing'] else 'walk'
        title = escape(p['segment_id']) + ' · ' + fa(round(p['length_m'], 1)) + ' متر'
        yield f'<polyline class="{kind}" points="{points}"><title>{title}</title></polyline>'


def render_atlas(summary, layers, plan, entrances):
    project = _projection(layers)
    xy = project(51.4052694, 35.7012551)
    scale = project(51.4052694, 35.7012551-100/111194.9266)[1] - xy[1]
    bands, options, results, gate_list, marks, targets = [], [], [], [], [], []
    for s in summary['scenarios']:
        r = s['radius_m']
        checked = 'checked' if r == 300 else ''
        bands.append(f'<g class="band r{r}">{"".join(_paths(layers[r], project))}</g>')
        options.append(f'<label><input type="radio" name="radius" value="{r}" {checked}><span>{fa(r)} متر</span></label>')
        results.append(f'<div class="value r{r}"><strong>{fa(format(s["reachable_m"],",.1f"))}</strong> متر مسیر'
                       f'<small>شامل {fa(round(s["mapped_crossing_m"],1))} متر گذرگاه ثبت‌شده</small></div>')
    for i, f in enumerate(entrances['features'], 1):
        p = f['properties']
        x, y = project(*f['geometry']['coordinates'])
        name = escape(p['name'])
        key = 'included' if p['included'] else 'missing'
        marks.append(f'<g class="dot {key}" transform="translate({x:.2f} {y:.2f})"><title>{name}</title>'
                     f'<circle r="6.2"/><text y=".4">{fa(i)}</text></g>')
        cells = ''.join(f'<td>{fa(round(p[f"walk_{r}m"],1)) if p["included"] else "—"}</td>' for r in sorted(layers))
        gate_list.append(f'<tr class="{key}"><th><b>{fa(i)}</b> {name}</th>{cells}</tr>')
    for f in plan['features']:
        x, y = project(*f['geometry']['coordinates'])
        label = escape(f['properties']['target_id'])
        targets.append(f'<circle cx="{x:.2f}" cy="{y:.2f}" r="2.5"><title>{label}</title></circle>')
    source = Path(__file__).resolve().parents[1] / 'templates/field_atlas.html'
    return Template(source.read_text(encoding='utf-8')).substitute(
        options=''.join(options), bands=''.join(bands), results=''.join(results),
        marks=''.join(marks), targets=''.join(targets), gates=''.join(gate_list),
        backdrop=''.join(_paths(layers[300], project)), bar_end=f'{20+scale:.2f}',
        target_count=fa(summary['field_targets']))
