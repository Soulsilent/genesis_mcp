"""Internal feature-write execution scaffold; not an MCP tool.

Caller must acquire the Genesis process lock, obtain human authorization, and
independently verify the PID, job, step and group. This module never saves or
closes jobs and cannot restore the user's editor state.

Unit contract: a frozen plan is always expressed in
``feature_write_plan.CANONICAL_UNIT`` (millimetres).  A channel may apply a
different numeric input unit to the same COM argument (live-proven on Genesis
10.05: Gateway reads ``xs=5`` as 5 inches and stores 127 mm while the
in-process script reads the same argument as 5 mm, although ``get_units``
reports ``mm`` on both).  The conversion happens exactly once, at the single
place in :func:`_execute_frozen` where a plan command becomes COM text, and is
skipped when the plan unit already equals the channel unit.
"""
from __future__ import annotations

import math
import re
from fractions import Fraction
from feature_write_plan import CANONICAL_UNIT, UNIT_IN_MM, normalize_unit, plan_feature


class WriteFailure(RuntimeError):
    def __init__(self, phase, command, completed, cause, may_have_written, may_have_changed_context=False, surface_state_unknown=False, completed_features=0, active_feature=None):
        self.phase = phase
        self.command = command
        self.completed = list(completed)
        self.may_have_written = may_have_written
        self.may_have_changed_context = may_have_changed_context
        self.surface_state_unknown = surface_state_unknown
        self.completed_features = completed_features
        self.active_feature = active_feature
        self.cause = str(cause)
        super().__init__(f'{phase}: {command}: {cause}; completed_commands={len(completed)}; '
                         f'completed_features={completed_features}; active_feature={active_feature}; '
                         f'partial_write_possible={may_have_written}; context_change_possible={may_have_changed_context}; '
                         f'surface_state_unknown={surface_state_unknown}; no rollback performed')


def compare_reviewed_manifest(reviewed_bytes, candidate_bytes):
    """Compare immutable manifest bytes; this is not proof of human authorization."""
    if not isinstance(reviewed_bytes, bytes) or not isinstance(candidate_bytes, bytes):
        raise ValueError('manifest snapshots must be immutable bytes')
    if not reviewed_bytes or not candidate_bytes or len(reviewed_bytes) > 4_000_000 or len(candidate_bytes) > 4_000_000:
        raise ValueError('manifest snapshot is empty or too large')
    if reviewed_bytes != candidate_bytes:
        raise ValueError('reviewed manifest does not match rebuilt candidate')
    return True


def verify_reviewed_operation(reviewed_bytes, pid, job, step, layers, features, *, build_manifest, canonicalize):
    """Rebuild and compare a reviewed artifact offline; does not authorize execution."""
    if not isinstance(reviewed_bytes, bytes) or not reviewed_bytes or len(reviewed_bytes) > 4_000_000:
        raise ValueError('reviewed manifest must be non-empty immutable bytes of at most 4000000 bytes')
    if not callable(build_manifest) or not callable(canonicalize):
        raise ValueError('manifest builder and canonicalizer are required')
    candidate = build_manifest(pid, job, step, layers, features)
    canonical = canonicalize(candidate)
    compare_reviewed_manifest(reviewed_bytes, canonical)
    return canonical


# Exact command grammar for frozen feature plans.  Every accepted command must
# be byte-for-byte derivable from the corresponding feature_write_plan builder;
# anything else (including destructive verbs such as sel_delete_* or change_*)
# is rejected because the verb itself is absent from the table.
_MAX_COMMAND_LENGTH = 4096
_MAX_FEATURE_COMMANDS = 1200
_MAX_ATTRIBUTES = 32
_TEXT_LIMIT = 256  # feature_write_plan._text limit
_COORDINATE_LIMIT_MM = 2540.0
_TEXT_SIZE_MAX_MM = 2540.0
_SCALE_MIN = 1e-6
_SCALE_MAX = 1000.0
_COUNT_MAX = 10000
# Defence in depth for feature_write_plan.MAX_PAD_COPIES: one add_pad may not
# expand into more copies than a reviewer could inspect.  Hand-built manifests
# are rejected here even when they bypass the planner.
_MAX_PAD_COPIES = 1000
# Live Genesis 10.05 probe: add_pad angle is a discrete option (30 and 45 fail
# with 126011 Illegal option value; 0/90/180/270 are accepted).  The plan also
# limits add_text angle to that set, so the executor mirrors it.
_ANGLE_OPTIONS = ('0', '90', '180', '270')
# Live Genesis 10.05 probe: add_pad dx/dy are micrometres (dx=1000 moves the
# array element by 1 mm; dx=0.5 is also accepted) while x/y are millimetres.
_DISTANCE_LIMIT_UM = 2540000.0
_NUMBER_RE = re.compile(r'-?(?:0|[1-9]\d*)(?:\.\d+)?(?:[eE][-+]?\d+)?')
_COUNT_RE = re.compile(r'[1-9]\d{0,4}')
_TOKEN_RE = re.compile(r'[A-Za-z0-9_.+-]{1,128}')
_ATTRIBUTE_NAME_RE = re.compile(r'[A-Za-z0-9_.+-]{1,128}')

#: Numeric input unit that each channel applies to a COM argument, which is
#: NOT the unit ``get_units`` reports.  Live Genesis 10.05: Gateway stores
#: ``xs=5`` as 127 mm (input read as inches) while an in-process script
#: (Socket/PIPE) stores the same argument as 5 mm (input read as millimetres).
#: Any channel absent here defaults to :data:`CANONICAL_UNIT`.  This table is
#: the only place a channel's unit may be declared; it is never detected by
#: probing Genesis, and no automatic unit sniffing is performed.
CHANNEL_INPUT_UNIT = {'gateway': 'inch'}

#: COM fields that carry a millimetre coordinate and are therefore rewritten
#: when a command stream is converted to another channel unit.  Everything
#: else -- including ``dx``/``dy`` (already integer micrometres), ``symbol``,
#: ``angle``, ``direction``, ``nx``/``ny``, ``xscale``/``yscale``, text sizes
#: and ratios -- is unit-independent and copied byte-for-byte.
_COORDINATE_FIELDS = frozenset(('x', 'y', 'xs', 'ys', 'xe', 'ye', 'xc', 'yc'))


def channel_name(root):
    """Return the lower-case transport name of ``root`` (``gateway``/``socket``)."""
    mode = getattr(getattr(root, 'mode', None), 'name', '')
    return mode.lower() if isinstance(mode, str) else ''


def channel_input_unit(root):
    """Return the numeric input unit of the channel behind ``root``.

    Unlisted channels default to :data:`CANONICAL_UNIT`; a missing ``mode``
    attribute therefore means millimetres, which keeps mock roots and the
    in-process path byte-identical.
    """
    return CHANNEL_INPUT_UNIT.get(channel_name(root), CANONICAL_UNIT)


def _scaled_text(value, factor):
    """Scale one decimal coordinate and return fixed 7-decimal text."""
    try:
        number = Fraction(value)
    except (ValueError, ZeroDivisionError):
        raise ValueError('coordinate %r is not a plain decimal number' % (value,))
    text = format(float(number * factor), '.7f')
    if text.startswith('-') and float(text) == 0.0:
        text = text[1:]
    return text


def _converted_command(command, factor):
    """Rewrite only the known coordinate fields of one command."""
    head, separator, rest = command.partition(',')
    if not separator:
        return command
    rewritten = []
    changed = False
    for part in rest.split(','):
        key, equals, value = part.partition('=')
        if equals and key in _COORDINATE_FIELDS:
            rewritten.append(key + '=' + _scaled_text(value, factor))
            changed = True
        else:
            rewritten.append(part)
    return head + ',' + ','.join(rewritten) if changed else command


def channel_command(command, *, command_unit=CANONICAL_UNIT, channel_unit=CANONICAL_UNIT):
    """Return one command re-expressed in ``channel_unit``.

    Only ``x``, ``y``, ``xs``, ``ys``, ``xe``, ``ye``, ``xc`` and ``yc`` are
    scaled (mm -> channel unit, e.g. ``/25.4`` for inches) and formatted with
    exactly seven decimals, never scientific notation.  ``dx``/``dy`` are
    integer micrometres and are deliberately untouched, as are ``symbol``,
    ``angle``, ``direction``, ``polarity``, ``attributes``, ``mirror``,
    ``nx``/``ny``, ``xscale``/``yscale``, ``w_factor`` and the text sizes
    ``x_size``/``y_size``/``bar_height``/``bar_width``, which carry no length
    in the caller's unit.  When the units match the command is returned
    unchanged.
    """
    command_unit = normalize_unit(command_unit)
    channel_unit = normalize_unit(channel_unit)
    if command_unit == channel_unit:
        return command
    return _converted_command(command, UNIT_IN_MM[command_unit] / UNIT_IN_MM[channel_unit])


def convert_channel_commands(commands, *, command_unit=CANONICAL_UNIT, channel_unit=CANONICAL_UNIT):
    """Return ``commands`` re-expressed in ``channel_unit``; see :func:`channel_command`.

    The caller must apply this exactly once, where a plan becomes COM text.
    Re-applying it would divide the coordinates a second time, so it is only
    called from :func:`_execute_frozen`.
    """
    return [channel_command(command, command_unit=command_unit, channel_unit=channel_unit)
            for command in commands]


def _contains_control(value):
    return any(ord(char) < 0x20 or 0x7f <= ord(char) <= 0x9f for char in value)


def _finite_number(value, name):
    if not isinstance(value, str) or len(value) > 64 or not _NUMBER_RE.fullmatch(value):
        raise ValueError(f'{name} must be a plain decimal number')
    try:
        number = float(value)
    except (ValueError, OverflowError):
        raise ValueError(f'{name} must be a plain decimal number')
    if not math.isfinite(number):
        raise ValueError(f'{name} must be finite')
    return number


def _rule_coordinate(value, name):
    if abs(_finite_number(value, name)) > _COORDINATE_LIMIT_MM:
        raise ValueError(f'{name} must be within +/-{_COORDINATE_LIMIT_MM:g} mm')


def _rule_distance(value, name):
    if abs(_finite_number(value, name)) > _DISTANCE_LIMIT_UM:
        raise ValueError(f'{name} must be within +/-{int(_DISTANCE_LIMIT_UM)} micrometres')


def _rule_text_size(value, name):
    number = _finite_number(value, name)
    if not _SCALE_MIN <= number <= _TEXT_SIZE_MAX_MM:
        raise ValueError(f'{name} must be between {_SCALE_MIN:g} and {_TEXT_SIZE_MAX_MM:g} mm')


def _rule_scale(value, name):
    number = _finite_number(value, name)
    if not _SCALE_MIN <= number <= _SCALE_MAX:
        raise ValueError(f'{name} must be between {_SCALE_MIN:g} and {_SCALE_MAX:g}')


def _rule_count(value, name):
    if not isinstance(value, str) or not _COUNT_RE.fullmatch(value) or int(value) > _COUNT_MAX:
        raise ValueError(f'{name} must be an integer between 1 and {_COUNT_MAX}')


def _rule_token(value, name):
    if not isinstance(value, str) or not _TOKEN_RE.fullmatch(value):
        raise ValueError(f'{name} must be a token of A-Za-z0-9_.+-')


def _rule_text(value, name):
    if not isinstance(value, str) or not 1 <= len(value) <= _TEXT_LIMIT:
        raise ValueError(f'{name} must be 1 to {_TEXT_LIMIT} characters')
    if ',' in value:
        raise ValueError(f'{name} must not contain a comma')
    if _contains_control(value):
        raise ValueError(f'{name} must not contain control characters')


def _rule_attribute_value(value, name):
    if not isinstance(value, str) or not 1 <= len(value) <= 128:
        raise ValueError(f'{name} must be 1 to 128 characters')
    if ',' in value or '=' in value:
        raise ValueError(f'{name} must not contain a comma or "="')
    if _contains_control(value):
        raise ValueError(f'{name} must not contain control characters')
    if value != value.strip():
        raise ValueError(f'{name} must not have surrounding whitespace')


def _choice_rule(*allowed):
    def rule(value, name):
        if value not in allowed:
            raise ValueError(f'{name} must be one of {"/".join(allowed)}')
    return rule


def _fixed_rule(expected):
    def rule(value, name):
        if value != expected:
            raise ValueError(f'{name} must be {expected}')
    return rule


_FLAG_RULE = _choice_rule('yes', 'no')
_POLARITY_RULE = _choice_rule('positive', 'negative')
_MIRROR_RULE = _choice_rule('no', 'x', 'y')
_DIRECTION_RULE = _choice_rule('cw', 'ccw')
_ANGLE_RULE = _choice_rule(*_ANGLE_OPTIONS)

_PAD_GRAMMAR = (
    ('attributes', _FLAG_RULE), ('x', _rule_coordinate), ('y', _rule_coordinate),
    ('symbol', _rule_token), ('polarity', _POLARITY_RULE), ('angle', _ANGLE_RULE),
    ('mirror', _MIRROR_RULE), ('nx', _rule_count), ('ny', _rule_count),
    ('dx', _rule_distance), ('dy', _rule_distance), ('xscale', _rule_scale),
    ('yscale', _rule_scale),
)
_LINE_GRAMMAR = (
    ('attributes', _FLAG_RULE), ('xs', _rule_coordinate), ('ys', _rule_coordinate),
    ('xe', _rule_coordinate), ('ye', _rule_coordinate), ('symbol', _rule_token),
    ('polarity', _POLARITY_RULE),
)
_TEXT_GRAMMAR = (
    ('attributes', _FLAG_RULE), ('type', _choice_rule('string', 'canned_text')),
    ('x', _rule_coordinate), ('y', _rule_coordinate), ('text', _rule_text),
    ('x_size', _rule_text_size), ('y_size', _rule_text_size), ('w_factor', _rule_scale),
    ('polarity', _POLARITY_RULE), ('angle', _ANGLE_RULE), ('mirror', _MIRROR_RULE),
    ('fontname', _rule_token), ('ver', _fixed_rule('1')),
)
_CHINESE_TEXT_GRAMMAR = (
    ('mirror', _MIRROR_RULE), ('bar_char_set', _fixed_rule('full_ascii')),
    ('fontname', _rule_token), ('x', _rule_coordinate), ('bar_type', _fixed_rule('UPC39')),
    ('bar_height', _fixed_rule('0.178')), ('y', _rule_coordinate), ('text', _rule_text),
    ('bar_width', _fixed_rule('0.008')), ('y_size', _rule_text_size),
    ('ver', _fixed_rule('1')), ('x_size', _rule_text_size), ('angle', _ANGLE_RULE),
    ('bar_add_string_pos', _fixed_rule('top')), ('bar_add_string', _fixed_rule('yes')),
    ('w_factor', _rule_scale), ('bar_background', _fixed_rule('yes')),
    ('polarity', _POLARITY_RULE), ('type', _fixed_rule('string')),
    ('attributes', _FLAG_RULE),
)
_ARC_GRAMMAR = (
    ('attributes', _FLAG_RULE), ('xs', _rule_coordinate), ('ys', _rule_coordinate),
    ('xe', _rule_coordinate), ('ye', _rule_coordinate), ('xc', _rule_coordinate),
    ('yc', _rule_coordinate), ('symbol', _rule_token), ('polarity', _POLARITY_RULE),
    ('direction', _DIRECTION_RULE),
)
_SURF_STRT_GRAMMAR = (('surf_type', _fixed_rule('feature')),)
_SURF_POLY_GRAMMAR = (('x', _rule_coordinate), ('y', _rule_coordinate))
_SURF_END_GRAMMAR = (('attributes', _FLAG_RULE), ('polarity', _POLARITY_RULE))

_COMMAND_GRAMMAR = {
    'add_pad': (_PAD_GRAMMAR,),
    'add_line': (_LINE_GRAMMAR,),
    'add_text': (_TEXT_GRAMMAR, _CHINESE_TEXT_GRAMMAR),
    'add_arc': (_ARC_GRAMMAR,),
    'add_surf_strt': (_SURF_STRT_GRAMMAR,),
    'add_surf_poly_strt': (_SURF_POLY_GRAMMAR,),
    'add_surf_poly_seg': (_SURF_POLY_GRAMMAR,),
    'add_surf_poly_end': ((),),
    'add_surf_end': (_SURF_END_GRAMMAR,),
}
_FEATURE_KINDS = frozenset(('circle', 'pad', 'line', 'text', 'arc', 'surface'))


def _split_command(command):
    if command.endswith(','):
        raise ValueError('malformed command parameter')
    head, _, rest = command.partition(',')
    pairs = []
    if rest:
        for part in rest.split(','):
            key, separator, value = part.partition('=')
            if not separator or not key or not value:
                raise ValueError('malformed command parameter')
            pairs.append((key, value))
    return head, pairs


def _parse_command(command):
    """Return (verb, ordered values) only for an exact table row."""
    head, pairs = _split_command(command)
    rows = _COMMAND_GRAMMAR.get(head)
    if rows is None:
        raise ValueError(f'unsupported command verb {head!r}')
    keys = [key for key, _ in pairs]
    for row in rows:
        if keys != [key for key, _ in row]:
            continue
        values = {}
        for (key, rule), (_, value) in zip(row, pairs):
            rule(value, key)
            values[key] = value
        return head, values
    raise ValueError(f'unexpected parameters or parameter order for {head}')


def _validate_attribute_set(command):
    head, pairs = _split_command(command)
    if head != 'cur_atr_set':
        raise ValueError('attribute command outside an attribute block')
    keys = [key for key, _ in pairs]
    if keys == ['attribute']:
        if not isinstance(pairs[0][1], str) or not _ATTRIBUTE_NAME_RE.fullmatch(pairs[0][1]):
            raise ValueError('attribute name must use only A-Za-z0-9_.+-')
        return
    if keys == ['attribute', 'text', 'option']:
        name, text, option = (value for _, value in pairs)
        if not isinstance(name, str) or not _ATTRIBUTE_NAME_RE.fullmatch(name):
            raise ValueError('attribute name must use only A-Za-z0-9_.+-')
        _rule_attribute_value(text, 'text')
        _rule_attribute_value(option, 'option')
        if text != option:
            raise ValueError('attribute text and option must match')
        return
    raise ValueError('unexpected parameters or parameter order for cur_atr_set')


def _validate_surface_commands(verbs):
    if (len(verbs) < 7 or verbs[0] != 'add_surf_strt' or verbs[1] != 'add_surf_poly_strt'
            or verbs[-2] != 'add_surf_poly_end' or verbs[-1] != 'add_surf_end'):
        raise ValueError('invalid surface command sequence')
    if any(verb != 'add_surf_poly_seg' for verb in verbs[2:-2]):
        raise ValueError('invalid surface command sequence')


def _validate_feature_commands(kind, commands):
    """Validate one frozen feature sequence against the exact plan grammar."""
    if kind not in _FEATURE_KINDS:
        raise ValueError('invalid feature kind')
    if not isinstance(commands, (list, tuple)) or not commands:
        raise ValueError('feature has no commands')
    if len(commands) > _MAX_FEATURE_COMMANDS:
        raise ValueError('feature has too many commands')
    for command in commands:
        if (not isinstance(command, str) or not 1 <= len(command) <= _MAX_COMMAND_LENGTH
                or command != command.strip() or any(char in command for char in '\r\n\x00')):
            raise ValueError('invalid feature command')
    if commands[0] == 'cur_atr_reset':
        if commands.count('cur_atr_reset') != 2 or commands[-1] != 'cur_atr_reset':
            raise ValueError('attribute block must be balanced by exactly two cur_atr_reset commands')
        inner = commands[1:-1]
        sets, geometry = [], []
        for command in inner:
            if command.startswith('cur_atr_'):
                if not command.startswith('cur_atr_set,') or geometry:
                    raise ValueError('cur_atr_set must appear only inside the attribute block prefix')
                _validate_attribute_set(command)
                sets.append(command)
            else:
                geometry.append(command)
        if not 1 <= len(sets) <= _MAX_ATTRIBUTES:
            raise ValueError('attribute block must contain 1 to 32 cur_atr_set commands')
        if not geometry:
            raise ValueError('attribute block must wrap at least one feature command')
        expected_flag = 'yes'
    else:
        for command in commands:
            if command.startswith('cur_atr_'):
                raise ValueError('attribute command outside an attribute block')
        geometry = list(commands)
        expected_flag = 'no'
    parsed = []
    for command in geometry:
        verb, values = _parse_command(command)
        if 'attributes' in values and values['attributes'] != expected_flag:
            raise ValueError('attributes flag does not match the attribute block')
        parsed.append((verb, values))
    verbs = [verb for verb, _ in parsed]
    if kind in ('circle', 'pad'):
        if verbs != ['add_pad']:
            raise ValueError('feature command does not match its kind')
        values = parsed[0][1]
        copies = int(values['nx']) * int(values['ny'])
        if copies > _MAX_PAD_COPIES:
            raise ValueError('pad nx*ny must be at most %d copies; requested %d'
                             % (_MAX_PAD_COPIES, copies))
    elif kind == 'line':
        if verbs != ['add_line']:
            raise ValueError('feature command does not match its kind')
    elif kind == 'text':
        if verbs != ['add_text']:
            raise ValueError('feature command does not match its kind')
    elif kind == 'arc':
        if len(verbs) not in (1, 2) or any(verb != 'add_arc' for verb in verbs):
            raise ValueError('arc feature must contain one arc or two full-circle half arcs')
        if len(parsed) == 2:
            first, second = parsed[0][1], parsed[1][1]
            if not (second['xs'] == first['xe'] and second['ys'] == first['ye']
                    and second['xe'] == first['xs'] and second['ye'] == first['ys']
                    and second['xc'] == first['xc'] and second['yc'] == first['yc']
                    and second['symbol'] == first['symbol'] and second['polarity'] == first['polarity']
                    and second['direction'] == first['direction']):
                raise ValueError('two-arc feature must be one contiguous full circle')
    else:
        _validate_surface_commands(verbs)
    if kind == 'circle':
        values = parsed[0][1]
        for key, expected in (('angle', '0'), ('mirror', 'no'), ('nx', '1'), ('ny', '1'),
                              ('dx', '0'), ('dy', '0'), ('xscale', '1'), ('yscale', '1')):
            if values.get(key) != expected:
                raise ValueError('circle command must use the default pad layout')
    return parsed


def _validate_frozen_manifest(manifest):
    import re
    if not isinstance(manifest, dict):
        raise ValueError('manifest must be an object')
    expected_keys = {'schema', 'pid', 'job_name', 'step_name', 'layer_names', 'work_layer', 'unit', 'features', 'setup_commands', 'runtime_checks', 'effects', 'save_job', 'close_job', 'rollback', 'limitations'}
    if set(manifest) != expected_keys or manifest.get('schema') != 'genesis-feature-write-manifest-v2':
        raise ValueError('manifest has unexpected schema or keys')
    pid = manifest.get('pid')
    if isinstance(pid, bool) or not isinstance(pid, int) or not 1 <= pid <= 0xFFFFFFFF:
        raise ValueError('invalid manifest pid')
    for key in ('job_name', 'step_name'):
        value = manifest.get(key)
        if not isinstance(value, str) or not re.fullmatch(r'[A-Za-z0-9_.+-]{1,128}', value):
            raise ValueError(f'invalid manifest {key}')
    layers = manifest.get('layer_names')
    if not isinstance(layers, list) or not 1 <= len(layers) <= 32 or len(set(layers)) != len(layers):
        raise ValueError('invalid manifest layer_names')
    if any(not isinstance(layer, str) or not re.fullmatch(r'[A-Za-z0-9_.+-]{1,128}', layer) for layer in layers):
        raise ValueError('invalid manifest layer_names')
    if manifest.get('unit') not in (CANONICAL_UNIT, 'inch'):
        raise ValueError('invalid manifest unit')
    if manifest.get('work_layer') != layers[0]:
        raise ValueError('invalid manifest work layer')
    for key in ('runtime_checks', 'effects', 'limitations'):
        if not isinstance(manifest.get(key), list) or any(not isinstance(value, str) for value in manifest[key]):
            raise ValueError(f'invalid manifest {key}')
    if manifest.get('save_job') is not False or manifest.get('close_job') is not False or manifest.get('rollback') is not False:
        raise ValueError('manifest must not save, close, or claim rollback')
    features = manifest.get('features')
    setup = manifest.get('setup_commands')
    if not isinstance(features, list) or not 1 <= len(features) <= 100 or not isinstance(setup, list):
        raise ValueError('invalid manifest feature or setup list')
    if len(setup) > 200 or any(not isinstance(command, str) or len(command) > 4096 or any(char in command for char in '\r\n\x00') for command in setup):
        raise ValueError('invalid manifest setup command')
    setup_prefixes = ('open_job,', 'open_entity,', 'display_layer,', 'work_layer,', 'affected_layer,', 'units,')
    if any(not command.startswith(setup_prefixes) for command in setup):
        raise ValueError('invalid manifest setup command')
    total = 0
    for item in features:
        if not isinstance(item, dict) or not isinstance(item.get('kind'), str) or item['kind'] not in _FEATURE_KINDS:
            raise ValueError('invalid manifest feature')
        commands = item.get('commands')
        if not isinstance(commands, list):
            raise ValueError('invalid manifest feature commands')
        _validate_feature_commands(item['kind'], commands)
        total += len(commands)
    if total > 10000:
        raise ValueError('manifest exceeds command limit')
    return manifest


def freeze_reviewed_operation(reviewed_bytes, pid, job, step, layers, features, *, build_manifest, canonicalize):
    """Produce immutable feature commands after comparison; no authorization is implied."""
    import json
    canonical = verify_reviewed_operation(reviewed_bytes, pid, job, step, layers, features,
                                          build_manifest=build_manifest, canonicalize=canonicalize)
    manifest = _validate_frozen_manifest(json.loads(canonical))
    frozen = (manifest['job_name'], manifest['step_name'], tuple(manifest['layer_names']),
              tuple((item['kind'], tuple(item['commands'])) for item in manifest['features']),
              tuple(manifest['setup_commands']))
    if frozen[0] != job or frozen[1] != step or frozen[2] != tuple(layers):
        raise ValueError('reviewed manifest target mismatch')
    return frozen


def execute_reviewed(root, pid, job, step, layers, features, reviewed_bytes, verify_group, *, build_manifest, canonicalize):
    """Execute a rebuilt reviewed plan in the local Genesis IDE session.

    The manifest's ``unit`` records the caller's declared input unit
    (``mm``/``inch``), but every frozen command is already canonical mm; the
    channel input unit is applied once, inside :func:`_execute_frozen`.
    """
    frozen_job, frozen_step, frozen_layers, plans, setup = freeze_reviewed_operation(
        reviewed_bytes, pid, job, step, layers, features,
        build_manifest=build_manifest, canonicalize=canonicalize)
    return _execute_frozen(root, frozen_job, frozen_step, frozen_layers, plans, verify_group, reviewed_setup=setup)


def execute_reviewed_with_gate(root, pid, job, step, layers, features, reviewed_bytes, verify_group, verify_evidence, *, build_manifest, canonicalize):
    """Execute after caller's local OCR/Gateway/Socket/manual confirmation gate."""
    if not callable(verify_evidence):
        raise ValueError('local confirmation gate is required')
    if verify_evidence(pid, job, step, tuple(layers), reviewed_bytes) is not True:
        raise PermissionError('local confirmation gate rejected operation')
    return execute_reviewed(root, pid, job, step, layers, features, reviewed_bytes, verify_group,
                            build_manifest=build_manifest, canonicalize=canonicalize)


def execute(root, job, step, layers, features, verify_group):
    """Legacy unreviewed entry remains disabled; use execute_reviewed."""
    raise RuntimeError('feature execution disabled: use reviewed manifest workflow')


def _plan_for_tests(root, job, step, layers, features, verify_group):
    """Unexposed simulation helper; use mock roots only, never live Genesis."""
    for name, value in [('job', job), ('step', step)]:
        if not isinstance(value, str) or not re.fullmatch(r'[A-Za-z0-9_.+-]{1,128}', value):
            raise ValueError(f'invalid {name}')
    if not isinstance(layers, list) or not layers or len(layers) > 32:
        raise ValueError('layers must contain 1 to 32 explicit layer names')
    if any(not isinstance(layer, str) or not re.fullmatch(r'[A-Za-z0-9_.+-]{1,128}', layer) for layer in layers) or len(set(layers)) != len(layers):
        raise ValueError('layer names must be valid and unique')
    layers = tuple(layers)
    if not isinstance(features, list) or not 1 <= len(features) <= 100:
        raise ValueError('features must contain 1 to 100 items')
    plans = []
    total_commands = 0
    for feature in features:
        commands = plan_feature(feature)
        total_commands += len(commands)
        if total_commands > 10000:
            raise ValueError('feature plan exceeds 10000 commands; split into separately confirmed operations')
        plans.append((feature['kind'], tuple(commands)))
    plans = tuple(plans)
    return _execute_frozen(root, job, step, layers, plans, verify_group)


def _execute_frozen(root, job, step, layers, plans, verify_group, reviewed_setup=None, *, command_unit=CANONICAL_UNIT):
    """Execute an already validated frozen plan; caller owns authorization and locking.

    ``plans`` are in ``command_unit`` (default canonical mm).  They are
    validated in that unit and converted to the channel's numeric input unit
    exactly once, before the first Genesis call, so a conversion failure can
    never interrupt a partially written operation.
    """
    for name, value in [('job', job), ('step', step)]:
        if not isinstance(value, str) or not re.fullmatch(r'[A-Za-z0-9_.+-]{1,128}', value):
            raise ValueError(f'invalid {name}')
    if (not isinstance(layers, tuple) or not 1 <= len(layers) <= 32
            or any(not isinstance(layer, str) or not re.fullmatch(r'[A-Za-z0-9_.+-]{1,128}', layer) for layer in layers)
            or len(set(layers)) != len(layers)):
        raise ValueError('frozen layer names must be valid and unique')
    if not isinstance(plans, tuple) or not 1 <= len(plans) <= 100:
        raise ValueError('frozen plans must contain 1 to 100 features')
    command_unit = normalize_unit(command_unit)
    channel_unit = channel_input_unit(root)
    command_total = 0
    for kind, commands in plans:
        if not isinstance(kind, str) or kind not in _FEATURE_KINDS or not isinstance(commands, tuple) or not commands:
            raise ValueError('invalid frozen feature plan')
        _validate_feature_commands(kind, commands)
        command_total += len(commands)
    if command_total > 10000:
        raise ValueError('frozen plan exceeds command limit')
    # Single unit-conversion point: canonical plan -> channel COM text.  Doing
    # it before any Genesis call keeps a conversion error from leaving a
    # partially written feature, and every command is converted exactly once.
    sent_plans = tuple((kind, tuple(channel_command(text, command_unit=command_unit, channel_unit=channel_unit)
                                    for text in commands))
                       for kind, commands in plans)
    expected_setup = (f'open_job,job={job}', f'open_entity,job={job},type=step,name={step},iconic=no',
                      *(f'display_layer,name={layer},display=yes,number={index}' for index, layer in enumerate(layers, 1)),
                      f'work_layer,name={layers[0]}', 'affected_layer,mode=all,affected=no',
                      *(f'affected_layer,name={layer},mode=single,affected=yes' for layer in layers), 'units,type=mm')
    if reviewed_setup is not None and reviewed_setup != expected_setup:
        raise ValueError('reviewed setup commands differ from executor setup')
    if not callable(verify_group):
        raise ValueError('independent group identity verification is required')
    done = []
    phase = 'open_job'
    command = ''
    wrote = False
    changed_context = False
    surface_active = False
    completed_features = 0
    active_feature = None

    def call(channel, text, *, write_command=False):
        status = getattr(root, channel)(text)
        if isinstance(status, bool) or not isinstance(status, int) or status != 0:
            raise RuntimeError(f'{channel} status {status!r}')
        answer = root.COMANS
        if not isinstance(answer, str):
            raise RuntimeError(f'{channel} response is not text')
        return answer.strip()

    def scoped(text, is_write=False):
        nonlocal command, wrote, surface_active
        command = 'AUX set_group,group=' + group
        call('AUX', 'set_group,group=' + group)
        command = 'COM ' + text
        if is_write:
            wrote = True
            if text.startswith('add_surf_strt,'):
                surface_active = True
        return call('COM', text, write_command=is_write)

    try:
        command = f'COM open_job,job={job}'
        changed_context = True
        call('COM', f'open_job,job={job}')
        phase = 'open_step'
        command = f'COM open_entity,job={job},type=step,name={step},iconic=no'
        group = call('COM', f'open_entity,job={job},type=step,name={step},iconic=no')
        if not re.fullmatch(r'[A-Za-z0-9_.+-]{1,128}', group):
            raise RuntimeError('invalid or missing editor group')
        phase = 'verify_group'
        command = 'verify_group'
        live_state = verify_group(root, group, job, step)
        if live_state is not True:
            raise RuntimeError('editor group identity not verified')
        phase = 'prepare_layers'
        for index, layer in enumerate(layers, 1):
            scoped(f'display_layer,name={layer},display=yes,number={index}')
        scoped(f'work_layer,name={layers[0]}')
        scoped('affected_layer,mode=all,affected=no')
        for layer in layers:
            scoped(f'affected_layer,name={layer},mode=single,affected=yes')
        # Pin the editor/reporting unit to mm.  This is independent of the
        # channel's numeric input unit (CHANNEL_INPUT_UNIT): get_units reports
        # mm on both channels even when the Gateway reads arguments as inches.
        scoped('units,type=mm')
        phase = 'verify_context'
        def check_context():
            nonlocal command
            if scoped('get_work_layer') != layers[0]:
                raise RuntimeError('work layer mismatch')
            affected = scoped('get_affect_layer').split()
            if len(affected) != len(layers) or set(affected) != set(layers):
                raise RuntimeError('affected layer set mismatch')
            if scoped('get_units').lower() != 'mm':
                raise RuntimeError('unit mismatch')
            command = 'verify_group'
            current_state = verify_group(root, group, job, step)
            if current_state is not True and current_state != live_state:
                raise RuntimeError('editor group or affected-layer context changed')
        check_context()
        phase = 'write'
        for index, (kind, commands) in enumerate(sent_plans):
            active_feature = index
            for text in commands:
                check_context()
                # Dispatch failure can leave a surface builder open.
                scoped(text, is_write=True)
                done.append(text)
                if kind == 'surface' and text.startswith('add_surf_end,'):
                    surface_active = False
            completed_features += 1
            active_feature = None
        expected_records = []
        for _kind, _commands in sent_plans:
            expected_records.extend(_commands)
        return {'status': 'sent', 'commands_completed': done, 'group': group,
                'expected_commands_not_info_records': expected_records,
                'features_completed': completed_features,
                'job': job, 'step': step, 'layers': list(layers),
                'unit': CANONICAL_UNIT, 'command_unit': command_unit,
                'channel': channel_name(root) or None, 'channel_unit': channel_unit,
                'may_have_changed_context': changed_context,
                'warning': 'Commands acknowledged; geometric read-back not performed; no save or rollback.'}
    except Exception as exc:
        raise WriteFailure(phase, command, done, str(exc), wrote, changed_context, surface_active,
                           completed_features, active_feature) from exc
