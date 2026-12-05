"""Validation and dry-run planning for Genesis feature commands.

This module never connects to Genesis and never executes a command.
The returned commands require an explicitly verified editor group, layer and units.

Limitations:
- Attribute values are not inline in the add command. Following
  ``GenesisClasses.current_attribute_set``, they are emitted as
  ``cur_atr_reset`` / ``cur_atr_set,...`` commands around an ``attributes=yes``
  add command, with a trailing ``cur_atr_reset``.
- ``GenesisClasses`` negates pad/text angles as ``(360 - angle) % 360``.  This
  planner emits the supplied angle verbatim as the raw COM argument.  Genesis
  10.05 rejects ``add_pad`` angles outside 90-degree steps (live-proven:
  ``angle=30``/``45`` -> 126011, while 0/90/270 are accepted), so ``angle`` is
  limited to 0/90/180/270 degrees.  ``add_text`` angle is conservatively
  limited to the same set because it has not been live-tested per value.
- ``d_x``/``d_y`` are public millimetres and are emitted as whole micrometres
  (rounded to the nearest micrometre), because COM ``add_pad`` dx/dy are
  micrometres: live ``dx=1000`` shifted by 1 mm while ``dx=0.5`` shifted by
  0.0005 mm.
- An arc accepts either endpoint geometry (``start``/``end``/``center``) or an
  angle form (``center``/``radius_mm``/``start_angle``/``end_angle`` in degrees,
  counter-clockwise from +X; ``direction`` defaults to ``ccw`` only in the
  angle form).  The angle form is converted to endpoints: floating-point noise
  near the centre is snapped, then the usual 12-significant-digit formatting
  applies.  A zero net sweep (including any multiple of 360 degrees) is the
  full-circle case below.
- A full-circle arc is emitted as two ``add_arc`` half-arcs (two Genesis
  features), not as a single feature.
- ``text_type=chinese`` reproduces ``GenesisClasses.add_chinese_text``,
  including its ``bar_*`` arguments; the bundled interface exposes no
  ``type=chinese`` value, so none is invented here.
- ``mirror`` is accepted as ``no``, ``x`` or ``y``; the interface only pins the
  ``no`` default, and x/y are not live-verified (a round symbol cannot show it).
- ``n_x`` * ``n_y`` is capped at :data:`MAX_PAD_COPIES` (1000) pad copies per
  feature, although each factor keeps its own 1..10000 range: one ``add_pad``
  that would expand into 10^8 pads cannot be reviewed and cannot be rolled
  back, so the product is refused instead.
- text and attribute values reject every C0/C1 control character (comma,
  ``=`` and surrounding-whitespace rules are unchanged).  The executor's
  command grammar already rejected them; aligning the planner means a preview
  cannot mint an approvable sha256 for a plan the executor refuses.
- Attribute plans are a balanced ``cur_atr_reset`` / ``cur_atr_set,...`` /
  ``add_*`` / ``cur_atr_reset`` block; consumers must accept the whole block.
- Units are explicit, never detected.  ``plan_feature(feature, unit=...)``
  interprets every length in the caller-supplied unit and immediately
  normalises it to :data:`CANONICAL_UNIT` (``mm``): inch is multiplied by
  exactly 25.4.  Every rule, bound and error message below is therefore
  millimetre-based, and the returned commands are always millimetres.  A
  command stream is re-expressed in a channel's numeric input unit only when
  it is about to be sent (see ``feature_write_execute.CHANNEL_INPUT_UNIT``).
  ``unit`` is ``'mm'`` or ``'inch'`` (case-insensitive); anything else raises
  ``ValueError``.  There is no default guess and no alias such as ``mil``.
"""
import math
import re
from fractions import Fraction

#: The unit every internal rule and every emitted command uses.  Public
#: ``feature`` dicts may be declared in another unit, but they are normalised
#: to this one before any validation happens.
CANONICAL_UNIT = 'mm'

#: Exact millimetres in one unit of each accepted caller unit.  ``inch`` is
#: exactly 25.4 mm, so the conversion is a rational number, not a rounded one.
#: ``feature_write_execute`` reuses this map for channel conversion.
UNIT_IN_MM = {'mm': Fraction(1), 'inch': Fraction(127, 5)}

#: Public ``feature`` fields whose value is one length in the caller's unit.
_LENGTH_FIELDS = ('diameter_mm', 'width_mm', 'height_mm', 'radius_mm', 'd_x', 'd_y')
#: Public ``feature`` fields whose value is one ``[x, y]`` point.
_POINT_FIELDS = ('position', 'start', 'end', 'center')
#: Public ``feature`` fields whose value is a list of ``[x, y]`` points.
_VERTEX_FIELDS = ('vertices',)

#: Hard cap on one ``add_pad`` array: ``n_x * n_y`` (see the docstring above).
MAX_PAD_COPIES = 1000


def normalize_unit(unit):
    """Return ``'mm'`` or ``'inch'``; anything else raises ``ValueError``.

    The unit is the caller's explicit declaration.  It is never guessed from
    a file, a session or a previous call, and no spelling other than ``mm`` or
    ``inch`` is accepted (case-insensitive only), so ``mil``, ``in`` or ``''``
    fail instead of being silently reinterpreted.
    """
    if not isinstance(unit, str) or unit.lower() not in UNIT_IN_MM:
        raise ValueError("unit must be 'mm' or 'inch', got %r" % (unit,))
    return unit.lower()


def _converted_length(value, name, unit):
    """Convert one declared length to canonical millimetres, exactly."""
    try:
        valid = not isinstance(value, bool) and isinstance(value, (float, int)) and math.isfinite(value)
    except OverflowError:
        valid = False
    if not valid:
        raise ValueError(f'{name} must be a finite number')
    return float(Fraction(str(value)) * UNIT_IN_MM[unit])


def _converted_point(value, name, unit):
    """Convert an ``[x, y]`` point; a bad shape is left for ``_point`` to report."""
    if not isinstance(value, (list, tuple)) or len(value) != 2:
        return value
    return [_converted_length(value[0], name + '.x', unit),
            _converted_length(value[1], name + '.y', unit)]


def _canonical_feature(feature, unit):
    """Return ``feature`` with every declared length converted to millimetres.

    Only these fields are converted (they all carry millimetres in the public
    API): ``position``/``start``/``end``/``center`` coordinates, ``vertices``,
    ``diameter_mm``, ``width_mm``, ``height_mm``, ``radius_mm``, ``d_x`` and
    ``d_y``.  Unit-independent fields are copied verbatim: ``angle``,
    ``start_angle``/``end_angle`` (degrees), ``n_x``/``n_y`` (counts),
    ``x_scale``/``y_scale``/``width_factor`` (ratios), and every non-numeric
    field (``symbol``, ``text``, ``font``, ``polarity``, ``mirror``,
    ``direction``, ``attributes``).  A millimetre feature is returned as-is so
    existing output stays byte-identical.
    """
    if unit == CANONICAL_UNIT:
        return feature
    converted = dict(feature)
    for name in _POINT_FIELDS:
        if name in converted:
            converted[name] = _converted_point(converted[name], name, unit)
    for name in _VERTEX_FIELDS:
        if name in converted:
            value = converted[name]
            if isinstance(value, list):
                converted[name] = [_converted_point(point, f'vertices[{index}]', unit)
                                   for index, point in enumerate(value)]
    for name in _LENGTH_FIELDS:
        if name in converted:
            value = converted[name]
            if isinstance(value, (float, int)) and not isinstance(value, bool):
                converted[name] = _converted_length(value, name, unit)
    return converted


def _contains_control(value):
    """True for a C0/C1 control character (the same set the executor rejects)."""
    return any(ord(char) < 0x20 or 0x7f <= ord(char) <= 0x9f for char in value)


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
        raise ValueError(f'{name} must be a non-empty token of at most 128 characters from '
                         'A-Za-z0-9_.+- (no comma, whitespace or "=")')
    return value


def _text(value, name):
    if not isinstance(value, str) or not 1 <= len(value) <= 256:
        raise ValueError(f'{name} must be a non-empty string of at most 256 characters')
    if ',' in value:
        raise ValueError(f'{name} must not contain a comma')
    if _contains_control(value):
        raise ValueError(f'{name} must not contain control characters')
    return value


_ANGLES = (0, 90, 180, 270)


def _angle(value):
    number = _number(value, 'angle')
    if value not in _ANGLES:
        raise ValueError('angle must be one of 0, 90, 180 or 270 degrees')
    return number


def _mirror(value):
    if not isinstance(value, str) or value not in ('no', 'x', 'y'):
        raise ValueError('mirror must be no, x or y')
    return value


def _count(value, name):
    if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= 10000:
        raise ValueError(f'{name} must be an integer between 1 and 10000')
    return str(value)


def _spacing(value, name):
    """Convert a public millimetre spacing to COM micrometres, half away from zero."""
    number = _number(value, name)
    micrometres = Fraction(number) * 1000
    if micrometres >= 0:
        rounded = int(micrometres + Fraction(1, 2))
    else:
        rounded = -int(-micrometres + Fraction(1, 2))
    if abs(rounded) > 2540000:
        raise ValueError(f'{name} must be within +/-2540 mm')
    return str(rounded)


def _scale(value, name):
    number = _number(value, name)
    if not 1e-6 <= float(value) <= 1000:
        raise ValueError(f'{name} must be between 1e-6 and 1000')
    return number


_ATTRIBUTE_NAME = re.compile(r'[A-Za-z0-9_.+-]{1,128}')


def _attribute_commands(feature):
    """Return (prefix, suffix, flag) using GenesisClasses.current_attribute_set."""
    raw = feature.get('attributes')
    if raw is None:
        return [], [], 'no'
    if not isinstance(raw, list):
        raise ValueError('attributes must be a list of strings')
    if len(raw) > 32:
        raise ValueError('attributes must contain at most 32 entries')
    settings = []
    for index, item in enumerate(raw):
        name = f'attributes[{index}]'
        if not isinstance(item, str) or not item or len(item) > 256:
            raise ValueError(f'{name} must be a non-empty string of at most 256 characters')
        if any(char in item for char in ',\r\n\x00'):
            raise ValueError(f'{name} must not contain a comma, carriage return, newline or NUL')
        key, separator, value = item.partition('=')
        if not _ATTRIBUTE_NAME.fullmatch(key):
            raise ValueError(f'{name} attribute name must use only A-Za-z0-9_.+-')
        if separator:
            if not 1 <= len(value) <= 128 or '=' in value or value != value.strip():
                raise ValueError(f'{name} attribute value must be 1 to 128 characters, '
                                 'have no "=" and no surrounding whitespace')
            if _contains_control(value):
                raise ValueError(f'{name} attribute value must not contain control characters')
            settings.append(f'cur_atr_set,attribute={key},text={value},option={value}')
        else:
            settings.append(f'cur_atr_set,attribute={key}')
    if not settings:
        return [], [], 'no'
    return ['cur_atr_reset'] + settings, ['cur_atr_reset'], 'yes'


def _arc_command(xs, ys, xe, ye, xc, yc, symbol, polarity, direction, flag):
    return (f'add_arc,attributes={flag},xs={xs},ys={ys},xe={xe},ye={ye},xc={xc},yc={yc},'
            f'symbol={symbol},polarity={polarity},direction={direction}')


def _point(point, name):
    if not isinstance(point, (list, tuple)) or len(point) != 2:
        raise ValueError(f'{name} must contain exactly two coordinates')
    x, y = _number(point[0], name + '.x'), _number(point[1], name + '.y')
    if abs(point[0]) > 2540 or abs(point[1]) > 2540:
        raise ValueError(f'{name} coordinate must be within +/-2540 mm')
    return x, y


def _arc_radius(value):
    number = _number(value, 'radius_mm')
    radius = float(number)
    if not 1e-6 <= radius <= 2540:
        raise ValueError('radius_mm must be between 1e-6 and 2540 mm')
    return radius


def _arc_angle(value, name):
    number = _number(value, name)
    angle = float(number)
    if not -3600 <= angle <= 3600:
        raise ValueError(f'{name} must be within +/-3600 degrees')
    return angle


def _arc_coordinate(center, offset, radius):
    """Add a computed offset to the centre, snapping only floating-point noise.

    ``cos(90 deg)`` is ``6.1e-17`` rather than zero; without the snap a quarter
    arc would emit ``xe=6.12323399574e-17`` instead of ``xe=0``.  The threshold
    is relative to the radius so the snap also works for very small or very
    large arcs.  No decimal rounding is applied: the usual ``_number``
    formatting (12 significant digits) is what keeps an angle-form command
    byte-identical to the equivalent endpoint-form command.
    """
    scale = max(float(radius), 1e-12)
    if abs(offset) < scale * 1e-12:
        offset = 0.0
    return float(center) + offset


def _arc_endpoint(center_x, center_y, radius, angle):
    radians = math.radians(angle)
    return (_arc_coordinate(center_x, radius * math.cos(radians), radius),
            _arc_coordinate(center_y, radius * math.sin(radians), radius))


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


#: Accepted feature fields per kind.  Anything else is rejected before planning.
_FEATURE_FIELDS = {
    'circle': {'kind', 'position', 'diameter_mm', 'polarity', 'attributes'},
    'pad': {'kind', 'position', 'symbol', 'polarity', 'attributes',
            'angle', 'mirror', 'n_x', 'n_y', 'd_x', 'd_y', 'x_scale', 'y_scale'},
    'line': {'kind', 'start', 'end', 'symbol', 'polarity', 'attributes'},
    'arc': {'kind', 'start', 'end', 'center', 'symbol', 'direction', 'polarity', 'attributes',
            'radius_mm', 'start_angle', 'end_angle'},
    'text': {'kind', 'position', 'text', 'font', 'width_mm', 'height_mm', 'width_factor', 'polarity',
             'attributes', 'text_type', 'angle', 'mirror'},
    'surface': {'kind', 'vertices', 'polarity', 'attributes'},
}

#: Common wrong field names -> the public field that carries the value.  These
#: are hints only: an alias is never accepted in place of the real field.
_FIELD_ALIASES = {
    'from': 'start',
    'to': 'end',
    'x': 'position',
    'y': 'position',
    'points': 'vertices',
    'polygon': 'vertices',
    'center_x': 'center',
    'center_y': 'center',
    'cx': 'center',
    'cy': 'center',
    'radius': 'radius_mm',
    'text_string': 'text',
    'content': 'text',
    'font_name': 'font',
    'rotate': 'angle',
    'angle_deg': 'angle',
    'mirror_x': 'mirror',
    'mirror_y': 'mirror',
    'diameter': 'diameter_mm',
}


def _alias_hint(allowed, unknown):
    """Return a did-you-mean suffix, or '' when no alias applies to this kind."""
    targets = []
    for name in sorted(map(str, unknown)):
        target = _FIELD_ALIASES.get(name)
        if target in allowed and target not in targets:
            targets.append(target)
    if not targets:
        return ''
    return ' (did you mean ' + '/'.join(f"'{target}'" for target in targets) + '?)'


def plan_feature(feature, *, unit=CANONICAL_UNIT):
    """Plan one feature whose lengths are declared in ``unit``.

    ``unit`` is required to be ``'mm'`` or ``'inch'`` (case-insensitive) and
    defaults to :data:`CANONICAL_UNIT` only for old callers; it is never
    inferred.  Inch values are converted to millimetres with the exact factor
    25.4 before any validation, so the returned commands are always in
    millimetres and every bound/message below is millimetre-based.
    """
    unit = normalize_unit(unit)
    if not isinstance(feature, dict):
        raise ValueError('feature must be an object')
    feature = _canonical_feature(feature, unit)
    kind = feature.get('kind')
    if not isinstance(kind, str) or kind not in _FEATURE_FIELDS:
        raise ValueError('kind must be circle, line, pad, text, surface or arc')
    allowed = _FEATURE_FIELDS[kind]
    unknown = set(feature) - allowed
    if unknown:
        raise ValueError(f'unsupported fields for {kind}: {sorted(map(str, unknown))}'
                         + _alias_hint(allowed, unknown))
    polarity = feature.get('polarity', 'positive')
    if polarity not in ('positive', 'negative'):
        raise ValueError('polarity must be positive or negative')
    if kind == 'line':
        xs, ys = _point(feature.get('start'), 'start')
        xe, ye = _point(feature.get('end'), 'end')
        if (xs, ys) == (xe, ye):
            raise ValueError('line endpoints must differ')
        symbol = _token(feature.get('symbol'), 'symbol')
        pre, post, flag = _attribute_commands(feature)
        return pre + [f'add_line,attributes={flag},xs={xs},ys={ys},xe={xe},ye={ye},symbol={symbol},polarity={polarity}'] + post
    if kind == 'circle':
        x, y = _point(feature.get('position'), 'position')
        diameter = _number(feature.get('diameter_mm'), 'diameter_mm')
        diameter_um = Fraction(diameter) * 1000
        if not 1 <= diameter_um <= 2540000 or diameter_um.denominator != 1:
            raise ValueError('diameter_mm must be a whole micrometre, between 0.001 and 2540 mm')
        symbol = f'r{diameter_um.numerator}'
        pre, post, flag = _attribute_commands(feature)
        return pre + [f'add_pad,attributes={flag},x={x},y={y},symbol={symbol},polarity={polarity},angle=0,mirror=no,nx=1,ny=1,dx=0,dy=0,xscale=1,yscale=1'] + post
    if kind == 'pad':
        x, y = _point(feature.get('position'), 'position')
        symbol = _token(feature.get('symbol'), 'symbol')
        angle = _angle(feature.get('angle', 0))
        mirror = _mirror(feature.get('mirror', 'no'))
        nx = _count(feature.get('n_x', 1), 'n_x')
        ny = _count(feature.get('n_y', 1), 'n_y')
        copies = int(nx) * int(ny)
        if copies > MAX_PAD_COPIES:
            raise ValueError(f'n_x * n_y must be at most {MAX_PAD_COPIES} pad copies; '
                             f'requested {copies}')
        dx = _spacing(feature.get('d_x', 0), 'd_x')
        dy = _spacing(feature.get('d_y', 0), 'd_y')
        xscale = _scale(feature.get('x_scale', 1), 'x_scale')
        yscale = _scale(feature.get('y_scale', 1), 'y_scale')
        pre, post, flag = _attribute_commands(feature)
        return pre + [f'add_pad,attributes={flag},x={x},y={y},symbol={symbol},polarity={polarity},angle={angle},'
                      f'mirror={mirror},nx={nx},ny={ny},dx={dx},dy={dy},xscale={xscale},yscale={yscale}'] + post
    if kind == 'text':
        x, y = _point(feature.get('position'), 'position')
        text = _text(feature.get('text'), 'text')
        font = _token(feature.get('font'), 'font')
        width = _number(feature.get('width_mm'), 'width_mm')
        height = _number(feature.get('height_mm'), 'height_mm')
        factor = _number(feature.get('width_factor', 1), 'width_factor')
        if not all(1e-6 <= float(v) <= 2540 for v in (width, height)) or not 1e-6 <= float(factor) <= 1000:
            raise ValueError('text sizes must be between 1e-6 and 2540 mm and width_factor between 1e-6 and 1000')
        text_type = feature.get('text_type', 'string')
        if text_type not in ('string', 'chinese', 'canned'):
            raise ValueError('text_type must be string, chinese or canned')
        angle = _angle(feature.get('angle', 0))
        mirror = _mirror(feature.get('mirror', 'no'))
        pre, post, flag = _attribute_commands(feature)
        if text_type == 'string':
            command = (f'add_text,attributes={flag},type=string,x={x},y={y},text={text},x_size={width},y_size={height},'
                       f'w_factor={factor},polarity={polarity},angle={angle},mirror={mirror},fontname={font},ver=1')
        elif text_type == 'canned':
            command = (f'add_text,attributes={flag},type=canned_text,x={x},y={y},text={text},x_size={width},y_size={height},'
                       f'w_factor={factor},polarity={polarity},angle={angle},mirror={mirror},fontname={font},ver=1')
        else:
            command = (f'add_text,mirror={mirror},bar_char_set=full_ascii,fontname={font},x={x},bar_type=UPC39,'
                       f'bar_height=0.178,y={y},text={text},bar_width=0.008,y_size={height},ver=1,x_size={width},'
                       f'angle={angle},bar_add_string_pos=top,bar_add_string=yes,w_factor={factor},'
                       f'bar_background=yes,polarity={polarity},type=string,attributes={flag}')
        return pre + [command] + post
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
        pre, post, flag = _attribute_commands(feature)
        commands = ['add_surf_strt,surf_type=feature', f'add_surf_poly_strt,x={x},y={y}']
        commands.extend(f'add_surf_poly_seg,x={x},y={y}' for x, y in vertices[1:] + vertices[:1])
        return pre + commands + ['add_surf_poly_end', f'add_surf_end,attributes={flag},polarity={polarity}'] + post
    if kind == 'arc':
        angle_fields = {'radius_mm', 'start_angle', 'end_angle'} & set(feature)
        endpoint_fields = {'start', 'end'} & set(feature)
        if angle_fields and endpoint_fields:
            raise ValueError('arc must use either start/end or radius_mm/start_angle/end_angle, not both')
        full_circle = False
        if angle_fields:
            missing = [name for name in ('radius_mm', 'start_angle', 'end_angle') if name not in feature]
            if missing:
                raise ValueError('arc angle form requires radius_mm, start_angle and end_angle; '
                                 'missing ' + ', '.join(missing))
            center = _point(feature.get('center'), 'center')
            radius = _arc_radius(feature.get('radius_mm'))
            start_angle = _arc_angle(feature.get('start_angle'), 'start_angle')
            end_angle = _arc_angle(feature.get('end_angle'), 'end_angle')
            start_value = _arc_endpoint(float(center[0]), float(center[1]), radius, start_angle)
            sweep = (end_angle - start_angle) % 360
            full_circle = math.isclose(sweep, 0.0, abs_tol=1e-9) or math.isclose(sweep, 360.0, abs_tol=1e-9)
            end_value = start_value if full_circle else _arc_endpoint(
                float(center[0]), float(center[1]), radius, end_angle)
            direction = feature.get('direction', 'ccw')
        else:
            start_value = feature.get('start')
            end_value = feature.get('end')
            direction = feature.get('direction')
        xs, ys = _point(start_value, 'start')
        xe, ye = _point(end_value, 'end')
        xc, yc = _point(feature.get('center'), 'center')
        if direction not in ('cw', 'ccw'):
            raise ValueError('direction must be cw or ccw')
        symbol = _token(feature.get('symbol'), 'symbol')
        pre, post, flag = _attribute_commands(feature)
        if (xs, ys) == (xe, ye) or full_circle:
            radius = math.hypot(float(xs) - float(xc), float(ys) - float(yc))
            if not math.isfinite(radius) or radius < 1e-6:
                raise ValueError('arc radius must be at least 1e-6 mm for a full circle')
            split_x = 2 * float(xc) - float(xs)
            split_y = 2 * float(yc) - float(ys)
            if abs(split_x) > 2540 or abs(split_y) > 2540:
                raise ValueError('full-circle arc split point must be within +/-2540 mm')
            split_x = _number(split_x, 'split point.x')
            split_y = _number(split_y, 'split point.y')
            return pre + [
                _arc_command(xs, ys, split_x, split_y, xc, yc, symbol, polarity, direction, flag),
                _arc_command(split_x, split_y, xs, ys, xc, yc, symbol, polarity, direction, flag),
            ] + post
        r1 = math.hypot(float(xs)-float(xc), float(ys)-float(yc))
        r2 = math.hypot(float(xe)-float(xc), float(ye)-float(yc))
        if not math.isfinite(r1) or not math.isfinite(r2) or r1 < 1e-6 or not math.isclose(r1, r2, rel_tol=1e-7, abs_tol=1e-9):
            raise ValueError('arc start and end must be equidistant from center on one nonzero radius')
        return pre + [_arc_command(xs, ys, xe, ye, xc, yc, symbol, polarity, direction, flag)] + post
    raise ValueError('kind must be circle, line, pad, text, surface or arc')
