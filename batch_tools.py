"""Generation and parsing helpers for the batch (bulk-write / feature-dump) tools.

This module is deliberately offline and inert: it imports only the standard
library at module level, opens no Genesis session, sends no COM/AUX command,
starts no thread and writes no file at import time.  It builds the exact text of
a script that ``server.py`` may later hand to Genesis ``script_run`` and it
parses the JSON report that the script writes.

Live Genesis 10.05 facts encoded here (verified in the field):

- ``script_run`` runs a **program**: ``name=<python executable>`` is the
  interpreter and ``params=<absolute script path>`` is the script.  Sending
  ``name=<script>`` does not execute the script at all.
- The script runs inside get.exe, where COM coordinates are **millimetres**
  (unlike the Gateway channel, which reads its COM arguments as inches).
- An invalid COM raises inside the script and can turn the whole ``script_run``
  into 8007 ``Field does not exist``, so every command is recorded individually
  and an exception is caught per command.
- ``work_layer`` fails 131004 ``The layer is not displayed`` unless
  ``display_layer`` ran first, so the generated setup is always
  display -> work -> affected.
- A script that runs longer than ~10 s outlives the Gateway reply.  Therefore
  each generated script writes an atomic JSON report and the caller polls it;
  a Gateway timeout is not by itself evidence that the script failed.

The generated scripts are ASCII-only (JSON literals use ``ensure_ascii=True``),
UTF-8 without BOM, Python 3.8 syntax, and never send ``save_job``,
``close_job`` or rollback.
"""
from __future__ import annotations

import inspect
import json
import math
import os
import re
import string
import textwrap
import time
from datetime import datetime, timezone
from pathlib import Path

#: Interpreter Genesis runs the generated script with.  get.exe is a Python
#: 3.8 host, and this is the interpreter the live trigger was verified with.
DEFAULT_PYTHON = 'C:/Python/Python38/python.exe'

#: Poll cadence for the JSON report (the live facts specify 250 ms).
POLL_INTERVAL_S = 0.25

MAX_FEATURES = 100
MAX_COMMANDS = 10000
MAX_TIMEOUT_S = 600
MAX_REPORT_BYTES = 64 * 1024 * 1024
MAX_OUTPUT_PATH = 1024

#: Same shape the planner, executor and the other write tools accept.
NAME_RE = re.compile(r'[A-Za-z0-9_.+-]{1,128}')

#: A generated script must never persist or discard Genesis state.
FORBIDDEN_VERBS = ('save_job', 'close_job', 'rollback')

#: Order used by summaries and by the per-kind histogram.
KIND_ORDER = ('line', 'arc', 'pad', 'surface', 'text')


# ---------------------------------------------------------------------------
# Validation shared by the tools
# ---------------------------------------------------------------------------
def utc_stamp(moment=None):
    """Return a filesystem-safe UTC stamp such as ``20261205T110019123456Z``."""
    moment = moment or datetime.now(timezone.utc)
    return moment.strftime('%Y%m%dT%H%M%S%fZ')


def validate_name(value, label):
    """Return a Genesis job/step/layer name or raise ``ValueError``.

    Path separators are rejected explicitly (a layer name is a name, never a
    path) and the same ``[A-Za-z0-9_.+-]`` shape as the other write tools is
    enforced afterwards.
    """
    if not isinstance(value, str) or not value:
        raise ValueError('%s must be a non-empty string' % label)
    if any(char in value for char in ('/', '\\', '\x00', '\r', '\n')):
        raise ValueError('%s must not contain a path separator, NUL or newline' % label)
    if not NAME_RE.fullmatch(value):
        raise ValueError('%s contains unsupported characters (allowed: A-Z a-z 0-9 _ . + -)'
                         % label)
    return value


def validate_target(job_name, step_name, layer_name):
    """Validate the job/step/layer triple; returns the three values."""
    return (validate_name(job_name, 'job_name'),
            validate_name(step_name, 'step_name'),
            validate_name(layer_name, 'layer_name'))


def validate_timeout(value, label='timeout_s', maximum=MAX_TIMEOUT_S):
    """Return an integer timeout in seconds or raise ``ValueError``."""
    if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= maximum:
        raise ValueError('%s must be an integer between 1 and %d seconds' % (label, maximum))
    return value


def validate_unit(unit):
    """Normalise ``mm``/``inch`` through the existing planner contract."""
    from feature_write_plan import normalize_unit

    return normalize_unit(unit)


def validate_python_executable(value):
    """Return the interpreter path in the ``script_run`` form (forward slashes)."""
    if not isinstance(value, str) or not value.strip():
        raise ValueError('python_executable must be a non-empty executable path')
    value = value.strip()
    if len(value) > 260:
        raise ValueError('python_executable is longer than 260 characters')
    if any(char in value for char in (',', '\x00', '\r', '\n')):
        raise ValueError('python_executable must be one path without a comma, NUL or newline')
    return value.replace('\\', '/')


# ---------------------------------------------------------------------------
# Plan (plan_feature + executor allowlist)
# ---------------------------------------------------------------------------
def _check_forbidden(command):
    """Reject a generated command whose verb would persist or discard state."""
    head = command.partition(',')[0].strip().lower()
    if head in FORBIDDEN_VERBS:
        raise ValueError('generated scripts must never send %s' % head)


def plan_bulk(features, unit='mm'):
    """Validate every feature and return the exact command plan for one batch.

    Every feature goes through ``feature_write_plan.plan_feature(feature,
    unit=unit)`` and then through the executor's frozen-command allowlist, so a
    command the executor would refuse can never reach a generated script.  The
    first invalid feature rejects the whole batch; nothing is planned partially
    and no file is written by this function.
    """
    from feature_write_execute import _validate_feature_commands
    from feature_write_plan import plan_feature

    unit = validate_unit(unit)
    if not isinstance(features, list) or not features:
        raise ValueError('features must be a non-empty list of feature objects')
    if len(features) > MAX_FEATURES:
        raise ValueError('features must contain at most %d items' % MAX_FEATURES)
    plans = []
    commands_all = []
    for index, feature in enumerate(features):
        try:
            commands = plan_feature(feature, unit=unit)
        except (TypeError, ValueError) as exc:
            raise ValueError('features[%d] is invalid: %s' % (index, exc)) from exc
        kind = feature['kind']
        try:
            _validate_feature_commands(kind, commands)
        except (TypeError, ValueError) as exc:
            raise ValueError('features[%d] is rejected by the executor allowlist: %s'
                             % (index, exc)) from exc
        for command in commands:
            _check_forbidden(command)
        if len(commands_all) + len(commands) > MAX_COMMANDS:
            raise ValueError('the batch exceeds %d commands; split it into separately '
                             'confirmed operations' % MAX_COMMANDS)
        commands_all.extend(commands)
        plans.append({'kind': kind, 'commands': list(commands)})
    return {'unit': unit, 'features': plans, 'commands': commands_all,
            'commands_total': len(commands_all)}


def setup_commands(layer_name):
    """Return the exact display -> work -> affected setup for one layer.

    ``work_layer`` fails with 131004 unless the layer is displayed first, and
    the affected-layer set must be reset before it is pinned to just this
    layer; both were verified live.
    """
    layer_name = validate_name(layer_name, 'layer_name')
    return [
        'display_layer,name=%s,display=yes,number=1' % layer_name,
        'work_layer,name=%s' % layer_name,
        'affected_layer,mode=all,affected=no',
        'affected_layer,name=%s,mode=single,affected=yes' % layer_name,
    ]


# ---------------------------------------------------------------------------
# Trigger string and paths
# ---------------------------------------------------------------------------
def _command_path(path):
    """Render a filesystem path for a single-line ``script_run`` parameter."""
    text = str(path)
    if any(char in text for char in (',', '\x00', '\r', '\n')):
        raise ValueError('script path must not contain a comma, NUL or newline: %s' % text)
    return text.replace('\\', '/')


def script_run_command(python_executable, script_path):
    """Return the verified ``script_run`` trigger line.

    ``name=`` is the interpreter and ``params=`` is the script; the reverse
    order silently does nothing on Genesis 10.05.
    """
    python_executable = validate_python_executable(python_executable)
    command = 'script_run,name=%s,params=%s,dirmode=global' % (
        python_executable, _command_path(script_path))
    if len(command) > 16384:
        raise ValueError('script_run command exceeds 16384 characters')
    return command


def bulk_paths(workspace_root, stamp):
    """Return ``(script_path, report_path)`` for one bulk-write invocation."""
    root = Path(workspace_root)
    return (root / 'scripts' / 'draft' / ('_bulk_write_%s.py' % stamp),
            root / 'reports' / ('bulk_write_%s.json' % stamp))


def dump_paths(workspace_root, stamp):
    """Return ``(script_path, info_tmp_path)`` for one feature-dump invocation."""
    root = Path(workspace_root)
    return (root / 'scripts' / 'draft' / ('_dump_features_%s.py' % stamp),
            root / 'reports' / ('_dump_features_%s.info' % stamp))


def default_dump_output(workspace_root, job_name, step_name, layer_name):
    """Default JSON destination for ``dump_layer_features``."""
    return (Path(workspace_root) / 'reports'
            / ('features_%s_%s_%s.json' % (job_name, step_name, layer_name)))


def allowed_output_roots(workspace_root=None):
    """Roots a generated dump may write to: the repo workspace and ``%TEMP%``.

    This mirrors the console ``log_path`` allowlist policy (resolved real paths,
    ``..``/symlink escapes rejected) but for JSON output instead of log input.
    ``tempfile.gettempdir()`` is deliberately *not* appended: it falls back to
    the process working directory when ``%TEMP%`` is not writable, which here
    would be the repository root and would allow overwriting repository
    ``.json`` files.  Only the explicit ``TEMP``/``TMP`` variables count.
    """
    candidates = []
    if workspace_root is not None:
        candidates.append(workspace_root)
    for name in ('TEMP', 'TMP'):
        value = os.environ.get(name)
        if value:
            candidates.append(value)
    roots = []
    for candidate in candidates:
        resolved = _resolved(candidate)
        if resolved is not None and resolved not in roots:
            roots.append(resolved)
    return roots


def _resolved(path):
    """Return a normalised real path for containment tests, or ``None``."""
    try:
        return os.path.normcase(os.path.realpath(os.path.abspath(str(path))))
    except (OSError, TypeError, ValueError):
        return None


def _is_within(path, root):
    path = _resolved(path)
    root = _resolved(root)
    if path is None or root is None:
        return False
    prefix = root if root.endswith(os.sep) else root + os.sep
    return path == root or path.startswith(prefix)


def _resolve_json_path(path, workspace_root):
    """Shared allowlist: resolve one explicit ``.json`` path inside the roots."""
    if not isinstance(path, str):
        raise ValueError('path must be a string')
    workspace_root = Path(workspace_root).resolve()
    if len(path) > MAX_OUTPUT_PATH:
        raise ValueError('path is longer than %d characters' % MAX_OUTPUT_PATH)
    if any(ord(char) < 32 or ord(char) == 127 for char in path):
        raise ValueError('path must not contain control characters or NUL')
    candidate = Path(path)
    if not candidate.is_absolute():
        candidate = workspace_root / candidate
    candidate = Path(os.path.abspath(str(candidate)))
    if candidate.suffix.lower() != '.json':
        raise ValueError('path must end with .json: %s' % candidate)
    if candidate.is_dir():
        raise ValueError('path is a directory, not a JSON file: %s' % candidate)
    resolved = Path(os.path.realpath(str(candidate)))
    roots = allowed_output_roots(workspace_root)
    if not any(_is_within(resolved, root) for root in roots):
        raise ValueError('path %s is outside the allowed roots (%s); use a JSON file '
                         'inside the Genesis project workspace or %%TEMP%%'
                         % (resolved, ', '.join(str(root) for root in roots) or 'none'))
    return resolved


def resolve_output_path(path, workspace_root, default_name):
    """Validate ``path`` and return the absolute JSON destination.

    An empty ``path`` becomes ``<workspace>/reports/<default_name>``.  Relative
    paths are resolved against the workspace root.  The resolved real path must
    end in ``.json``, must not be a directory, and must stay inside
    :func:`allowed_output_roots`; ``..`` and symlink escapes are therefore
    refused.  NUL and control characters are refused as well.
    """
    if not isinstance(path, str):
        raise ValueError('path must be a string')
    if path == '':
        workspace_root = Path(workspace_root).resolve()
        return _resolve_json_path(str(workspace_root / 'reports' / default_name),
                                  workspace_root)
    return _resolve_json_path(path, workspace_root)


def resolve_report_path(path, workspace_root):
    """Validate an existing-report path for :func:`summarize_report_file`."""
    if not isinstance(path, str) or not path.strip():
        raise ValueError('report_path must be a non-empty path to a generated JSON report')
    return _resolve_json_path(path.strip(), workspace_root)


# ---------------------------------------------------------------------------
# Generated-script building blocks
# ---------------------------------------------------------------------------
def _ascii(text):
    """Return ``text`` unchanged when it is ASCII, else raise ``ValueError``."""
    if not isinstance(text, str):
        raise ValueError('generated script text must be a string')
    try:
        text.encode('ascii')
    except UnicodeEncodeError as exc:
        raise ValueError('generated scripts must be ASCII-only; %s is not' % exc) from exc
    return text


def _literal(value):
    """Encode one value as an ASCII JSON literal for a generated script."""
    return json.dumps(value, ensure_ascii=True, allow_nan=False, sort_keys=False)


def _embedded_source(function):
    """Return the source of a helper for embedding into a generated script.

    The same function object is used by the offline tests, so the parser and
    the script can never drift apart.  Running from a source checkout is
    required; if the source is unavailable the caller gets an actionable
    ``ValueError`` instead of a silently broken script.
    """
    try:
        source = inspect.getsource(function)
    except (OSError, TypeError) as exc:
        raise ValueError('cannot embed generated-script helper %s from source: %s; '
                         'run the MCP server from the source checkout'
                         % (function.__name__, exc)) from exc
    source = textwrap.dedent(source).strip() + '\n'
    compile(source, '<embedded %s>' % function.__name__, 'exec')
    return source


def write_json_report(path, payload):
    """Write UTF-8 JSON atomically so a polling reader never sees half a file.

    Embedded into every generated script (and used by the offline tests).  No
    BOM is written; the temporary file prevents a partial report from being
    mistaken for a completed batch.
    """
    directory = os.path.dirname(str(path))
    if directory and not os.path.isdir(directory):
        os.makedirs(directory, exist_ok=True)
    temporary = str(path) + '.tmp'
    with open(temporary, 'w', encoding='utf-8', newline='\n') as handle:
        json.dump(payload, handle, ensure_ascii=True, indent=2, sort_keys=True)
        handle.write('\n')
    last_error = None
    for _attempt in range(20):
        try:
            os.replace(temporary, str(path))
            return str(path)
        except OSError as exc:  # a reader may briefly hold the old file open
            last_error = exc
            time.sleep(0.05)
    raise OSError('cannot replace %s: %s' % (path, last_error))


def write_script(path, text):
    """Write one generated script as UTF-8 without BOM and with ``\\n`` newlines."""
    path = Path(path)
    _ascii(text)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(str(path), 'w', encoding='utf-8', newline='\n') as handle:
        handle.write(text)
    return path


_BULK_TEMPLATE = '''#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Generated by the Genesis CAM MCP bulk_write_features tool.

Run by Genesis script_run inside the get.exe process (Genesis Python 3.8).
Coordinates sent from this script are MILLIMETRES.  The script only adds
features: it never sends save_job, close_job or rollback.  Every command's
status and answer are recorded, and the JSON report is written atomically so
the MCP caller can poll it after a Gateway reply timeout.
"""
import json
import math
import os
import re
import sys
import time
import traceback

JOB = $job
STEP = $step
LAYER = $layer
UNIT = $unit
REPORT_PATH = $report
SETUP = $setup
COMMANDS = $commands
GENERATED_AT = $generated
PYTHON_EXECUTABLE = $python

$writer_source

def call(g, command):
    """Run one COM command and return {'command','status','answer'} (+ 'error')."""
    record = {'command': command, 'status': None, 'answer': ''}
    try:
        result = g.COM(command)
    except Exception as exc:
        record['error'] = str(exc)
        status = getattr(g, 'STATUS', None)
        answer = getattr(g, 'COMANS', '')
    else:
        status = getattr(g, 'STATUS', None)
        answer = result
        if isinstance(result, int) and not isinstance(result, bool):
            # The bundled MCP wrapper returns the status; the in-process
            # Genesis module returns COMANS.  Accept both without guessing.
            status = result
            answer = getattr(g, 'COMANS', '')
    if isinstance(status, bool) or not isinstance(status, int):
        status = None
    record['status'] = status
    if not isinstance(answer, str):
        answer = '' if answer is None else str(answer)
    record['answer'] = answer
    return record


def run(g, report):
    for index, command in enumerate(SETUP, 1):
        record = call(g, command)
        record['index'] = index
        report['setup'].append(record)
        if record['status'] != 0:
            report['setup_failed'] = True
            report['first_failure'] = {'phase': 'setup', 'index': index,
                                       'command': command, 'status': record['status'],
                                       'answer': record['answer']}
            return
    for index, command in enumerate(COMMANDS, 1):
        record = call(g, command)
        record['index'] = index
        report['commands'].append(record)
        if record['status'] == 0:
            report['commands_ok'] += 1
            continue
        report['commands_failed'] += 1
        report['first_failure'] = {'phase': 'write', 'index': index,
                                   'command': command, 'status': record['status'],
                                   'answer': record['answer']}
        return


def main():
    report = {
        'schema': 'genesis-bulk-write-report-v1',
        'job': JOB,
        'step': STEP,
        'layer': LAYER,
        'unit': UNIT,
        'python_executable': PYTHON_EXECUTABLE,
        'generated_at': GENERATED_AT,
        'commands_total': len(COMMANDS),
        'commands_ok': 0,
        'commands_failed': 0,
        'commands_not_run': len(COMMANDS),
        'setup_failed': False,
        'first_failure': None,
        'setup': [],
        'commands': [],
        'error': None,
    }
    try:
        import Genesis
        g = Genesis.Genesis()
    except Exception:
        report['error'] = 'cannot create the in-process Genesis object: ' + traceback.format_exc()
    else:
        try:
            run(g, report)
        except Exception:
            report['error'] = traceback.format_exc()
    report['commands_not_run'] = len(COMMANDS) - len(report['commands'])
    report['finished_at'] = time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())
    report['ok'] = (report['error'] is None and not report['setup_failed']
                    and report['commands_failed'] == 0
                    and report['commands_not_run'] == 0)
    write_json_report(REPORT_PATH, report)
    return 0 if report['ok'] else 1


if __name__ == '__main__':
    sys.exit(main())
'''


_DUMP_TEMPLATE = '''#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Generated by the Genesis CAM MCP dump_layer_features tool.

Run by Genesis script_run inside the get.exe process (Genesis Python 3.8).
The script asks INFO for one layer's indexed FEATURES in MILLIMETRES, writes
the full records to the JSON output path, and removes its temporary INFO file.
It sends one read-only INFO command: no CAM data is modified, and save_job,
close_job and rollback are never sent.
"""
import json
import math
import os
import re
import sys
import time
import traceback

JOB = $job
STEP = $step
LAYER = $layer
INFO_COMMAND = $info_command
INFO_FILE = $info_file
OUTPUT_PATH = $output
GENERATED_AT = $generated

$writer_source

$parser_source

$payload_source

def main():
    report = build_dump_payload(JOB, STEP, LAYER, [], info_command=INFO_COMMAND,
                                generated_at=GENERATED_AT)
    try:
        import Genesis
        g = Genesis.Genesis()
        answer = g.COM(INFO_COMMAND)
        status = getattr(g, 'STATUS', None)
        if isinstance(answer, int) and not isinstance(answer, bool):
            status = answer
        if not os.path.isfile(INFO_FILE):
            raise RuntimeError('Genesis INFO did not create its output file: ' + INFO_FILE)
        with open(INFO_FILE, 'r', encoding='utf-8', errors='replace') as handle:
            lines = handle.read().splitlines()
        report = build_dump_payload(JOB, STEP, LAYER, lines, info_command=INFO_COMMAND,
                                    info_status=status if isinstance(status, int) else None,
                                    generated_at=GENERATED_AT)
    except Exception:
        report['error'] = traceback.format_exc()
        report['ok'] = False
    finally:
        try:
            if os.path.isfile(INFO_FILE):
                os.remove(INFO_FILE)
        except OSError:
            pass
    report['finished_at'] = time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())
    write_json_report(OUTPUT_PATH, report)
    return 0 if report.get('ok') is True else 1


if __name__ == '__main__':
    sys.exit(main())
'''


def build_bulk_script(job_name, step_name, layer_name, unit, commands,
                      report_path, generated_at=None, python_executable=DEFAULT_PYTHON):
    """Return the full source of one bulk-write script.

    The embedded ``COMMANDS`` literal is exactly the flattened
    ``plan_feature`` output; ``SETUP`` is display -> work -> affected.  All
    values are JSON-encoded with ``ensure_ascii=True``, so the script is ASCII,
    JSON-safe and free of a BOM.
    """
    validate_target(job_name, step_name, layer_name)
    unit = validate_unit(unit)
    if not isinstance(commands, list) or not commands:
        raise ValueError('commands must be a non-empty list of command strings')
    if len(commands) > MAX_COMMANDS:
        raise ValueError('commands must contain at most %d strings' % MAX_COMMANDS)
    for command in commands:
        if not isinstance(command, str) or not command:
            raise ValueError('every command must be a non-empty string')
        _check_forbidden(command)
    generated_at = generated_at or datetime.now(timezone.utc).isoformat()
    template = string.Template(_BULK_TEMPLATE)
    text = template.substitute(
        job=_literal(job_name),
        step=_literal(step_name),
        layer=_literal(layer_name),
        unit=_literal(unit),
        report=_literal(_command_path(report_path)),
        setup=_literal(setup_commands(layer_name)),
        commands=_literal(list(commands)),
        generated=_literal(generated_at),
        python=_literal(validate_python_executable(python_executable)),
        writer_source=_embedded_source(write_json_report),
    )
    return _ascii(text)


def build_dump_script(job_name, step_name, layer_name, info_file, output_path,
                      generated_at=None):
    """Return the full source of one feature-dump script.

    The embedded INFO command is exactly
    ``info,out_file=<tmp>,units=mm,args=-t layer -e <job>/<step>/<layer> -d FEATURES -o feat_index``
    and the parser/writer helpers are embedded from this module, so the offline
    tests exercise the same code the script runs.
    """
    validate_target(job_name, step_name, layer_name)
    info_args = '-t layer -e %s/%s/%s -d FEATURES -o feat_index' % (
        job_name, step_name, layer_name)
    info_command = 'info,out_file=%s,units=mm,args=%s' % (
        _command_path(info_file), info_args)
    generated_at = generated_at or datetime.now(timezone.utc).isoformat()
    template = string.Template(_DUMP_TEMPLATE)
    text = template.substitute(
        job=_literal(job_name),
        step=_literal(step_name),
        layer=_literal(layer_name),
        info_command=_literal(info_command),
        info_file=_literal(_command_path(info_file)),
        output=_literal(_command_path(output_path)),
        generated=_literal(generated_at),
        writer_source=_embedded_source(write_json_report),
        parser_source=_embedded_source(parse_features_text),
        payload_source=_embedded_source(build_dump_payload),
    )
    return _ascii(text)


# ---------------------------------------------------------------------------
# FEATURES parsing (also embedded verbatim into the dump script)
# ---------------------------------------------------------------------------
def parse_features_text(lines):
    """Parse indexed INFO FEATURES text into records, kind counts and a bbox.

    Coordinates are used as given: the dump script asks INFO for ``units=mm``
    and the in-process channel is already millimetres.  Recognized records are
    L (line), A (arc), P (pad), T (text) and S (surface, whose following
    ``#OB``/``#OS`` contour records contribute vertices).  Arc centers are kept
    as a third vertex but are excluded from the bounding box.  Unknown records
    are counted and retained in ``warnings`` rather than guessed.
    """
    records = []
    warnings = []
    # Local copies keep this function self-contained when its source is
    # embedded into a generated script that has no batch_tools module.
    kinds = {'line': 0, 'arc': 0, 'pad': 0, 'surface': 0, 'text': 0}
    feature_kinds = {'L': 'line', 'A': 'arc', 'P': 'pad', 'S': 'surface', 'T': 'text'}
    unknown = 0
    bounds = [None, None, None, None]

    def extend(x, y):
        if not math.isfinite(x) or not math.isfinite(y):
            return
        if bounds[0] is None or x < bounds[0]:
            bounds[0] = x
        if bounds[1] is None or y < bounds[1]:
            bounds[1] = y
        if bounds[2] is None or x > bounds[2]:
            bounds[2] = x
        if bounds[3] is None or y > bounds[3]:
            bounds[3] = y

    current_surface = None
    for number, raw in enumerate(lines, 1):
        if not isinstance(raw, str):
            warnings.append('line %d: non-text input ignored' % number)
            continue
        stripped = raw.strip()
        if not stripped or stripped.startswith('###'):
            continue
        header = re.match(r'^#(\d+)\s+#([A-Za-z]+)(?:\s+(.*))?$', stripped)
        if header:
            index = int(header.group(1))
            code = header.group(2).upper()
            payload = header.group(3) or ''
            kind = feature_kinds.get(code)
            record = {'index': index, 'code': code, 'kind': kind or 'unknown',
                      'raw': stripped, 'vertices': []}
            records.append(record)
            if kind is None:
                unknown += 1
                current_surface = None
                warnings.append('line %d: unsupported feature code #%s' % (number, code))
                continue
            kinds[kind] += 1
            if kind == 'surface':
                current_surface = record
                continue
            current_surface = None
            fields = payload.split()
            try:
                if kind == 'line':
                    record['vertices'] = [[float(fields[0]), float(fields[1])],
                                          [float(fields[2]), float(fields[3])]]
                elif kind == 'arc':
                    record['vertices'] = [[float(fields[0]), float(fields[1])],
                                          [float(fields[2]), float(fields[3])],
                                          [float(fields[4]), float(fields[5])]]
                else:
                    record['vertices'] = [[float(fields[0]), float(fields[1])]]
            except (IndexError, ValueError):
                record['parse_error'] = 'cannot parse coordinates: ' + payload[:256]
                warnings.append('line %d: cannot parse %s coordinates' % (number, kind))
            points = record['vertices'][:2] if kind == 'arc' else record['vertices']
            for point in points:
                extend(point[0], point[1])
            continue
        contour = re.match(r'^#\s*#(OB|OS|OC|OE|SE)\b(?:\s+(.*))?$', stripped)
        if contour:
            code = contour.group(1)
            payload = (contour.group(2) or '').strip()
            if current_surface is None:
                unknown += 1
                warnings.append('line %d: contour #%s outside a surface' % (number, code))
                continue
            current_surface.setdefault('contours', []).append(stripped)
            if code == 'SE':
                current_surface = None
                continue
            if code in ('OB', 'OS'):
                fields = payload.split()
                try:
                    point = [float(fields[0]), float(fields[1])]
                except (IndexError, ValueError):
                    current_surface.setdefault('parse_errors', []).append(stripped)
                    warnings.append('line %d: cannot parse contour coordinates' % number)
                    continue
                current_surface['vertices'].append(point)
                extend(point[0], point[1])
            elif code == 'OC':
                warnings.append('line %d: contour arc #OC fields are undocumented; '
                                'raw kept, no vertex interpreted' % number)
            continue
        unknown += 1
        warnings.append('line %d: unrecognized record retained in raw text' % number)

    if unknown:
        warnings.append('%d unrecognized record(s) were counted but not interpreted' % unknown)
    bbox = None
    if bounds[0] is not None:
        bbox = {'xmin': bounds[0], 'ymin': bounds[1],
                'xmax': bounds[2], 'ymax': bounds[3]}
    return {'records': records,
            'record_count': len(records),
            'feature_count': sum(kinds.values()),
            'kinds': kinds,
            'bbox': bbox,
            'unknown_records': unknown,
            'warnings': warnings[:200],
            'warning_count': len(warnings)}


def build_dump_payload(job_name, step_name, layer_name, lines, info_command=None,
                       info_status=None, generated_at=None, error=None):
    """Build the JSON payload the dump script writes (and the tests inspect).

    The payload carries the full records; the MCP tool returns only its
    summary, so raw FEATURES never travel back through the tool interface.
    """
    parsed = parse_features_text(lines)
    payload = {
        'schema': 'genesis-feature-dump-v1',
        'job': job_name,
        'step': step_name,
        'layer': layer_name,
        'unit': 'mm',
        'info_command': info_command,
        'info_status': info_status,
        'generated_at': generated_at,
        'finished_at': None,
        'record_count': parsed['record_count'],
        'feature_count': parsed['feature_count'],
        'kinds': parsed['kinds'],
        'bbox': parsed['bbox'],
        'unknown_records': parsed['unknown_records'],
        'warnings': parsed['warnings'],
        'warning_count': parsed['warning_count'],
        'records': parsed['records'],
        'error': error,
        'ok': error is None,
    }
    return payload


# ---------------------------------------------------------------------------
# Report reading and polling
# ---------------------------------------------------------------------------
def read_json_report(path):
    """Return the parsed JSON report, or ``None`` while it is missing/partial."""
    try:
        if os.path.getsize(str(path)) > MAX_REPORT_BYTES:
            raise ValueError('report file exceeds %d bytes: %s' % (MAX_REPORT_BYTES, path))
    except OSError:
        return None
    try:
        with open(str(path), 'r', encoding='utf-8-sig') as handle:
            payload = json.load(handle)
    except (OSError, ValueError):
        return None
    return payload if isinstance(payload, dict) else None


def poll_report(path, timeout_s, sleep=None, monotonic=None):
    """Poll ``path`` until the JSON report exists or ``timeout_s`` elapses.

    Returns ``{'ok','report','waited_s','timed_out','polls'}`` (plus an
    actionable ``error`` when it timed out).  It never raises for a missing
    report: a Gateway reply timeout and a slow script are expected here, and
    the caller decides what to report to the user.
    """
    sleep = sleep or time.sleep
    monotonic = monotonic or time.monotonic
    timeout_s = validate_timeout(timeout_s)
    started = monotonic()
    polls = 0
    while True:
        polls += 1
        report = read_json_report(path)
        elapsed = monotonic() - started
        if report is not None:
            return {'ok': True, 'report': report, 'waited_s': round(elapsed, 3),
                    'timed_out': False, 'polls': polls}
        if elapsed >= timeout_s:
            return {'ok': False, 'report': None, 'waited_s': round(elapsed, 3),
                    'timed_out': True, 'polls': polls,
                    'error': ('The generated script did not write its JSON report within '
                              '%d s (%d polls): %s. A Gateway timeout is not proof that the '
                              'operation failed: the script may still be running inside get.exe. '
                              'Inspect the Genesis console and the report path before '
                              'repeating it.' % (timeout_s, polls, path))}
        sleep(min(POLL_INTERVAL_S, max(timeout_s - elapsed, 0.0)) or POLL_INTERVAL_S)


def summarize_bulk_report(report, commands_total):
    """Reduce one bulk-write report to the tool's counters."""
    commands = report.get('commands')
    if not isinstance(commands, list):
        commands = []
    ok_count = 0
    failed_count = 0
    first = report.get('first_failure')
    if not isinstance(first, dict):
        first = None
    for item in commands:
        if isinstance(item, dict) and item.get('status') == 0:
            ok_count += 1
            continue
        failed_count += 1
        if first is None and isinstance(item, dict):
            first = item
    not_run = max(int(commands_total) - len(commands), 0)
    error = report.get('error')
    return {
        'ok': (report.get('ok') is True and not error and first is None
               and failed_count == 0 and not_run == 0),
        'commands_total': int(commands_total),
        'commands_ok': ok_count,
        'commands_failed': failed_count,
        'commands_not_run': not_run,
        'first_failure': first,
        'setup_failed': bool(report.get('setup_failed')),
        'report_ok': report.get('ok') is True,
        'report_error': error,
        'reported_at': report.get('finished_at'),
    }


def summarize_dump(payload):
    """Return only the summary fields of a dump payload (never the records)."""
    kinds = payload.get('kinds') if isinstance(payload.get('kinds'), dict) else {}
    normalized = {}
    for name in KIND_ORDER:
        try:
            normalized[name] = int(kinds.get(name, 0) or 0)
        except (TypeError, ValueError):
            normalized[name] = 0
    bbox = payload.get('bbox') if isinstance(payload.get('bbox'), dict) else None
    try:
        feature_count = int(payload.get('feature_count'))
    except (TypeError, ValueError):
        feature_count = sum(normalized.values())
    try:
        warning_count = int(payload.get('warning_count') or 0)
    except (TypeError, ValueError):
        warning_count = 0
    return {'ok': payload.get('ok') is True,
            'feature_count': feature_count,
            'kinds': normalized,
            'bbox': bbox,
            'warning_count': warning_count,
            'error': payload.get('error')}


#: Schemas the batch tools write; a report reader must name one of them.
REPORT_SCHEMAS = ('genesis-bulk-write-report-v1', 'genesis-feature-dump-v1')


def summarize_report_file(path, workspace_root):
    """Read one generated report file and return its tool-level summary.

    Offline only: no Genesis connection, no COM/AUX and no write.  This is the
    companion to the live fact that a generated script outlives the Gateway
    reply: after a timeout the caller can read the report later instead of
    re-running the batch.  The path follows the same workspace/``%TEMP%``
    allowlist as the dump tool, and raw feature records are never returned.
    """
    resolved = resolve_report_path(path, workspace_root)
    payload = read_json_report(resolved)
    if payload is None:
        raise ValueError('not a readable JSON report (missing, too large or invalid): %s'
                         % resolved)
    schema = payload.get('schema')
    if schema not in REPORT_SCHEMAS:
        raise ValueError('unsupported report schema %r; expected one of %s'
                         % (schema, ', '.join(REPORT_SCHEMAS)))
    result = {'path': str(resolved), 'schema': schema, 'finished_at': payload.get('finished_at')}
    if schema == 'genesis-bulk-write-report-v1':
        total = payload.get('commands_total')
        if isinstance(total, bool) or not isinstance(total, int) or total < 0:
            total = len(payload.get('commands') or [])
        result.update({'kind': 'bulk_write', 'layer': payload.get('layer'),
                       'unit': payload.get('unit')})
        result.update(summarize_bulk_report(payload, total))
    else:
        result.update({'kind': 'feature_dump', 'job': payload.get('job'),
                       'step': payload.get('step'), 'layer': payload.get('layer'),
                       'unit': payload.get('unit')})
        result.update(summarize_dump(payload))
    return result


# ---------------------------------------------------------------------------
# FEAT_HIST (read by the MCP process after the script, never by a script)
# ---------------------------------------------------------------------------
def feature_hist_args(job_name, step_name, layer_name):
    """Return the INFO arguments for one layer's FEAT_HIST counts."""
    validate_target(job_name, step_name, layer_name)
    return '-t layer -e %s/%s/%s -d FEAT_HIST' % (job_name, step_name, layer_name)


def histogram_from_info(data, warnings=None, transport=None):
    """Normalise parsed ``gFEAT_HIST*`` INFO variables to a histogram dict."""
    counts = {}
    for name in ('line', 'pad', 'surf', 'arc', 'text', 'total'):
        value = data.get('gFEAT_HIST' + name)
        try:
            counts[name] = int(value)
        except (TypeError, ValueError):
            counts[name] = None
    result = {'status': 'read' if any(value is not None for value in counts.values())
              else 'unavailable'}
    result.update(counts)
    if transport:
        result['transport'] = transport
    if warnings:
        result['warnings'] = list(warnings)
    if result['status'] != 'read':
        result['error'] = ('FEAT_HIST did not return gFEAT_HISTline/pad/surf/arc/text/total; '
                           'the layer counts are unknown')
    return result
