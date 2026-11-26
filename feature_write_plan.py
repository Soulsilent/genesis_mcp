"""Validation and dry-run planning for Genesis feature commands.

This module never connects to Genesis and never executes a command.
The returned commands require an explicitly verified editor group, layer and units.
"""
import math
import re
from fractions import Fraction


def _number(value, name):
    try:
        valid = not isinstance(value, bool) and isinstance(value, (float, int)) and math.isfinite(value)
    except OverflowError:
        valid = False
    if not valid:
        raise ValueError(f'{name} must be a finite number')
    return '0' if value == 0 else format(value, '.12g')


def _token(value, name):
    if not isinstance(value, str) or len(value) > 128 or not re.fullmatch(r'[A-Za-z0-9_.+-]+', value):
        raise ValueError(f'{name} contains unsupported characters')
    return value


def _point(point, name):
    if not isinstance(point, (list, tuple)) or len(point) != 2:
        raise ValueError(f'{name} must contain exactly two coordinates')
    x, y = _number(point[0], name + '.x'), _number(point[1], name + '.y')
    if abs(point[0]) > 2540 or abs(point[1]) > 2540:
        raise ValueError(f'{name} coordinate must be within +/-2540 mm')
    return x, y


def _segments_intersect(a, b, c, d):
    if (max(a[0], b[0]) < min(c[0], d[0]) or max(c[0], d[0]) < min(a[0], b[0])
            or max(a[1], b[1]) < min(c[1], d[1]) or max(c[1], d[1]) < min(a[1], b[1])):
        return False
    def cross(p, q, r):
        return (q[0] - p[0]) * (r[1] - p[1]) - (q[1] - p[1]) * (r[0] - p[0])
    def on(p, q, r):
        return min(p[0], q[0]) <= r[0] <= max(p[0], q[0]) and min(p[1], q[1]) <= r[1] <= max(p[1], q[1])
    v1, v2, v3, v4 = cross(a, b, c), cross(a, b, d), cross(c, d, a), cross(c, d, b)
    if v1 == 0 and on(a, b, c) or v2 == 0 and on(a, b, d) or v3 == 0 and on(c, d, a) or v4 == 0 and on(c, d, b):
        return True
    return ((v1 > 0) != (v2 > 0)) and ((v3 > 0) != (v4 > 0))


def plan_feature(feature):
    if not isinstance(feature, dict):
        raise ValueError('feature must be an object')
    kind = feature.get('kind')
    fields = {
        'circle': {'kind', 'position', 'diameter_mm', 'polarity'},
        'pad': {'kind', 'position', 'symbol', 'polarity'},
        'line': {'kind', 'start', 'end', 'symbol', 'polarity'},
        'arc': {'kind', 'start', 'end', 'center', 'symbol', 'direction', 'polarity'},
        'text': {'kind', 'position', 'text', 'font', 'width_mm', 'height_mm', 'width_factor', 'polarity'},
        'surface': {'kind', 'vertices', 'polarity'},
    }
    if not isinstance(kind, str) or kind not in fields:
        raise ValueError('kind must be circle, line, pad, text, surface or arc')
    unknown = set(feature) - fields[kind]
    if unknown:
        raise ValueError(f'unsupported fields for {kind}: {sorted(map(str, unknown))}')
    polarity = feature.get('polarity', 'positive')
    if polarity not in ('positive', 'negative'):
        raise ValueError('polarity must be positive or negative')
    if kind == 'line':
        xs, ys = _point(feature.get('start'), 'start')
        xe, ye = _point(feature.get('end'), 'end')
        if (xs, ys) == (xe, ye):
            raise ValueError('line endpoints must differ')
        symbol = _token(feature.get('symbol'), 'symbol')
        return [f'add_line,attributes=no,xs={xs},ys={ys},xe={xe},ye={ye},symbol={symbol},polarity={polarity}']
    if kind == 'circle':
        x, y = _point(feature.get('position'), 'position')
        diameter = _number(feature.get('diameter_mm'), 'diameter_mm')
        diameter_um = Fraction(diameter) * 1000
        if not 1 <= diameter_um <= 2540000 or diameter_um.denominator != 1:
            raise ValueError('diameter_mm must be a whole micrometre, between 0.001 and 2540 mm')
        symbol = f'r{diameter_um.numerator}'
        return [f'add_pad,attributes=no,x={x},y={y},symbol={symbol},polarity={polarity},angle=0,mirror=no,nx=1,ny=1,dx=0,dy=0,xscale=1,yscale=1']
    if kind == 'pad':
        x, y = _point(feature.get('position'), 'position')
        symbol = _token(feature.get('symbol'), 'symbol')
        return [f'add_pad,attributes=no,x={x},y={y},symbol={symbol},polarity={polarity},angle=0,mirror=no,nx=1,ny=1,dx=0,dy=0,xscale=1,yscale=1']
    if kind == 'text':
        x, y = _point(feature.get('position'), 'position')
        text = _token(feature.get('text'), 'text')
        font = _token(feature.get('font'), 'font')
        width = _number(feature.get('width_mm'), 'width_mm')
        height = _number(feature.get('height_mm'), 'height_mm')
        factor = _number(feature.get('width_factor', 1), 'width_factor')
        if not all(1e-6 <= float(v) <= 2540 for v in (width, height)) or not 1e-6 <= float(factor) <= 1000:
            raise ValueError('text sizes must be between 1e-6 and 2540 mm and width_factor between 1e-6 and 1000')
        return [f'add_text,attributes=no,type=string,x={x},y={y},text={text},x_size={width},y_size={height},w_factor={factor},polarity={polarity},angle=0,mirror=no,fontname={font},ver=1']
    if kind == 'surface':
        points = feature.get('vertices')
        if not isinstance(points, list) or not 3 <= len(points) <= 1000:
            raise ValueError('surface requires 3 to 1000 vertices')
        vertices = [_point(point, f'vertices[{i}]') for i, point in enumerate(points)]
        if vertices[0] == vertices[-1]:
            vertices.pop()
        if len(vertices) < 3 or len(set(vertices)) != len(vertices):
            raise ValueError('surface vertices must contain at least three distinct points without duplicates')
        numeric = [(Fraction(x), Fraction(y)) for x, y in vertices]
        count = len(numeric)
        for i in range(count):
            a, b, c = numeric[i - 1], numeric[i], numeric[(i + 1) % count]
            cross = (b[0] - a[0]) * (c[1] - b[1]) - (b[1] - a[1]) * (c[0] - b[0])
            dot = (b[0] - a[0]) * (c[0] - b[0]) + (b[1] - a[1]) * (c[1] - b[1])
            if cross == 0 and dot < 0:
                raise ValueError('adjacent surface edges must not overlap or reverse')
        for i in range(count):
            for j in range(i + 1, count):
                if j == i + 1 or (i == 0 and j == count - 1):
                    continue
                if _segments_intersect(numeric[i], numeric[(i + 1) % count], numeric[j], numeric[(j + 1) % count]):
                    raise ValueError('surface polygon edges must not intersect or touch')
        area = sum(numeric[i][0] * numeric[(i + 1) % count][1] - numeric[(i + 1) % count][0] * numeric[i][1] for i in range(count))
        if area == 0:
            raise ValueError('surface area must be nonzero')
        x, y = vertices[0]
        commands = ['add_surf_strt,surf_type=feature', f'add_surf_poly_strt,x={x},y={y}']
        commands.extend(f'add_surf_poly_seg,x={x},y={y}' for x, y in vertices[1:] + vertices[:1])
        return commands + ['add_surf_poly_end', f'add_surf_end,attributes=no,polarity={polarity}']
    if kind == 'arc':
        xs, ys = _point(feature.get('start'), 'start')
        xe, ye = _point(feature.get('end'), 'end')
        xc, yc = _point(feature.get('center'), 'center')
        direction = feature.get('direction')
        if direction not in ('cw', 'ccw'):
            raise ValueError('direction must be cw or ccw')
        if (xs, ys) == (xe, ye):
            raise ValueError('full-circle arc is not supported; use an explicit pad or split arcs')
        r1 = math.hypot(float(xs)-float(xc), float(ys)-float(yc))
        r2 = math.hypot(float(xe)-float(xc), float(ye)-float(yc))
        if not math.isfinite(r1) or not math.isfinite(r2) or r1 < 1e-6 or not math.isclose(r1, r2, rel_tol=1e-7, abs_tol=1e-9):
            raise ValueError('arc endpoints must lie on the same nonzero radius')
        symbol = _token(feature.get('symbol'), 'symbol')
        return [f'add_arc,attributes=no,xs={xs},ys={ys},xe={xe},ye={ye},xc={xc},yc={yc},symbol={symbol},polarity={polarity},direction={direction}']
    raise ValueError('kind must be circle, line, pad, text, surface or arc')
