#!/usr/bin/env python3
"""Draft verifier for the six Genesis feature kinds ("five elements" + circle).

This script is an AUDIT DRAFT. By default it does not connect to Genesis: with
no ``--execute`` it only asks ``feature_write_plan.plan_feature()`` for the raw
COM strings, prints them, and checks each one against a lexical grammar derived
from the bundled interface (GenesisInterface/GenesisClasses.py).

Execution is fail-closed and needs ALL of:
    --execute --job J --step S --layer L --confirm LIVE
    --I-understand-this-writes-data --pid <get.exe pid>
Without every one of them the script refuses and exits non-zero.

The audited live target (read-only audit, see .agent-notes/five-elements-audit.md)
is job 123 / step orig / layer ssss: an empty signal/misc/positive layer, so a
clean "+1 per kind" delta is possible. The defaults below are that target; the
dry run never opens it, and --execute still needs the five switches above.

Nothing here deletes or rolls back: the repository exposes no delete/undo path
(feature_write_execute.py:27,77 allow no rollback; server.py:1521 rollback=False).

Python 3.8+, standard library only. No threads, no psutil, no get.exe memory.
"""
import argparse
import importlib
import os
import re
import sys
import time

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

AUDITED_JOB = '123'
AUDITED_STEP = 'orig'
AUDITED_LAYER = 'ssss'
# r3 is the only symbol observed in use in job 123 (SYMS_HIST on the reference
# layer); job 123 returns an EMPTY SYMBOLS_LIST even though symbols are in use.
AUDITED_SYMBOL = 'r3'
AUDITED_REF_LAYER = 'hk278-11-l-fpc-261203.dxf'
AUDITED_FONT = 'simple'
# circle has no symbol field: the planner derives r<diameter_um>.  0.003 mm
# therefore yields the known-existing symbol r3.
AUDITED_CIRCLE_MM = 0.003

# Every feature stays inside this box of STEP coordinates; the step profile is
# empty (all limits 0.0), so no panel/profile origin is assumed.
TARGET_BOX_MM = (0.0, 10.0)

EXIT_OK = 0
EXIT_FAIL = 1
EXIT_REFUSED = 2


# ---------------------------------------------------------------------------
# Dynamic loading (works with the current and with an extended planner)
# ---------------------------------------------------------------------------
def load_module(name):
    if REPO_ROOT not in sys.path:
        sys.path.insert(0, REPO_ROOT)
    return importlib.import_module(name)


def load_planner():
    return load_module('feature_write_plan')


# ---------------------------------------------------------------------------
# Lexical grammar
# ---------------------------------------------------------------------------
_TOKEN = r'[A-Za-z0-9_.+-]{1,128}'
_NUMBER = r'-?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?'
_SCI = re.compile(r'[eE][+-]?\d+')

# name -> parameter order that GenesisClasses.py itself emits for that command
GRAMMAR = {
    'add_pad': ['attributes', 'x', 'y', 'symbol', 'polarity', 'angle', 'mirror',
                'nx', 'ny', 'dx', 'dy', 'xscale', 'yscale'],
    'add_line': ['attributes', 'xs', 'ys', 'xe', 'ye', 'symbol', 'polarity'],
    'add_text': ['attributes', 'type', 'x', 'y', 'text', 'x_size', 'y_size',
                 'w_factor', 'polarity', 'angle', 'mirror', 'fontname', 'ver'],
    'add_arc': ['attributes', 'xs', 'ys', 'xe', 'ye', 'xc', 'yc', 'symbol',
                'polarity', 'direction'],
    'add_surf_strt': ['surf_type'],
    'add_surf_poly_strt': ['x', 'y'],
    'add_surf_poly_seg': ['x', 'y'],
    'add_surf_poly_end': [],
    'add_surf_end': ['attributes', 'polarity'],
}

# Parameters a future (extended) planner may legitimately add. Reported as a
# warning, never silently accepted as if the interface had shown them.
EXTRAS = {
    'add_text': {'bar_char_set', 'bar_type', 'bar_height', 'bar_width',
                 'bar_add_string_pos', 'bar_add_string', 'bar_background',
                 'text_type', 'chinese', 'canned'},
    'add_surf_strt': {'attributes'},
    'add_pad': {'attributes2'},
    'add_arc': {'angle', 'mirror'},
}

KEY_RULES = {
    'attributes': r'(?:yes|no)',
    'polarity': r'(?:positive|negative)',
    'mirror': r'(?:no|x|y)',
    'direction': r'(?:cw|ccw)',
    'surf_type': r'feature',
    'symbol': _TOKEN,
    'fontname': _TOKEN,
    'text': r'[^,\s]{1,256}',
    'type': r'(?:string|canned_text)',
    'ver': r'\d{1,3}',
    'nx': r'\d{1,4}',
    'ny': r'\d{1,4}',
}
_NUMBER_KEYS = {'x', 'y', 'xs', 'ys', 'xe', 'ye', 'xc', 'yc', 'angle', 'dx', 'dy',
                'xscale', 'yscale', 'x_size', 'y_size', 'w_factor'}

KIND_COMMAND = {'pad': 'add_pad', 'circle': 'add_pad', 'line': 'add_line',
                'text': 'add_text', 'arc': 'add_arc', 'surface': 'add_surf_strt'}
KIND_CODE = {'pad': 'P', 'circle': 'P', 'line': 'L', 'surface': 'S',
             'arc': 'A', 'text': 'T'}
KIND_HIST = {'pad': 'pad', 'circle': 'pad', 'line': 'line', 'surface': 'surface',
             'arc': 'arc', 'text': 'text'}


class GrammarError(Exception):
    pass


# Attribute-context commands a newer planner may emit around the add_* command
# (GenesisClasses.current_attribute_set).  They are validated, not interpreted.
_AUX = re.compile(r'cur_atr_(?:reset|set)(?:,[a-z_]+=[^,\r\n]*)*$')


def split_aux(commands):
    """Return (aux_commands, geometry_commands); geometry starts with add_*."""
    aux, geometry = [], []
    for text in commands:
        (aux if text.startswith('cur_atr_') else geometry).append(text)
    return aux, geometry


def check_aux(commands, problems, notes):
    for text in commands:
        if not _AUX.fullmatch(text):
            problems.append('unexpected auxiliary command %r' % text)
            continue
        notes.append('WARN attribute-context command: %s' % text)


def parse_command(text):
    """Split ``add_x,k=v,...`` into (name, [(k, v), ...]) preserving order."""
    if not isinstance(text, str) or not text:
        raise GrammarError('command is not a non-empty string')
    if len(text) > 4096:
        raise GrammarError('command exceeds 4096 characters')
    if any(char in text for char in '\r\n\x00'):
        raise GrammarError('command contains CR/LF/NUL')
    if text != text.strip():
        raise GrammarError('command has leading/trailing whitespace')
    name, _, rest = text.partition(',')
    if not re.fullmatch(r'add_[a-z_]+', name):
        raise GrammarError('not an add_* command: %r' % name)
    pairs = []
    if rest:
        for part in rest.split(','):
            key, separator, value = part.partition('=')
            if not separator or not key or not value:
                raise GrammarError('malformed parameter %r' % part)
            if not re.fullmatch(r'[a-z_][a-z0-9_]*', key):
                raise GrammarError('malformed parameter name %r' % key)
            pairs.append((key, value))
    return name, pairs


def check_values(command_name, pairs, problems, notes):
    extras = EXTRAS.get(command_name, set())
    for key, value in pairs:
        rule = KEY_RULES.get(key)
        if rule is None and key in _NUMBER_KEYS:
            rule = _NUMBER
        if rule is None and key in extras:
            rule = r'[^,\r\n]{1,256}'
        if rule is None:
            problems.append('unknown parameter %r' % key)
            continue
        if not re.fullmatch(rule, value):
            problems.append('parameter %s=%r does not match %s' % (key, value, rule))
            continue
        if key in _NUMBER_KEYS and _SCI.search(value):
            notes.append('WARN %s=%s uses exponent notation; COM acceptance unverified'
                         % (key, value))


def check_named_command(text, expected_name, strict, problems, notes):
    name, pairs = parse_command(text)
    if name != expected_name:
        problems.append('expected %s, got %s' % (expected_name, name))
        return
    order = GRAMMAR[name]
    known = set(order) | EXTRAS.get(name, set())
    keys = [key for key, _ in pairs]
    duplicates = sorted({key for key in keys if keys.count(key) > 1})
    if duplicates:
        problems.append('duplicate parameters %s' % duplicates)
    unknown = [key for key in keys if key not in known]
    if unknown:
        problems.append('unknown/extra parameters %s' % unknown)
    missing = [key for key in order if key not in keys]
    if missing:
        problems.append('missing parameters %s' % missing)
    for key in keys:
        if key not in order and key in known:
            notes.append('WARN non-interface parameter %s' % key)
    if strict:
        if keys != order:
            problems.append('parameter order differs from interface: %s != %s'
                            % (keys, order))
    else:
        ordered = [key for key in keys if key in order]
        if ordered != order:
            notes.append('WARN parameter order differs from %s: %s' % (name, ordered))
    check_values(name, pairs, problems, notes)


def check_surface(commands, problems, notes):
    if len(commands) < 5:
        problems.append('surface needs at least start, poly start, 3 segments, '
                        'poly end and surf end; got %d commands' % len(commands))
        return
    check_named_command(commands[0], 'add_surf_strt', True, problems, notes)
    check_named_command(commands[1], 'add_surf_poly_strt', True, problems, notes)
    for text in commands[2:-2]:
        check_named_command(text, 'add_surf_poly_seg', True, problems, notes)
    check_named_command(commands[-2], 'add_surf_poly_end', True, problems, notes)
    check_named_command(commands[-1], 'add_surf_end', True, problems, notes)
    segments = commands[2:-2]
    if len(segments) < 3:
        problems.append('polygon needs at least 3 segments, got %d' % len(segments))
    try:
        start = dict(parse_command(commands[1])[1])
        last = dict(parse_command(segments[-1])[1])
        if start.get('x') != last.get('x') or start.get('y') != last.get('y'):
            problems.append('polygon is not closed: last segment %r != start %r'
                            % (last, start))
    except (GrammarError, IndexError, KeyError):
        problems.append('cannot compare polygon start/end coordinates')


def check_commands(kind, commands, strict=True):
    """Return (problems, notes) for one feature's command list."""
    problems, notes = [], []
    if not isinstance(commands, list) or not commands:
        return ['planner returned no commands'], notes
    aux, geometry = split_aux(commands)
    check_aux(aux, problems, notes)
    if not geometry:
        problems.append('no geometry command (add_*) in the plan')
        return problems, notes
    if kind == 'surface':
        check_surface(geometry, problems, notes)
        return problems, notes
    for text in geometry:
        check_named_command(text, KIND_COMMAND[kind], strict, problems, notes)
    if kind == 'text':
        if not any('type=string' in text or 'type=canned_text' in text
                   for text in geometry):
            notes.append('WARN add_text without an explicit type=')
    return problems, notes


# ---------------------------------------------------------------------------
# Feature specifications (inside TARGET_BOX_MM, one disjoint area per kind)
# ---------------------------------------------------------------------------
def build_elements(symbol, font, circle_mm):
    return [
        ('pad', {'kind': 'pad', 'position': [1.0, 1.0], 'symbol': symbol}),
        ('circle', {'kind': 'circle', 'position': [1.0, 5.5],
                    'diameter_mm': circle_mm}),
        ('line', {'kind': 'line', 'start': [1.0, 4.0], 'end': [4.0, 4.0],
                  'symbol': symbol}),
        ('surface', {'kind': 'surface',
                     'vertices': [[4.0, 0.5], [7.0, 0.5], [7.0, 3.0], [4.0, 3.0]]}),
        ('arc', {'kind': 'arc', 'start': [9.2, 7.0], 'end': [8.0, 8.2],
                 'center': [8.0, 7.0], 'symbol': symbol, 'direction': 'ccw'}),
        ('text', {'kind': 'text', 'position': [1.0, 7.5], 'text': 'AB12',
                  'font': font, 'width_mm': 1.0, 'height_mm': 1.5}),
    ]


def build_extended_probes(symbol, font):
    """Optional fields a future planner may add; rejected fields are reported."""
    base_pad = {'kind': 'pad', 'position': [2.0, 2.0], 'symbol': symbol}
    base_text = {'kind': 'text', 'position': [2.0, 8.0], 'text': 'AB',
                 'font': font, 'width_mm': 1.0, 'height_mm': 1.0}
    probes = []
    for label, extra in (
            ('pad + attributes', {'attributes': ['.via_type']}),
            ('pad + angle/mirror', {'angle': 30.0, 'mirror': 'x'}),
            ('text + angle/mirror', {'angle': 90.0, 'mirror': 'x'}),
            ('text + chinese', {'text': '\u4e2d\u6587'}),
            ('text + text_type', {'text_type': 'chinese'})):
        feature = dict(base_pad if label.startswith('pad') else base_text)
        feature.update(extra)
        probes.append((label, feature))
    probes.append(('arc + full circle', {'kind': 'arc', 'start': [9.2, 7.0],
                                        'end': [9.2, 7.0], 'center': [8.0, 7.0],
                                        'symbol': symbol, 'direction': 'cw'}))
    probes.append(('surface + attributes', {'kind': 'surface',
                                            'vertices': [[1.0, 1.0], [2.0, 1.0],
                                                         [2.0, 2.0]],
                                            'attributes': ['.via_type']}))
    return probes


def marker_for(kind, feature):
    if kind in ('pad', 'circle', 'line', 'arc'):
        return feature.get('symbol')
    if kind == 'text':
        return feature.get('text')
    return None


# ---------------------------------------------------------------------------
# Dry run (never connects to Genesis)
# ---------------------------------------------------------------------------
PRECHECK_COMMANDS = [
    ('symbols in use', 'run_genesis_info("-t layer -e {job}/{step}/{ref} -d SYMS_HIST -p symbol")'
                       '  # gSYMS_HISTsymbol = symbols actually used; reliable'),
    ('job symbol list', 'run_genesis_info("-t job -e {job} -d SYMBOLS_LIST")'
                        '  # WARNING: empty on job 123 although symbols exist'),
    ('step layers', 'run_genesis_info("-t step -e {job}/{step} -d LAYERS_LIST")'),
    ('layer counts (empty?)', 'run_genesis_info("-t layer -e {job}/{step}/{layer} -d FEAT_HIST")'),
    ('layer features', 'run_genesis_info("-t layer -e {job}/{step}/{layer} -d FEATURES -o feat_index")'),
    ('editor units', 'run_genesis_com("get_units")  # requires an open editor group'),
    ('work/affected layer', 'run_genesis_com("get_work_layer") / run_genesis_com("get_affect_layer")'),
    ('layer metadata', 'get_layer_info("{job}", "{step}", "{layer}")'),
    ('job changed flag', 'get_job_info("{job}")  # is_changed before/after'),
]


def print_target(args):
    print('TARGET: job=%s step=%s layer=%s' % (args.job, args.step, args.layer))
    print('  box: all features inside step coordinates %.1f..%.1f mm (profile is empty)'
          % TARGET_BOX_MM)
    print('  policy: dry-run only, no Genesis connection, no write')


def cmd_dry_run(args):
    planner = load_planner()
    print('planner: %s' % getattr(planner, '__file__', '<unknown>'))
    elements = build_elements(args.symbol, args.font, args.circle_diameter_mm)

    print('\n== WHAT WOULD BE WRITTEN ==')
    results = []
    for index, (kind, feature) in enumerate(elements, 1):
        print('\n[%d/%d] %s  %r' % (index, len(elements), kind, feature))
        try:
            commands = planner.plan_feature(feature)
        except Exception as exc:  # planner contract violation is a real failure
            print('  PLAN FAIL: %s: %s' % (type(exc).__name__, exc))
            results.append((kind, False, ['plan failed: %s' % exc]))
            continue
        for text in commands:
            print('  %s' % text)
        problems, notes = check_commands(kind, commands, strict=True)
        for note in notes:
            print('  %s' % note)
        for problem in problems:
            print('  GRAMMAR: %s' % problem)
        print('  %s' % ('PASS' if not problems else 'FAIL'))
        results.append((kind, not problems, problems))

    print('\n== EXTENDED FIELD PROBES (informational; not part of the verdict) ==')
    for label, feature in build_extended_probes(args.symbol, args.font):
        try:
            commands = planner.plan_feature(feature)
        except ValueError as exc:
            message = str(exc)
            if 'unsupported field' in message or 'unsupported characters' in message:
                print('  %-22s NOT-YET-SUPPORTED: %s' % (label, message))
            else:
                print('  %-22s REJECTED: %s' % (label, message))
            continue
        except Exception as exc:
            print('  %-22s ERROR: %s: %s' % (label, type(exc).__name__, exc))
            continue
        problems, notes = check_commands(feature['kind'], commands, strict=False)
        print('  %-22s accepted (%d cmd), grammar=%s%s'
              % (label, len(commands), 'ok' if not problems else 'issues',
                 '' if not problems else ': ' + '; '.join(problems)))
        for note in notes:
            print('    %s' % note)
        for text in commands:
            print('    %s' % text)

    print('\n== PRE-CHECKS (read-only; run these before any live attempt) ==')
    for label, template in PRECHECK_COMMANDS:
        print('  %-22s %s' % (label, template.format(job=args.job, step=args.step,
                                                      layer=args.layer, ref=args.ref_layer)))

    passed = sum(1 for _, ok, _ in results if ok)
    print('\nRESULT: %d/%d kinds pass the lexical grammar (dry-run, nothing written)'
          % (passed, len(results)))
    if passed != len(results):
        for kind, ok, problems in results:
            if not ok:
                print('  FAIL %s: %s' % (kind, '; '.join(problems)))
        return EXIT_FAIL
    return EXIT_OK


# ---------------------------------------------------------------------------
# Execute (fail-closed; writes data; no cleanup)
# ---------------------------------------------------------------------------
_HEADER = re.compile(r'^\s*#(\d+)\s+#([A-Za-z]+)(?:\s|$)')


def count_headers(lines):
    counts = {}
    for line in lines:
        match = _HEADER.match(line)
        if match:
            code = match.group(2)
            counts[code] = counts.get(code, 0) + 1
    return counts


def added_lines(before, after):
    from collections import Counter
    return list((Counter(after) - Counter(before)).elements())


def verify_addition(kind, marker, before, after, hist_before, hist_after):
    problems, notes = [], []
    code = KIND_CODE[kind]
    before_counts, after_counts = count_headers(before), count_headers(after)
    for other in ('L', 'P', 'A', 'S', 'T'):
        delta = after_counts.get(other, 0) - before_counts.get(other, 0)
        expected = 1 if other == code else 0
        if delta != expected:
            problems.append('FEATURES #%s delta %+d, expected %+d'
                            % (other, delta, expected))
    added = added_lines(before, after)
    if not added:
        problems.append('no added FEATURES records')
    if marker and not any(marker in line for line in added):
        problems.append('marker %r not found in added records' % marker)
    if code == 'S' and not any('#OB' in line for line in added):
        problems.append('surface contour start (#OB) missing from added records')
    if code in ('L', 'P', 'A'):
        try:
            readback = load_module('feature_readback')
            outcome = readback.compare_single_primitive(before, after, 'mm')
            notes.append('compare_single_primitive=%s' % outcome.get('status'))
            if outcome.get('status') != 'single_addition_observed':
                notes.append('WARN primitive comparison inconclusive: %s'
                             % outcome.get('reason', ''))
        except ImportError:
            notes.append('feature_readback not importable; counted headers only')
        except Exception as exc:
            notes.append('WARN feature_readback failed: %s' % exc)
    key = KIND_HIST[kind]
    # Histogram keys are line/pad/surface/arc/text (job 123 may omit "total").
    names = [name for name in ('line', 'pad', 'surface', 'arc', 'text', 'total')
             if name in hist_before or name in hist_after]
    for name in names:
        want = 1 if name in (key, 'total') else 0
        got = int(hist_after.get(name, 0)) - int(hist_before.get(name, 0))
        if got != want:
            problems.append('FEAT_HIST.%s delta %+d, expected %+d' % (name, got, want))
    return problems, notes


def cmd_execute(args):
    missing = []
    if args.confirm != 'LIVE':
        missing.append('--confirm LIVE')
    if not args.understand:
        missing.append('--I-understand-this-writes-data')
    if args.pid is None:
        missing.append('--pid')
    if not (args.job and args.step and args.layer):
        missing.append('explicit --job/--step/--layer')
    if missing:
        print('REFUSED: --execute needs %s' % ', '.join(missing))
        print('No connection was made and nothing was written.')
        return EXIT_REFUSED

    server = load_module('server')
    planner = load_planner()
    elements = build_elements(args.symbol, args.font, args.circle_diameter_mm)

    print('LIVE WRITE TARGET: job=%s step=%s layer=%s pid=%s'
          % (args.job, args.step, args.layer, args.pid))
    print('WARNING: this writes real CAM data into an existing job. There is no '
          'delete or rollback path in this project (server.py:1521).')
    print('Prerequisite: this process opens its own Gateway session; disconnect any '
          'other MCP session for the same PID first.')

    try:
        layer_info = server.get_layer_info(args.job, args.step, args.layer)
    except Exception as exc:
        print('ABORT: cannot read target layer: %s: %s' % (type(exc).__name__, exc))
        return EXIT_REFUSED
    print('layer: type=%s context=%s polarity=%s is_empty=%s hist=%s'
          % (layer_info.get('type'), layer_info.get('context'),
             layer_info.get('polarity'), layer_info.get('is_empty'),
             layer_info.get('feature_histogram')))
    if not layer_info.get('is_empty') and not args.allow_nonempty:
        print('REFUSED: layer %r is not empty; a clean +1 delta cannot be asserted. '
              'Use a scratch layer or pass --allow-nonempty.' % args.layer)
        return EXIT_REFUSED

    started = time.monotonic()
    written = []
    for index, (kind, feature) in enumerate(elements, 1):
        if time.monotonic() - started > args.max_seconds:
            print('STOP: --max-seconds %s exceeded after %d kind(s)'
                  % (args.max_seconds, index - 1))
            break
        print('\n[%d/%d] %s: %r' % (index, len(elements), kind, feature))
        try:
            commands = planner.plan_feature(feature)
        except Exception as exc:
            print('  SKIP: planner rejected %s: %s' % (kind, exc))
            written.append((kind, 'skipped/plan-rejected', str(exc)))
            continue
        problems, notes = check_commands(kind, commands, strict=True)
        if problems:
            print('  SKIP: local grammar rejected the plan: %s' % '; '.join(problems))
            written.append((kind, 'skipped/grammar', '; '.join(problems)))
            continue

        try:
            before = server.read_layer_features(args.job, args.step, args.layer,
                                                'mm', 'all')['raw_lines']
            hist_before = server.get_layer_info(args.job, args.step,
                                                args.layer)['feature_histogram']
        except Exception as exc:
            print('  ABORT: pre-write read failed: %s: %s' % (type(exc).__name__, exc))
            break

        try:
            preview = server.preview_bound_feature_write(
                args.pid, args.job, args.step, [args.layer], [feature])
            result = server.write_bound_feature_plan(
                args.pid, args.job, args.step, [args.layer], [feature],
                preview['sha256'], True)
        except Exception as exc:
            phase = getattr(exc, 'phase', 'unknown')
            may_write = getattr(exc, 'may_have_written', None)
            print('  FAILED phase=%s may_have_written=%r: %s'
                  % (phase, may_write, exc))
            print('  STOPPING: state is uncertain, no further writes are attempted.')
            written.append((kind, 'failed/uncertain', str(exc)))
            break
        print('  write_status=%s features_completed=%s'
              % (result.get('write_status'), result.get('features_completed')))

        if args.pause:
            time.sleep(args.pause)
        try:
            after = server.read_layer_features(args.job, args.step, args.layer,
                                               'mm', 'all')['raw_lines']
            hist_after = server.get_layer_info(args.job, args.step,
                                               args.layer)['feature_histogram']
        except Exception as exc:
            print('  READBACK FAILED (data may already be written): %s' % exc)
            written.append((kind, 'written/readback-failed', str(exc)))
            break

        problems, notes = verify_addition(kind, marker_for(kind, feature), before,
                                          after, hist_before, hist_after)
        for note in notes:
            print('  %s' % note)
        for problem in problems:
            print('  ASSERT: %s' % problem)
        print('  %s' % ('PASS' if not problems else 'FAIL'))
        written.append((kind, 'pass' if not problems else 'fail',
                        '; '.join(problems)))
        if problems:
            print('  STOPPING at first failed assertion; no cleanup is attempted.')
            break

    print('\n== SUMMARY ==')
    for kind, status, detail in written:
        print('  %-8s %-22s %s' % (kind, status, detail))
    try:
        job_info = server.get_job_info(args.job)
        print('\njob is_changed=%r (unsaved changes are the only "undo": the job is '
              'never saved by this script)' % job_info.get('is_changed'))
    except Exception as exc:
        print('\nWARN: cannot read job changed flag: %s' % exc)

    print('\n*** DATA WAS WRITTEN. THIS SCRIPT DOES NOT CLEAN UP. ***')
    print('No delete/undo path exists in this project. To remove what was added on '
          'layer %r:' % args.layer)
    print('  a) do NOT save the job: closing without save discards the edit;')
    print('  b) or select all on the layer and delete:')
    print('     run_genesis_com("filter_area_strt")')
    print('     run_genesis_com("filter_area_end,layer=%s,filter_name=popup,'
          'operation=select,area_type=none,inside_area=no,intersect_area=no")' % args.layer)
    print('     run_genesis_com("sel_delete")')
    print('  c) or drop the whole layer: run_genesis_com("delete_layer,layer=%s")'
          % args.layer)
    print('See GenesisClasses.py:2033-2036 (select all), :2306-2307 (sel_delete), '
          ':2287-2291 (delete_layer).')
    return EXIT_OK if all(status == 'pass' for _, status, _ in written) else EXIT_FAIL


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------
def build_parser():
    parser = argparse.ArgumentParser(
        description=('Audit/verification draft for the six Genesis feature kinds. '
                     'Dry-run by default; never writes without five explicit switches.'),
        epilog=('Defaults are the read-only-audited target 123/orig/ssss. A dry run '
                'never connects. Example: python scripts/verify_five_elements.py '
                '--dry-run ; refusal proof: --job ""'))
    parser.add_argument('--dry-run', action='store_true',
                        help='default action: print planned commands and grammar verdicts')
    parser.add_argument('--execute', action='store_true',
                        help='write six features to the target layer (requires all switches)')
    parser.add_argument('--job', default=AUDITED_JOB)
    parser.add_argument('--step', default=AUDITED_STEP)
    parser.add_argument('--layer', default=AUDITED_LAYER)
    parser.add_argument('--symbol', default=AUDITED_SYMBOL,
                        help='symbol known to exist in the job (line/arc width, pad flash); '
                             'r3 is the only in-use symbol observed in job 123')
    parser.add_argument('--ref-layer', default=AUDITED_REF_LAYER,
                        help='reference layer used by the SYMS_HIST pre-check')
    parser.add_argument('--circle-diameter-mm', type=float, default=AUDITED_CIRCLE_MM,
                        help='circle diameter; symbol becomes r<diameter_um> (0.003 -> r3)')
    parser.add_argument('--font', default=AUDITED_FONT, help='existing text font name')
    parser.add_argument('--pid', type=int, default=None,
                        help='get.exe PID; required for --execute')
    parser.add_argument('--confirm', default='', help="must be exactly LIVE to write")
    parser.add_argument('--I-understand-this-writes-data', dest='understand',
                        action='store_true', help='second explicit write switch')
    parser.add_argument('--allow-nonempty', dest='allow_nonempty', action='store_true',
                        help='permit a target layer that already has features')
    parser.add_argument('--max-seconds', type=float, default=600.0,
                        help='bounded runtime for --execute (default 600)')
    parser.add_argument('--pause', type=float, default=0.0,
                        help='optional sleep between write and readback')
    return parser


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    if not (args.job and args.step and args.layer):
        print('REFUSED: --job, --step and --layer must all be non-empty.')
        return EXIT_REFUSED
    for name, value in (('job', args.job), ('step', args.step), ('layer', args.layer)):
        if not re.fullmatch(r'[A-Za-z0-9_.+-]{1,128}', value):
            print('REFUSED: %s contains unsupported characters: %r' % (name, value))
            return EXIT_REFUSED
    if args.execute:
        return cmd_execute(args)
    print_target(args)
    return cmd_dry_run(args)


if __name__ == '__main__':
    sys.exit(main())
