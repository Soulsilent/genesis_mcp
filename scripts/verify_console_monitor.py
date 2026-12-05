#!/usr/bin/env python3
"""Read-only acceptance harness for the Genesis console monitor (``genesis_console.py``).

Purpose
=======
Exercise the frozen public API of ``genesis_console`` against the live Genesis
``get.exe`` console screen buffer and against the MCP tool surface added to
``server.py``.  Every check is read-only: the harness NEVER sends a Genesis
command, never attaches to the Genesis process itself (the module under test is
supposed to use a child process), and never calls ``end_genesis_demand`` /
``disconnect_genesis`` or any write tool.

Checks (each PASS / FAIL / SKIP, with timing and a one-line reason)
--------------------------------------------------------------------
1. ``genesis_console`` imports and exposes the ten frozen API callables.
2. ``list_consoles()`` returns a list of dicts with pid/process/title/is_genesis
   and at least one ``is_genesis`` entry while ``get.exe`` is running.
3. ``snapshot()`` on the live console: snapshot ``ok is True``, ``rows_read > 0``,
   ``records`` non-empty, every record has ``kind`` (``command``/``warning``/
   ``error``/``internal``/``output``), ``raw``, ``status``, ``ok is None``,
   ``has_error`` (bool) and ``error_lines`` (list of str).  ``status`` is an int
   for ``kind='command'`` and may be None for the other kinds.  Console echo
   values are NOT return codes, so ``ok`` is always None.
4. Records are reassembled logical records: every banner record (all kinds
   except ``output``) starts at column 0 with ``***COMMAND|WARNING|ERROR|INTERNAL``
   and carries a payload line after its 80-char banner; every ``command`` record
   ends with its ``(<status>)`` value, consistent with ``record['status']``.
   ``output`` records (bare console lines, documented by the module) are
   exempt from the banner rule but must be non-empty.  Timestamps parse as
   ``DDMonYYYY.HHMMSS.mmm``, at least one COMMAND record contains the console
   constants (``GFX <pid>``, ``03.05(``, ``Windows``), and every
   ``error``/``internal`` record has ``has_error is True``.
5. ``load_error_catalog()`` returns a non-empty ``dict[int, str]``,
   ``describe_status(catalog, 0)`` is a sensible success text, an unknown status
   returns an explicit "unknown / not found" string instead of raising, and a
   console-domain value such as ``-1`` is described as "not a return code /
   unknown" rather than as a Genesis error.
6. Monitor lifecycle: ``start_monitor()`` -> status running -> short sleep (at
   most poll*3) -> ``events()`` with monotonic ``seq`` -> ``stop_monitor()`` ->
   status stopped, whole cycle under ~20 s.
7. ``events(only_failures=True)`` admits only records with ``has_error is True``;
   zero failures is a PASS (vacuous filter), not a skip.
8. No subprocess / thread leakage after the monitor cycles (psutil if
   importable, otherwise ``tasklist``; thread enumeration is always stdlib).
9. ``--via-server``: the ten console/bridge MCP tools exist on ``server`` and
   are registered on ``server.mcp`` (46 + 10 = 56 tools expected here),
   importing ``server`` has no Genesis-connection or process side effects, and
   the read-only tools answer when called with their defaults.  The two monitor
   tools and the three bridge tools are existence-checked only so the live
   session is left untouched.

Exit codes
----------
0    all runnable checks passed (SKIPs allowed)
1    at least one check FAILED
2    no FAIL, but a required precondition was missing (module / Genesis), so
     the run is unvalidated
3    harness or report-writing error
124  global watchdog fired (partial report written)

Usage examples
--------------
    .venv\\Scripts\\python.exe scripts\\verify_console_monitor.py
    .venv\\Scripts\\python.exe scripts\\verify_console_monitor.py --pid 15852 --tail 120 --verbose
    .venv\\Scripts\\python.exe scripts\\verify_console_monitor.py --via-server --json-report workspace/reports/console_verify.json
    python.exe scripts\\verify_console_monitor.py --help
    # stub/bring-up diagnostics without touching the repository:
    .venv\\Scripts\\python.exe scripts\\verify_console_monitor.py --module-dir C:\\temp\\stub

What this does NOT prove
------------------------
* Only the console lines currently present in the buffer are parsed; rare echo
  variants, localized status text, or commands spanning a screen reset are not
  covered.
* It cannot prove an MCP *client* sees the tools: ``--via-server`` imports
  ``server`` in-process and inspects the FastMCP registry directly.
* Without psutil, the child-process check compares the global ``python.exe`` PID
  set from ``tasklist`` and cannot prove ownership of a new process.
* It does not exercise concurrent console output, multiple simultaneous
  Genesis consoles, or recovery after the console window is closed.
* It cannot prove that importing the module never writes anything anywhere;
  only that ``server`` import does not connect/spawn.
* A PASS is necessary but not sufficient: see ``.agent-notes/acceptance.md``
  for what a human must still confirm.

Record schema assumed from the module docstring and the lead's live-console
refinement: ``kind`` is ``command``/``warning``/``error``/``internal``/
``output``; every record carries ``raw``, ``kind``, ``timestamp``, ``status``,
``ok`` (always None), ``has_error`` (bool), ``error_lines`` (list of str) and
the other documented keys.  ``raw`` joins its console rows with ``'\\n'``: an
80-char banner row starting with eleven stars at column 0, then the payload
row(s).  The parenthesised console value is NOT a Genesis return code and is
never looked up in ``ALL_ERRS``; ``output`` records are bare console lines.
"""

from __future__ import annotations

import argparse
import asyncio
import csv
import datetime as dt
import importlib
import inspect
import json
import os
import platform
import re
import subprocess
import sys
import threading
import time
import traceback
from pathlib import Path

SCHEMA = 'genesis_console_monitor_acceptance/1'
SCRIPT_PATH = Path(__file__).resolve()
PKG_DIR = SCRIPT_PATH.parent.parent
DEFAULT_REPORT = str(PKG_DIR / 'workspace' / 'reports' / 'console_monitor_verify.json')
DEFAULT_INSTALLATION = r'C:\genesis\e105'

PUBLIC_API = (
    'list_consoles',
    'snapshot',
    'monitor_status',
    'start_monitor',
    'events',
    'stop_monitor',
    'load_error_catalog',
    'describe_status',
    'analyze_records',
    'parse_records',
)

NEW_TOOL_NAMES = (
    'list_genesis_consoles',
    'read_genesis_console',
    'start_genesis_console_monitor',
    'genesis_console_monitor_status',
    'get_genesis_console_events',
    'stop_genesis_console_monitor',
    'get_genesis_command_history',
    'read_genesis_console_bridge',
    'genesis_console_capture_status',
    'read_genesis_console_auto',
)
READ_ONLY_TOOL_CALLS = (
    'list_genesis_consoles',
    'read_genesis_console',
    'genesis_console_monitor_status',
    'get_genesis_console_events',
    'get_genesis_command_history',
)
EXPECTED_SERVER_TOOL_COUNT = 56  # 46 existing tools + 10 console/bridge tools

MONITOR_BUDGET_S = 20.0
CALL_THREAD_NAME = 'verify-console-call'
RECORD_REQUIRED_KEYS = ('raw', 'kind', 'status', 'ok', 'has_error', 'error_lines')
CONSOLE_KINDS = ('command', 'warning', 'error', 'internal', 'output')
BANNER_KINDS = ('command', 'warning', 'error', 'internal')
RUNNING_KEYS = ('running', 'is_running', 'active', 'monitoring', 'started', 'monitor_running')

TS_FORMAT_RE = re.compile(r'^(\d{2})([A-Za-z]{3})(\d{4})\.(\d{2})(\d{2})(\d{2})\.(\d{3})$')
TS_FIND_RE = re.compile(r'(?<!\d)(\d{2}[A-Za-z]{3}\d{4}\.\d{6}\.\d{3})(?!\d)')
# A record banner always starts at column 0: eleven stars + the marker word.
BANNER_START_RE = re.compile(r'^\*{3,}(COMMAND|WARNING|ERROR|INTERNAL)\b')
# Only COMMAND echoes carry the trailing console value.
COMMAND_STATUS_END_RE = re.compile(r'\(\s*(-?\d+)\s*\)\s*$')
# Constant header fields of every Genesis 10.05 console banner.
GFX_RE = re.compile(r'GFX\s+\d+')
CONSOLE_STATUS_RE = re.compile(
    r'not\s+a\s+(return\s+)?code|not\s+a\s+status|console|unknown|not\s+found'
    r'|no\s+entry|not\s+in\b|不是.*(返回|状态|代码)|控制台|未知',
    re.IGNORECASE,
)
UNKNOWN_RE = re.compile(
    r'unknown|not\s+found|no\s+entry|no\s+such|unmapped|undefined|unrecognized'
    r'|未|未知|无对应|无此|找不到',
    re.IGNORECASE,
)
SUCCESS_RE = re.compile(
    r'\b(ok|success|succeed|completed?|done|normal|no\s+error|accepted|clean)\b'
    r'|成功|完成|正常|无错',
    re.IGNORECASE,
)
MONTHS = {
    'jan': 1, 'feb': 2, 'mar': 3, 'apr': 4, 'may': 5, 'jun': 6,
    'jul': 7, 'aug': 8, 'sep': 9, 'oct': 10, 'nov': 11, 'dec': 12,
}


# --------------------------------------------------------------------------- #
# Small helpers
# --------------------------------------------------------------------------- #
def _clip(value, limit=300):
    """Collapse whitespace and truncate, always returning a printable string."""
    try:
        text = value if isinstance(value, str) else repr(value)
    except Exception:  # pragma: no cover - defensive
        text = '<unprintable>'
    text = re.sub(r'\s+', ' ', text).strip()
    if len(text) > limit:
        text = text[: max(0, limit - 3)] + '...'
    return text


def _describe_exc(exc):
    name = type(exc).__name__
    message = _clip(str(exc), 260)
    return '{0}: {1}'.format(name, message) if message else name


def _payload_summary(payload, limit=160):
    """Compact, JSON-safe view of a module return value."""
    if not isinstance(payload, dict):
        return {'type': type(payload).__name__}
    summary = {}
    for key, value in payload.items():
        if key in ('records', 'events'):
            summary[key] = 'list(len={0})'.format(len(value)) if isinstance(value, list) else _clip(value, limit)
        elif isinstance(value, str):
            summary[key] = _clip(value, limit)
        elif isinstance(value, (int, float, bool)) or value is None:
            summary[key] = value
        else:
            summary[key] = '<{0}>'.format(type(value).__name__)
    return summary


def _event_records(payload, label):
    """(records, error) for an events()/snapshot payload."""
    if not isinstance(payload, dict):
        return None, '{0} returned {1}, expected dict'.format(label, type(payload).__name__)
    records = payload.get('records')
    if not isinstance(records, list):
        records = payload.get('events')
    if not isinstance(records, list):
        return None, '{0} has no list under "records" (keys: {1})'.format(
            label, ', '.join(sorted(payload.keys())))
    return records, None


def _parse_console_timestamp(value):
    """Return a datetime for DDMonYYYY.HHMMSS.mmm, else None."""
    if not isinstance(value, str):
        return None
    match = TS_FORMAT_RE.match(value.strip())
    if not match:
        return None
    day = int(match.group(1))
    month = MONTHS.get(match.group(2).lower())
    year = int(match.group(3))
    hour = int(match.group(4))
    minute = int(match.group(5))
    second = int(match.group(6))
    millisecond = int(match.group(7))
    if month is None:
        return None
    try:
        return dt.datetime(year, month, day, hour, minute, second, millisecond * 1000)
    except ValueError:
        return None


class CallTimeout(RuntimeError):
    """A bounded module call did not return in time."""


def _call(fn, args=(), kwargs=None, timeout=15.0, label=None):
    """Run ``fn`` in a daemon thread, bounded by ``timeout`` seconds."""
    kwargs = dict(kwargs or {})
    box = {}

    def runner():
        try:
            box['value'] = fn(*args, **kwargs)
        except BaseException as exc:  # noqa: BLE001 - re-raised to the caller
            box['error'] = exc
            box['traceback'] = traceback.format_exc()

    thread = threading.Thread(target=runner, name=CALL_THREAD_NAME, daemon=True)
    thread.start()
    thread.join(timeout)
    if thread.is_alive():
        raise CallTimeout(
            '{0} did not finish within {1:g}s'.format(label or getattr(fn, '__name__', 'call'), timeout)
        )
    if 'error' in box:
        exc = box['error']
        try:
            setattr(exc, '_verify_traceback', box.get('traceback', ''))
        except Exception:  # pragma: no cover - defensive
            pass
        raise exc
    return box.get('value')


def _call_kwargs(fn, kwargs, timeout, label):
    """Call with keyword arguments, retrying without ``timeout`` if unsupported."""
    try:
        return _call(fn, (), kwargs, timeout, label)
    except TypeError as exc:
        message = str(exc)
        if 'timeout' in kwargs and 'timeout' in message and 'keyword' in message:
            fallback = dict(kwargs)
            fallback.pop('timeout', None)
            return _call(fn, (), fallback, timeout, label)
        raise


def _run_capture(command, timeout=5.0):
    try:
        completed = subprocess.run(
            command,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=timeout,
        )
        return (
            completed.returncode,
            completed.stdout.decode('utf-8', 'replace'),
            completed.stderr.decode('utf-8', 'replace'),
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return None, '', str(exc)


def _tasklist_pids(image_name):
    """PIDs from tasklist for an image, or None when tasklist failed."""
    code, out, _err = _run_capture(
        ['tasklist', '/FO', 'CSV', '/NH', '/FI', 'IMAGENAME eq {0}'.format(image_name)]
    )
    if code is None or code != 0:
        return None
    pids = set()
    for row in csv.reader(out.splitlines()):
        if len(row) >= 2 and row[1].strip().isdigit():
            pids.add(int(row[1]))
    return pids


def _pid_exists(pid, psutil_mod):
    if psutil_mod is not None:
        try:
            return psutil_mod.pid_exists(pid)
        except Exception:
            return None
    code, out, _err = _run_capture(['tasklist', '/FI', 'PID eq {0}'.format(pid), '/FO', 'CSV', '/NH'])
    if code is None:
        return None
    return str(pid) in out


def _window_process_pids():
    """Top-level window owner PIDs (window enumeration survives sandboxed
    process-list filtering, where process_iter/tasklist may see nothing)."""
    if os.name != 'nt':
        return set()
    try:
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.windll.user32
        pids = set()

        @ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)
        def callback(hwnd, _lparam):
            pid = wintypes.DWORD()
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            if pid.value:
                pids.add(int(pid.value))
            return True

        user32.EnumWindows(callback, 0)
        return pids
    except Exception:
        return set()


def _genesis_pids(psutil_mod):
    """Return (set of get.exe PIDs or None, probe method).

    Process enumeration can be filtered in a sandboxed child; opening a process
    by PID still works, so window owner PIDs are checked via ``Process(pid)``.
    """
    if psutil_mod is not None:
        found = set()
        try:
            iterator = list(psutil_mod.process_iter(['pid', 'name']))
        except Exception:
            iterator = []
        for process in iterator:
            try:
                info = process.info
                name = str(info.get('name') or '').lower()
                if name in ('get.exe', 'get'):
                    found.add(int(info['pid']))
            except Exception:
                continue
        if found:
            return found, 'psutil'
        for pid in _window_process_pids():
            try:
                name = (psutil_mod.Process(pid).name() or '').lower()
            except Exception:
                continue
            if name in ('get.exe', 'get'):
                found.add(int(pid))
        return found, 'psutil+windows' if found else 'psutil'
    pids = _tasklist_pids('get.exe')
    if pids is None:
        return None, 'tasklist-unavailable'
    return pids, 'tasklist'


def _child_python_pids(psutil_mod):
    """Python descendant PIDs of this process, or None when psutil is absent."""
    if psutil_mod is None:
        return None
    try:
        me = psutil_mod.Process()
        pids = set()
        for child in me.children(recursive=True):
            try:
                name = (child.name() or '').lower()
            except Exception:
                continue
            if name.startswith('python'):
                pids.add(int(child.pid))
        return pids
    except Exception:
        return None


def _all_python_pids():
    pids = set()
    for image in ('python.exe', 'pythonw.exe'):
        found = _tasklist_pids(image)
        if found:
            pids.update(found)
    return pids


def _thread_map():
    current = threading.current_thread()
    return {
        thread.ident: thread.name
        for thread in threading.enumerate()
        if thread is not current and thread.ident is not None
    }


def _wait_until(predicate, timeout, interval=0.1):
    """Re-evaluate ``predicate`` until it is falsy or ``timeout`` expires."""
    deadline = time.monotonic() + max(0.0, timeout)
    value = predicate()
    while value and time.monotonic() < deadline:
        time.sleep(interval)
        value = predicate()
    return value


def _running_flag(payload):
    """(value, key) of the monitor running flag; ValueError when absent."""
    if not isinstance(payload, dict):
        raise ValueError('monitor_status() returned {0}, expected dict'.format(type(payload).__name__))
    for key in RUNNING_KEYS:
        if key in payload and isinstance(payload[key], bool):
            return payload[key], key
    raise ValueError(
        'monitor_status() has no boolean running flag (keys: {0})'.format(
            ', '.join(sorted(payload.keys()))
        )
    )


def _load_psutil():
    try:
        import psutil  # noqa: F401 - optional dependency, detected at runtime

        return psutil
    except Exception:
        return None


def _integrity_level(pid=None):
    """Return ``(label, numeric)`` mandatory integrity of a process.

    A Low/Medium-integrity process cannot ``AttachConsole`` to a High-integrity
    Genesis console (WinError 5).  Detecting that lets the harness explain an
    otherwise opaque access-denied instead of blaming the parser.
    """
    if os.name != 'nt':
        return None, None
    try:
        import ctypes
        from ctypes import wintypes

        advapi32 = ctypes.WinDLL('advapi32', use_last_error=True)
        kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)
        kernel32.GetCurrentProcess.restype = wintypes.HANDLE
        kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.CloseHandle.restype = wintypes.BOOL
        advapi32.OpenProcessToken.argtypes = [
            wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE)]
        advapi32.OpenProcessToken.restype = wintypes.BOOL
        advapi32.GetTokenInformation.argtypes = [
            wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD,
            ctypes.POINTER(wintypes.DWORD)]
        advapi32.GetTokenInformation.restype = wintypes.BOOL
        advapi32.GetSidSubAuthorityCount.argtypes = [ctypes.c_void_p]
        advapi32.GetSidSubAuthorityCount.restype = ctypes.POINTER(ctypes.c_ubyte)
        advapi32.GetSidSubAuthority.argtypes = [ctypes.c_void_p, wintypes.DWORD]
        advapi32.GetSidSubAuthority.restype = ctypes.POINTER(wintypes.DWORD)

        class SidAndAttributes(ctypes.Structure):
            _fields_ = [('Sid', ctypes.c_void_p), ('Attributes', wintypes.DWORD)]

        class TokenMandatoryLabel(ctypes.Structure):
            _fields_ = [('Label', SidAndAttributes)]

        process_handle = kernel32.GetCurrentProcess()
        close_process = False
        if pid is not None:
            process_handle = kernel32.OpenProcess(0x1000, False, int(pid))
            close_process = True
            if not process_handle:
                return None, None
        token_handle = wintypes.HANDLE()
        try:
            if not advapi32.OpenProcessToken(
                    process_handle, 0x0008, ctypes.byref(token_handle)):
                return None, None
            size = wintypes.DWORD()
            advapi32.GetTokenInformation(token_handle, 25, None, 0, ctypes.byref(size))
            if not size.value:
                return None, None
            buffer = ctypes.create_string_buffer(size.value)
            if not advapi32.GetTokenInformation(
                    token_handle, 25, buffer, size, ctypes.byref(size)):
                return None, None
            label = ctypes.cast(buffer, ctypes.POINTER(TokenMandatoryLabel)).contents
            count = advapi32.GetSidSubAuthorityCount(label.Label.Sid).contents
            rid = advapi32.GetSidSubAuthority(label.Label.Sid, count.value - 1).contents
            names = {0x1000: 'Low', 0x2000: 'Medium', 0x3000: 'High', 0x4000: 'System'}
            return names.get(rid.value, hex(rid.value)), int(rid.value)
        finally:
            if token_handle:
                kernel32.CloseHandle(token_handle)
            if close_process and process_handle:
                kernel32.CloseHandle(process_handle)
    except Exception:
        return None, None


# --------------------------------------------------------------------------- #
# Results and CLI
# --------------------------------------------------------------------------- #
class CheckResult:
    def __init__(self, check_id, name, status, reason, duration_s, details, critical):
        self.check_id = check_id
        self.name = name
        self.status = status
        self.reason = reason
        self.duration_s = duration_s
        self.details = details
        self.critical = critical

    def as_dict(self):
        return {
            'id': self.check_id,
            'name': self.name,
            'status': self.status,
            'reason': self.reason,
            'duration_s': round(self.duration_s, 3),
            'critical_skip': bool(self.critical),
            'details': self.details,
        }


def _parse_args(argv):
    parser = argparse.ArgumentParser(
        prog='verify_console_monitor.py',
        description=(
            'Read-only acceptance harness for genesis_console.py (Genesis 10.05 '
            'get.exe console screen buffer). Never sends a Genesis command.'
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            'Examples:\n'
            '  python scripts/verify_console_monitor.py\n'
            '  python scripts/verify_console_monitor.py --pid 15852 --tail 120 --verbose\n'
            '  python scripts/verify_console_monitor.py --via-server --json-report out.json\n'
            '\n'
            'Exit codes: 0 pass, 1 fail, 2 precondition missing (unvalidated), '
            '3 harness error, 124 watchdog.\n'
        ),
    )
    parser.add_argument('--pid', type=int, default=None, help='Genesis get.exe PID (default: auto-detect)')
    parser.add_argument('--title', default='', help='console title filter / snapshot title (default: empty)')
    parser.add_argument('--tail', type=int, default=40, help='console rows to read (default: 40)')
    parser.add_argument('--poll-ms', type=int, default=300, help='monitor poll interval in ms (default: 300)')
    parser.add_argument('--timeout', type=float, default=15.0, help='per-call timeout in seconds (default: 15)')
    parser.add_argument('--json-report', default=DEFAULT_REPORT, help='JSON report path (default: workspace/reports/console_monitor_verify.json)')
    parser.add_argument('--skip-monitor', action='store_true', help='skip checks 6 and 7 (start/stop monitor)')
    parser.add_argument('--verbose', action='store_true', help='print full check details and diagnostics')
    parser.add_argument('--via-server', action='store_true', help='also import server.py and verify the 7 new MCP tools')
    parser.add_argument('--module-dir', default='', help='import genesis_console from this directory only (stub diagnostics)')
    parser.add_argument('--installation-path', default='', help='Genesis installation for the error catalog (default: workspace/config.json, then C:\\genesis\\e105)')
    args = parser.parse_args(argv)

    if args.tail < 1 or args.tail > 10000:
        parser.error('--tail must be between 1 and 10000')
    if args.poll_ms < 50 or args.poll_ms > 60000:
        parser.error('--poll-ms must be between 50 and 60000')
    if not (0.2 <= args.timeout <= 300.0):
        parser.error('--timeout must be between 0.2 and 300 seconds')
    if args.pid is not None and args.pid <= 0:
        parser.error('--pid must be a positive integer')
    if '\x00' in args.title:
        parser.error('--title must not contain NUL')
    if not str(args.json_report).strip():
        parser.error('--json-report must not be empty')
    if args.module_dir and not Path(args.module_dir).is_dir():
        parser.error('--module-dir does not exist: {0}'.format(args.module_dir))
    return args


def _resolve_installation(cfg):
    if cfg.installation_path:
        return Path(cfg.installation_path).expanduser(), '--installation-path'
    config_path = PKG_DIR / 'workspace' / 'config.json'
    try:
        if config_path.is_file():
            data = json.loads(config_path.read_text(encoding='utf-8'))
            value = data.get('installation_path') if isinstance(data, dict) else None
            if isinstance(value, str) and value.strip():
                return Path(value).expanduser(), str(config_path)
    except Exception:
        pass
    for env_name in ('GENESIS_HOME', 'GENESIS_INSTALLATION_PATH'):
        value = os.environ.get(env_name)
        if value:
            return Path(value).expanduser(), 'env:{0}'.format(env_name)
    return Path(DEFAULT_INSTALLATION), 'fallback'


# --------------------------------------------------------------------------- #
# Runner
# --------------------------------------------------------------------------- #
class Runner:
    def __init__(self, cfg):
        self.cfg = cfg
        self.psutil = _load_psutil()
        self.psutil_version = getattr(self.psutil, '__version__', None) if self.psutil else None
        self.child_method = 'psutil' if self.psutil is not None else 'tasklist'
        self.installation_path, self.installation_source = _resolve_installation(cfg)
        self.get_exe_pids, self.get_exe_method = _genesis_pids(self.psutil)
        self.python_before_monitor = None

        self.module = None
        self.module_file = None
        self.api_ready = False
        self.consoles = []
        self.target_console = None
        self.target_pid = None
        self.console_live = False
        self.snapshot = None
        self.self_integrity = None
        self.self_integrity_rid = None
        self.console_integrity = None
        self.integrity_block = ''

        self.monitor_attempted = False
        self._baselines_captured = False
        self.thread_before_monitor = {}
        self.child_before_monitor = None

        self.results = []
        self.notes = []
        self.aborted = False
        self._finalizing = False
        self._lock = threading.RLock()
        self._watchdog = None
        self._started_at = time.time()
        self.watchdog_budget = max(60.0, 20.0 + cfg.timeout * 10.0)

    # -- orchestration ----------------------------------------------------- #
    def run(self):
        self.emit_header()
        self._watchdog = threading.Timer(self.watchdog_budget, self._abort)
        self._watchdog.daemon = True
        self._watchdog.start()
        try:
            self._capture_baselines()
            checks = (
                (1, 'module import', self.check_module_import),
                (2, 'list_consoles() shape', self.check_list_consoles),
                (3, 'snapshot() live console', self.check_snapshot),
                (4, 'record reassembly + timestamps', self.check_records),
                (5, 'error catalog', self.check_catalog),
                (6, 'monitor lifecycle', self.check_monitor),
                (7, 'only_failures filter', self.check_only_failures),
                (8, 'process/thread leakage', self.check_leakage),
                (9, 'MCP server tools (--via-server)', self.check_server_tools),
            )
            for check_id, name, function in checks:
                self._run_check(check_id, name, function)
        finally:
            self._watchdog.cancel()
            self._finalizing = True

        code = self._exit_code()
        written, error = self.write_report(code)
        if not written:
            print('REPORT WRITE FAILED: {0}'.format(error), file=sys.stderr)
            code = 3
        self.emit_summary(code)
        return code

    def _run_check(self, check_id, name, function):
        started = time.perf_counter()
        status, reason, details = 'FAIL', 'check raised before reporting', {}
        try:
            outcome = function()
            if not isinstance(outcome, tuple) or len(outcome) != 3:
                raise TypeError('check must return (status, reason, details)')
            status, reason, details = outcome
            if status not in ('PASS', 'FAIL', 'SKIP'):
                status, reason = 'FAIL', 'check returned invalid status {0!r}'.format(status)
        except CallTimeout as exc:
            status, reason, details = 'FAIL', str(exc), {'error_type': 'CallTimeout'}
        except Exception as exc:  # noqa: BLE001 - a check must never crash the run
            status, reason, details = 'FAIL', _describe_exc(exc), {'error_type': type(exc).__name__}
        if not isinstance(details, dict):
            details = {'value': _clip(details)}
        critical = bool(details.pop('_critical', False))
        result = CheckResult(
            check_id,
            name,
            status,
            _clip(reason, 400) or status,
            time.perf_counter() - started,
            details,
            critical,
        )
        with self._lock:
            self.results.append(result)
        self.emit_row(result)
        if self.cfg.verbose and details:
            try:
                print(json.dumps(details, ensure_ascii=False, indent=2, default=str))
            except Exception:
                print(_clip(details, 1000))

    def _skip(self, reason, critical=False):
        details = {}
        if critical:
            details['_critical'] = True
        return 'SKIP', reason, details

    def _capture_baselines(self):
        """Record process/thread state before any module call, so a leaked
        snapshot child is caught too (not just children of the monitor)."""
        if self._baselines_captured:
            return
        self._baselines_captured = True
        self.thread_before_monitor = _thread_map()
        self.child_before_monitor = _child_python_pids(self.psutil)
        if self.psutil is None:
            self.python_before_monitor = _all_python_pids()

    def _require_module(self):
        if self.module is None:
            return 'genesis_console module is not importable (see check 1)'
        if not self.api_ready:
            return 'genesis_console API is incomplete (see check 1)'
        return ''

    def _exit_code(self):
        if any(result.status == 'FAIL' for result in self.results):
            return 1
        if any(result.status == 'SKIP' and result.critical for result in self.results):
            return 2
        return 0

    # -- output ------------------------------------------------------------ #
    def emit_header(self):
        module_dir = Path(self.cfg.module_dir).expanduser() if self.cfg.module_dir else PKG_DIR
        module_path = module_dir / 'genesis_console.py'
        if self.cfg.module_dir:
            module_text = '{0} (from --module-dir)'.format(module_path)
        else:
            module_text = '{0} [{1}]'.format(module_path, 'present' if module_path.is_file() else 'MISSING')
        if self.get_exe_pids is None:
            genesis_text = 'get.exe probe unavailable ({0})'.format(self.get_exe_method)
        elif self.get_exe_pids:
            genesis_text = 'get.exe running pid {0} ({1})'.format(sorted(self.get_exe_pids), self.get_exe_method)
        else:
            genesis_text = (
                'get.exe not enumerated ({0}); process lists may be filtered, '
                'pass --pid if needed'.format(self.get_exe_method)
            )
        print('Genesis console monitor acceptance (read-only)')
        print('  module   : {0}'.format(module_text))
        print('  genesis  : {0}; installation {1} ({2})'.format(
            genesis_text, self.installation_path, self.installation_source))
        print('  options  : pid={0} title={1!r} tail={2} poll_ms={3} timeout={4:g}s skip_monitor={5} via_server={6}'.format(
            self.cfg.pid if self.cfg.pid is not None else 'auto',
            self.cfg.title,
            self.cfg.tail,
            self.cfg.poll_ms,
            self.cfg.timeout,
            'yes' if self.cfg.skip_monitor else 'no',
            'yes' if self.cfg.via_server else 'no',
        ))
        print('  python   : {0} ({1})'.format(sys.version.split()[0], sys.executable))
        print('  report   : {0}'.format(self.cfg.json_report))
        print('')
        print('{0:<3}{1:<36}{2:<8}{3:<10}{4}'.format('#', 'CHECK', 'RESULT', 'TIME', 'REASON'))
        print('-' * 112)

    def emit_row(self, result):
        print('{0:<3}{1:<36}{2:<8}{3:<10}{4}'.format(
            result.check_id,
            result.name[:35],
            result.status,
            '{0:.3f}s'.format(result.duration_s),
            _clip(result.reason, 70),
        ))
        sys.stdout.flush()

    def emit_summary(self, code):
        counts = {'PASS': 0, 'FAIL': 0, 'SKIP': 0}
        for result in self.results:
            counts[result.status] = counts.get(result.status, 0) + 1
        print('-' * 112)
        print('SUMMARY  {0} PASS, {1} FAIL, {2} SKIP   exit={3}   total={4:.2f}s'.format(
            counts['PASS'], counts['FAIL'], counts['SKIP'], code,
            sum(result.duration_s for result in self.results)))
        if code == 1:
            failed = [result for result in self.results if result.status == 'FAIL']
            print('FAILED   ' + '; '.join('{0}. {1}'.format(r.check_id, _clip(r.reason, 80)) for r in failed))
            print('NEXT     inspect the JSON details and .agent-notes/acceptance.md before retrying')
        elif code == 2:
            print('UNVALIDATED  a precondition was missing; see SKIP reasons above')
        elif code == 3:
            print('HARNESS ERROR  the JSON report could not be written')
        for note in self.notes[:5]:
            print('NOTE     {0}'.format(_clip(note, 100)))
        print('REPORT   {0}'.format(self.cfg.json_report))

    # -- report ------------------------------------------------------------ #
    def build_report(self, code):
        with self._lock:
            results = list(self.results)
        counts = {'PASS': 0, 'FAIL': 0, 'SKIP': 0}
        for result in results:
            counts[result.status] = counts.get(result.status, 0) + 1
        module_search = Path(self.cfg.module_dir).expanduser() if self.cfg.module_dir else PKG_DIR
        return {
            'schema': SCHEMA,
            'generated_at': dt.datetime.now().astimezone().isoformat(),
            'argv': list(sys.argv[1:]),
            'python': {
                'version': sys.version.split()[0],
                'executable': sys.executable,
            },
            'platform': platform.platform(),
            'package_dir': str(PKG_DIR),
            'module': {
                'search_dir': str(module_search),
                'candidate_path': str(module_search / 'genesis_console.py'),
                'file': self.module_file,
                'api_ready': self.api_ready,
            },
            'configuration': {
                'pid': self.cfg.pid,
                'title': self.cfg.title,
                'tail': self.cfg.tail,
                'poll_ms': self.cfg.poll_ms,
                'timeout_s': self.cfg.timeout,
                'skip_monitor': bool(self.cfg.skip_monitor),
                'via_server': bool(self.cfg.via_server),
                'module_dir': self.cfg.module_dir or None,
                'json_report': self.cfg.json_report,
            },
            'environment': {
                'genesis_pids': sorted(self.get_exe_pids) if self.get_exe_pids is not None else None,
                'genesis_probe': self.get_exe_method,
                'installation_path': str(self.installation_path),
                'installation_source': self.installation_source,
                'psutil_version': self.psutil_version,
                'child_check_method': self.child_method,
                'console_target_pid': self.target_pid,
                'console_live': self.console_live,
                'harness_integrity': self.self_integrity,
                'console_integrity': self.console_integrity,
            },
            'checks': [result.as_dict() for result in results],
            'summary': {
                'pass': counts['PASS'],
                'fail': counts['FAIL'],
                'skip': counts['SKIP'],
                'critical_skips': sum(1 for r in results if r.status == 'SKIP' and r.critical),
                'exit_code': code,
                'total_check_seconds': round(sum(r.duration_s for r in results), 3),
                'wall_seconds': round(time.time() - self._started_at, 3),
            },
            'notes': list(self.notes),
            'aborted_by_watchdog': self.aborted,
        }

    def write_report(self, code):
        report = self.build_report(code)
        path = Path(self.cfg.json_report).expanduser()
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            payload = json.dumps(report, ensure_ascii=False, indent=2, default=str)
            temporary = path.with_name(path.name + '.tmp')
            with open(str(temporary), 'w', encoding='utf-8', newline='\n') as stream:
                stream.write(payload)
            os.replace(str(temporary), str(path))
            return True, None
        except Exception as exc:  # noqa: BLE001 - reported as harness error
            return False, _describe_exc(exc)

    def _abort(self):
        if self._finalizing:
            return
        self.aborted = True
        try:
            self.write_report(124)
        except Exception:
            pass
        try:
            print('\nWATCHDOG: acceptance run exceeded {0:g}s; partial results written.'.format(self.watchdog_budget))
            sys.stdout.flush()
            sys.stderr.flush()
        except Exception:
            pass
        os._exit(124)

    # ------------------------------------------------------------------ #
    # Check 1: import
    # ------------------------------------------------------------------ #
    def check_module_import(self):
        cfg = self.cfg
        if cfg.module_dir:
            search_dirs = [Path(cfg.module_dir).expanduser().resolve()]
        else:
            search_dirs = [PKG_DIR]
        for directory in reversed(search_dirs):
            entry = str(directory)
            if entry in sys.path:
                sys.path.remove(entry)
            sys.path.insert(0, entry)
        sys.modules.pop('genesis_console', None)
        candidate = search_dirs[0] / 'genesis_console.py'
        details = {
            'search_dirs': [str(item) for item in search_dirs],
            'candidate_path': str(candidate),
            'candidate_exists': candidate.is_file(),
        }
        try:
            module = _call(
                importlib.import_module,
                ('genesis_console',),
                {},
                cfg.timeout,
                'import genesis_console',
            )
        except Exception as exc:
            details['error'] = _describe_exc(exc)
            return (
                'FAIL',
                'cannot import genesis_console ({0}); expected {1}'.format(_describe_exc(exc), candidate),
                details,
            )
        self.module = module
        self.module_file = getattr(module, '__file__', None)
        missing = [name for name in PUBLIC_API if not callable(getattr(module, name, None))]
        self.api_ready = not missing
        details.update({
            'module_file': self.module_file,
            'module_version': getattr(module, '__version__', None),
            'api_missing': missing,
            'public_api_count': len(PUBLIC_API),
        })
        if missing:
            return 'FAIL', 'module imported but missing callables: {0}'.format(', '.join(missing)), details
        return 'PASS', 'genesis_console imported from {0}'.format(_clip(self.module_file, 90)), details

    # ------------------------------------------------------------------ #
    # Check 2: list_consoles
    # ------------------------------------------------------------------ #
    @staticmethod
    def _inspect_consoles(consoles):
        problems = []
        if not isinstance(consoles, list):
            return [], [], ['list_consoles() returned {0}, expected list'.format(type(consoles).__name__)]
        summaries = []
        genesis_entries = []
        for index, entry in enumerate(consoles):
            if not isinstance(entry, dict):
                problems.append('#{0} is {1}, not dict'.format(index, type(entry).__name__))
                continue
            summary = {}
            for key in ('pid', 'process', 'title', 'is_genesis'):
                if key in entry:
                    value = entry[key]
                    summary[key] = _clip(value, 100) if isinstance(value, str) else value
                else:
                    problems.append('#{0} missing key {1!r}'.format(index, key))
            pid = entry.get('pid')
            if not (isinstance(pid, int) and not isinstance(pid, bool) and pid > 0):
                problems.append('#{0} pid={1!r} is not a positive int'.format(index, pid))
            if not isinstance(entry.get('process'), str):
                problems.append('#{0} process is not str'.format(index))
            if not isinstance(entry.get('title'), str):
                problems.append('#{0} title is not str'.format(index))
            if not isinstance(entry.get('is_genesis'), bool):
                problems.append('#{0} is_genesis is not bool'.format(index))
            if (
                entry.get('is_genesis') is True
                and isinstance(pid, int)
                and not isinstance(pid, bool)
                and pid > 0
            ):
                genesis_entries.append(entry)
            summaries.append(summary)
        return summaries, genesis_entries, problems

    def check_list_consoles(self):
        cfg = self.cfg
        reason = self._require_module()
        if reason:
            return self._skip(reason, True)
        self.get_exe_pids, self.get_exe_method = _genesis_pids(self.psutil)
        details = {
            'genesis_pids': sorted(self.get_exe_pids) if self.get_exe_pids is not None else None,
            'genesis_probe': self.get_exe_method,
        }
        try:
            consoles = _call(self.module.list_consoles, (), {}, cfg.timeout, 'list_consoles()')
        except Exception as exc:
            details['error'] = _describe_exc(exc)
            return 'FAIL', 'list_consoles() raised {0}'.format(_describe_exc(exc)), details
        summaries, genesis_entries, problems = self._inspect_consoles(consoles)
        self.consoles = summaries
        details['consoles'] = summaries
        details['problems'] = problems[:10]

        target = None
        target_console = None
        if cfg.pid is not None:
            alive = _pid_exists(cfg.pid, self.psutil)
            details['requested_pid_alive'] = alive
            if alive is False:
                return self._skip(
                    'PID {0} is not running; list_consoles() reported {1} console(s)'.format(
                        cfg.pid, len(summaries)),
                    True,
                )
            target = cfg.pid
            for entry in genesis_entries:
                if entry.get('pid') == cfg.pid:
                    target_console = entry
                    break
            if target_console is None:
                details['note'] = 'requested PID is not among is_genesis entries'
                problems.append('requested PID {0} is not listed as an is_genesis console'.format(cfg.pid))
        else:
            pool = genesis_entries
            if cfg.title:
                matches = [entry for entry in pool if cfg.title.lower() in str(entry.get('title', '')).lower()]
                if matches:
                    pool = matches
                elif pool:
                    details['note'] = 'no title matched {0!r}; using first is_genesis console'.format(cfg.title)
            if pool:
                target_console = pool[0]
                target = int(pool[0].get('pid'))

        if target is None:
            if self.get_exe_pids:
                problems.append(
                    'get.exe is running ({0}) but list_consoles() reports no is_genesis console'.format(
                        sorted(self.get_exe_pids))
                )
                details['problems'] = problems[:10]
                return 'FAIL', problems[-1], details
            if self.get_exe_pids is None:
                details['problems'] = problems[:10]
                return self._skip('could not determine whether get.exe runs; no console listed', True)
            details['problems'] = problems[:10]
            return self._skip(
                'no Genesis console found (get.exe probe: {0}); start Genesis or '
                'pass --pid <get.exe pid>'.format(self.get_exe_method), True)

        self.target_pid = target
        self.target_console = target_console
        self.console_live = True
        if not self.get_exe_pids:
            self.notes.append(
                'process enumeration did not see get.exe; relying on list_consoles() evidence')
        self.self_integrity, self.self_integrity_rid = _integrity_level(None)
        self.console_integrity, target_rid = _integrity_level(target)
        details['harness_integrity'] = self.self_integrity
        details['console_integrity'] = self.console_integrity
        if (
            self.self_integrity_rid is not None
            and target_rid is not None
            and self.self_integrity_rid < target_rid
        ):
            self.integrity_block = (
                'harness token integrity {0} is lower than the get.exe console {1}; '
                'AttachConsole fails with ERROR_ACCESS_DENIED. Run the harness from an '
                'elevated, non-sandboxed shell.'.format(
                    self.self_integrity, self.console_integrity))
            self.notes.append(self.integrity_block)
        details['target_pid'] = target
        details['target_console'] = target_console
        details['problems'] = problems[:10]
        if problems:
            return 'FAIL', '; '.join(problems[:3]), details
        summary = _payload_summary(target_console or {})
        return (
            'PASS',
            '{0} console(s), {1} is_genesis; target pid={2} process={3!r}'.format(
                len(summaries), len(genesis_entries), target,
                _clip(str(summary.get('process', '')), 40)),
            details,
        )

    # ------------------------------------------------------------------ #
    # Check 3: snapshot
    # ------------------------------------------------------------------ #
    def check_snapshot(self):
        cfg = self.cfg
        reason = self._require_module()
        if reason:
            return self._skip(reason, True)
        if not self.console_live or self.target_pid is None:
            return self._skip('no live Genesis console to read (see check 2)', True)
        kwargs = {
            'pid': self.target_pid,
            'title': cfg.title,
            'tail_lines': cfg.tail,
            'timeout': min(cfg.timeout, 15.0),
        }
        details = {'request': dict(kwargs)}
        try:
            snapshot = _call_kwargs(self.module.snapshot, kwargs, cfg.timeout + 2.0, 'snapshot()')
        except Exception as exc:
            details['error'] = _describe_exc(exc)
            return 'FAIL', 'snapshot() raised {0}'.format(_describe_exc(exc)), details
        if not isinstance(snapshot, dict):
            return 'FAIL', 'snapshot() returned {0}, expected dict'.format(
                type(snapshot).__name__), details

        escalated = None
        if snapshot.get('ok') is True:
            current_records = snapshot.get('records') if isinstance(snapshot.get('records'), list) else []
            has_command = any(
                isinstance(record, dict) and str(record.get('kind', '')).lower() == 'command'
                for record in current_records
            )
            if (not current_records or not has_command) and max(int(cfg.tail) * 4, 200) > cfg.tail:
                bigger = max(int(cfg.tail) * 4, 200)
                retry_kwargs = dict(kwargs)
                retry_kwargs['tail_lines'] = bigger
                try:
                    retried = _call_kwargs(
                        self.module.snapshot, retry_kwargs, cfg.timeout + 2.0, 'snapshot(retry)')
                except Exception:
                    retried = None
                retried_records = (
                    retried.get('records')
                    if isinstance(retried, dict) and isinstance(retried.get('records'), list)
                    else []
                )
                retried_has_command = any(
                    isinstance(record, dict) and str(record.get('kind', '')).lower() == 'command'
                    for record in retried_records
                )
                if (
                    isinstance(retried, dict)
                    and retried.get('ok') is True
                    and retried_records
                    and retried_has_command
                ):
                    snapshot = retried
                    escalated = bigger
                    details['escalated_tail'] = bigger
                    self.notes.append(
                        'requested tail {0} had no COMMAND record; re-read with {1} rows'.format(
                            cfg.tail, bigger)
                    )
        self.snapshot = snapshot

        problems = []
        if snapshot.get('ok') is not True:
            error_text = snapshot.get('error') or ''
            hint = ''
            if error_text and 'WinError 5' in str(error_text) and self.integrity_block:
                hint = ' [environment: {0}]'.format(self.integrity_block)
            problems.append(
                'ok is {0!r}{1}{2}'.format(
                    snapshot.get('ok'),
                    ' ({0})'.format(_clip(error_text, 160)) if error_text else '',
                    hint,
                )
            )
        rows = snapshot.get('rows_read')
        if not (isinstance(rows, int) and not isinstance(rows, bool) and rows > 0):
            problems.append('rows_read={0!r} is not a positive int'.format(rows))
        records = snapshot.get('records')
        if not isinstance(records, list):
            problems.append('records is {0}, expected list'.format(type(records).__name__))
            records = []
        elif not records:
            problems.append(
                'records is empty (no console record in {0} row(s); retry with --tail 200)'.format(
                    rows if isinstance(rows, int) else '?')
            )
        record_keys = set()
        kinds = {}
        bad = []
        for index, record in enumerate(records):
            if not isinstance(record, dict):
                bad.append('#{0} is {1}, not dict'.format(index, type(record).__name__))
                continue
            record_keys.update(record.keys())
            for key in RECORD_REQUIRED_KEYS:
                if key not in record:
                    bad.append('#{0} missing key {1!r}'.format(index, key))
            kind = record.get('kind')
            normalized = kind.lower() if isinstance(kind, str) else ''
            if normalized not in CONSOLE_KINDS:
                bad.append(
                    '#{0} kind={1!r} is not one of {2}'.format(
                        index, kind, '|'.join(CONSOLE_KINDS)))
            else:
                kinds[normalized] = kinds.get(normalized, 0) + 1
            raw = record.get('raw')
            if not isinstance(raw, str) or not raw.strip():
                bad.append('#{0} raw is not a non-empty str'.format(index))
            elif normalized in BANNER_KINDS and not BANNER_START_RE.match(raw):
                bad.append('#{0} raw does not start with a console banner'.format(index))
            if record.get('ok') is not None:
                bad.append(
                    '#{0} ok={1!r} must be None for console records'.format(index, record.get('ok')))
            if not isinstance(record.get('has_error'), bool):
                bad.append('#{0} has_error={1!r} is not bool'.format(index, record.get('has_error')))
            error_lines = record.get('error_lines')
            if not isinstance(error_lines, list) or any(not isinstance(item, str) for item in error_lines):
                bad.append('#{0} error_lines is not a list of str'.format(index))
            status = record.get('status')
            if normalized == 'command':
                if not (isinstance(status, int) and not isinstance(status, bool)):
                    bad.append('#{0} COMMAND status={1!r} is not int'.format(index, status))
            elif status is not None and not (isinstance(status, int) and not isinstance(status, bool)):
                bad.append('#{0} status={1!r} is neither int nor None'.format(index, status))
            if len(bad) >= 12:
                break
        problems.extend(bad)
        details.update({
            'snapshot': _payload_summary(snapshot),
            'rows_read': rows,
            'record_count': len(records),
            'record_kinds': kinds,
            'record_keys': sorted(record_keys),
            'tail_used': escalated or cfg.tail,
            'sample_raw': [
                _clip(record.get('raw', ''), 200)
                for record in records[:2]
                if isinstance(record, dict)
            ],
            'problems': problems[:10],
        })
        if problems:
            return 'FAIL', 'snapshot() contract violation: {0}'.format('; '.join(problems[:3])), details
        return (
            'PASS',
            'rows_read={0}, records={1} ({2}), keys={3}'.format(
                rows, len(records),
                ', '.join('{0}={1}'.format(key, value) for key, value in sorted(kinds.items())),
                ','.join(sorted(record_keys))),
            details,
        )

    # ------------------------------------------------------------------ #
    # Check 4: record reassembly, payloads, timestamps, content constants
    # ------------------------------------------------------------------ #
    def check_records(self):
        reason = self._require_module()
        if reason:
            return self._skip(reason, True)
        if not isinstance(self.snapshot, dict):
            return self._skip('no snapshot available (see check 3)', True)
        records = self.snapshot.get('records')
        if not isinstance(records, list) or not records:
            return self._skip('snapshot has no records to inspect (see check 3)', True)

        problems = []
        banner_records = 0
        output_records = 0
        command_records = 0
        diagnostic_records = 0
        payload_ok = 0
        timestamps_ok = 0
        timestamps_missing = 0
        timestamp_values = []
        command_raws = []
        for index, record in enumerate(records):
            if not isinstance(record, dict):
                problems.append('#{0} is not a dict'.format(index))
                continue
            kind = record.get('kind')
            normalized = kind.lower() if isinstance(kind, str) else ''
            raw = record.get('raw')
            if not isinstance(raw, str):
                problems.append('#{0} raw is not str'.format(index))
                continue
            if normalized == 'output':
                output_records += 1
                if not raw.strip():
                    problems.append('#{0} output record raw is empty'.format(index))
                if BANNER_START_RE.match(raw):
                    problems.append('#{0} output record starts with a banner (misclassified)'.format(index))
                continue
            if normalized not in BANNER_KINDS:
                problems.append('#{0} unknown kind {1!r}'.format(index, kind))
                continue
            banner_records += 1
            if not BANNER_START_RE.match(raw):
                problems.append(
                    '#{0} raw does not start at a console banner (continuation?): {1}'.format(
                        index, _clip(raw, 100)))
            lines = raw.splitlines()
            payload = '\n'.join(lines[1:]).strip() if len(lines) > 1 else ''
            if len(lines) < 2 or not payload:
                problems.append(
                    '#{0} record ends without a payload line after its banner'.format(index))
            else:
                payload_ok += 1
            if normalized == 'command':
                command_records += 1
                command_raws.append(raw)
                suffix = COMMAND_STATUS_END_RE.search(raw.rstrip())
                if not suffix:
                    problems.append(
                        '#{0} COMMAND raw does not end with "(<status>)": {1}'.format(
                            index, _clip(raw[-90:], 120)))
                else:
                    numeric_value = int(suffix.group(1))
                    status = record.get('status')
                    if (
                        isinstance(status, int)
                        and not isinstance(status, bool)
                        and numeric_value != status
                    ):
                        problems.append(
                            '#{0} raw ends with ({1}) but status is {2!r}'.format(
                                index, numeric_value, status))
            elif normalized in ('error', 'internal'):
                diagnostic_records += 1
                if record.get('has_error') is not True:
                    problems.append(
                        '#{0} {1} record has has_error={2!r} (must be True)'.format(
                            index, normalized, record.get('has_error')))
            timestamp = record.get('timestamp')
            if not isinstance(timestamp, str) or not TS_FORMAT_RE.match(timestamp.strip()):
                found = TS_FIND_RE.search(raw)
                timestamp = found.group(1) if found else None
            if timestamp is None:
                timestamps_missing += 1
                problems.append('#{0} has no DDMonYYYY.HHMMSS.mmm timestamp'.format(index))
            elif _parse_console_timestamp(timestamp) is None:
                problems.append(
                    '#{0} timestamp {1!r} is not a valid DDMonYYYY.HHMMSS.mmm value'.format(
                        index, _clip(timestamp, 40)))
            else:
                timestamps_ok += 1
                timestamp_values.append(timestamp.strip())
            if len(problems) >= 14:
                break

        constants_ok = False
        if not command_records:
            problems.append(
                'snapshot has no COMMAND record (tail starts inside output? retry --tail 200)')
        else:
            constants_ok = any(
                GFX_RE.search(raw) and '03.05(' in raw and 'Windows' in raw
                for raw in command_raws
            )
            if not constants_ok:
                problems.append(
                    'no COMMAND record contains the console constants '
                    '(GFX <pid>, 03.05(, Windows)')

        details = {
            'record_count': len(records),
            'banner_records': banner_records,
            'output_records': output_records,
            'command_records': command_records,
            'error_internal_records': diagnostic_records,
            'payloads_ok': payload_ok,
            'timestamps_ok': timestamps_ok,
            'timestamps_missing': timestamps_missing,
            'first_timestamp': timestamp_values[0] if timestamp_values else None,
            'last_timestamp': timestamp_values[-1] if timestamp_values else None,
            'constants_ok': constants_ok,
            'output_kind_exempt_from_banner_rule': True,
            'problems': problems[:14],
        }
        if problems:
            return 'FAIL', 'record reassembly/timestamp violation: {0}'.format(
                '; '.join(problems[:3])), details
        return (
            'PASS',
            '{0} banner record(s) ({1} COMMAND, {2} ERROR/INTERNAL), {3} output; '
            'payloads and {4} timestamps valid'.format(
                banner_records, command_records, diagnostic_records, output_records,
                timestamps_ok),
            details,
        )

    # ------------------------------------------------------------------ #
    # Check 5: error catalog
    # ------------------------------------------------------------------ #
    def check_catalog(self):
        cfg = self.cfg
        reason = self._require_module()
        if reason:
            return self._skip(reason, True)
        installation = self.installation_path
        details = {
            'installation_path': str(installation),
            'installation_source': self.installation_source,
        }
        if not installation.is_dir():
            return (
                'FAIL',
                'installation path does not exist: {0} (pass --installation-path)'.format(installation),
                details,
            )
        try:
            catalog = _call(
                self.module.load_error_catalog,
                (str(installation),),
                {},
                cfg.timeout,
                'load_error_catalog()',
            )
        except Exception as exc:
            details['error'] = _describe_exc(exc)
            return 'FAIL', 'load_error_catalog() raised {0}'.format(_describe_exc(exc)), details

        problems = []
        if not isinstance(catalog, dict):
            return 'FAIL', 'load_error_catalog() returned {0}, expected dict'.format(
                type(catalog).__name__), details
        if not catalog:
            problems.append('catalog is empty')
        bad_keys = [key for key in catalog if type(key) is not int]
        if bad_keys:
            problems.append(
                'catalog has {0} non-int key(s), e.g. {1!r}'.format(len(bad_keys), _clip(bad_keys[0], 40)))
        non_string_values = [
            key for key, value in catalog.items() if not isinstance(value, str)
        ]
        if non_string_values:
            problems.append(
                'catalog has {0} non-string value(s), e.g. {1!r}'.format(
                    len(non_string_values), _clip(non_string_values[0], 40)))
        empty_values = [
            key for key, value in catalog.items()
            if isinstance(value, str) and not value.strip()
        ]
        details['catalog_size'] = len(catalog)
        details['sample_codes'] = sorted(catalog.keys())[:5]
        details['non_string_value_count'] = len(non_string_values)
        details['empty_value_count'] = len(empty_values)
        details['problems'] = problems[:5]
        if empty_values:
            self.notes.append(
                'catalog has {0} empty description(s), e.g. code {1}'.format(
                    len(empty_values), empty_values[0]))
        if problems:
            return 'FAIL', 'error catalog shape: {0}'.format('; '.join(problems[:3])), details

        try:
            text_zero = _call(self.module.describe_status, (catalog, 0), {}, cfg.timeout, 'describe_status(catalog, 0)')
        except Exception as exc:
            details['error'] = _describe_exc(exc)
            return 'FAIL', 'describe_status(catalog, 0) raised {0}'.format(_describe_exc(exc)), details
        text_zero_repr = _clip(text_zero, 160)
        details['describe_status_0'] = text_zero_repr
        if not isinstance(text_zero, str) or not text_zero.strip():
            return 'FAIL', 'describe_status(catalog, 0) returned {0!r}'.format(text_zero), details
        if UNKNOWN_RE.search(text_zero) and not SUCCESS_RE.search(text_zero):
            return 'FAIL', 'describe_status(catalog, 0) looks unknown: {0!r}'.format(text_zero_repr), details
        if not (SUCCESS_RE.search(text_zero) or re.search(r'(?<![\d-])0(?![\d])', text_zero)):
            return (
                'FAIL',
                'describe_status(catalog, 0) is not a sensible success text: {0!r}'.format(text_zero_repr),
                details,
            )

        probe = 987654321
        while probe in catalog:
            probe += 1
        details['unknown_status'] = probe
        try:
            text_unknown = _call(
                self.module.describe_status, (catalog, probe), {}, cfg.timeout,
                'describe_status(catalog, {0})'.format(probe))
        except Exception as exc:
            details['error'] = _describe_exc(exc)
            return (
                'FAIL',
                'describe_status() raised for unknown status {0}: {1}'.format(probe, _describe_exc(exc)),
                details,
            )
        text_unknown_repr = _clip(text_unknown, 160)
        details['describe_status_unknown'] = text_unknown_repr
        if not isinstance(text_unknown, str) or not text_unknown.strip():
            return 'FAIL', 'describe_status() returned {0!r} for unknown status'.format(text_unknown), details
        if not UNKNOWN_RE.search(text_unknown):
            return (
                'FAIL',
                'unknown status {0} -> {1!r} (expected explicit unknown/not-found text)'.format(
                    probe, text_unknown_repr),
                details,
            )
        if text_unknown.strip() == text_zero.strip():
            return 'FAIL', 'unknown status returns the same text as status 0', details

        # Console echo values are not Genesis return codes: -1 must be described
        # as "not a return code / unknown", never as a plain failure.
        console_probe = -1
        try:
            text_console = _call(
                self.module.describe_status, (catalog, console_probe), {}, cfg.timeout,
                'describe_status(catalog, {0})'.format(console_probe))
        except Exception as exc:
            details['error'] = _describe_exc(exc)
            return (
                'FAIL',
                'describe_status() raised for console-domain value {0}: {1}'.format(
                    console_probe, _describe_exc(exc)),
                details,
            )
        text_console_repr = _clip(text_console, 160)
        details['console_status_probe'] = console_probe
        details['describe_status_console'] = text_console_repr
        if not isinstance(text_console, str) or not text_console.strip():
            return 'FAIL', 'describe_status() returned {0!r} for console-domain value -1'.format(
                text_console), details
        if not CONSOLE_STATUS_RE.search(text_console):
            return (
                'FAIL',
                'console-domain value -1 -> {0!r} (expected explicit '
                '"not a return code / unknown" text)'.format(text_console_repr),
                details,
            )
        if text_console.strip() == text_zero.strip():
            return 'FAIL', 'console-domain value -1 reuses the status-0 success text', details
        if len(catalog) < 1000:
            self.notes.append(
                'error catalog has {0} entries; a full Genesis 10.05 catalog has thousands'.format(
                    len(catalog)))
        return (
            'PASS',
            'catalog {0} codes; 0 -> {1!r}; {2} -> unknown; -1 -> not-a-return-code'.format(
                len(catalog), text_zero_repr, probe),
            details,
        )

    # ------------------------------------------------------------------ #
    # Check 6: monitor lifecycle
    # ------------------------------------------------------------------ #
    def check_monitor(self):
        cfg = self.cfg
        if cfg.skip_monitor:
            return self._skip('skipped by --skip-monitor')
        reason = self._require_module()
        if reason:
            return self._skip(reason, True)
        if not self.console_live or self.target_pid is None:
            return self._skip('no live Genesis console to monitor (see check 2)', True)

        self.monitor_attempted = True
        self._capture_baselines()

        details = {'pid': self.target_pid, 'poll_ms': cfg.poll_ms, 'tail_lines': cfg.tail}
        started = False
        stopped = False
        problems = []
        try:
            started_at = time.perf_counter()
            start_payload = _call(
                self.module.start_monitor, (),
                {'pid': self.target_pid, 'poll_ms': cfg.poll_ms, 'tail_lines': cfg.tail},
                cfg.timeout, 'start_monitor()')
            started = True
            details['start'] = _payload_summary(start_payload)
            if not isinstance(start_payload, dict):
                return 'FAIL', 'start_monitor() returned {0}, expected dict'.format(
                    type(start_payload).__name__), details
            if 'ok' in start_payload and start_payload.get('ok') is not True:
                return 'FAIL', 'start_monitor() failed: {0}{1}'.format(
                    _clip(str(start_payload.get('error') or start_payload), 180),
                    ' [environment: {0}]'.format(self.integrity_block) if self.integrity_block else '',
                ), details

            status_payload = _call(self.module.monitor_status, (), {}, cfg.timeout, 'monitor_status()')
            details['status_after_start'] = _payload_summary(status_payload)
            try:
                running, running_key = _running_flag(status_payload)
                details['running_flag_key'] = running_key
            except ValueError as exc:
                problems.append(str(exc))
                running = None
            if running is not True and not problems:
                problems.append('monitor_status() does not show running after start_monitor()')

            sleep_s = min(max(cfg.poll_ms * 3.0 / 1000.0, 0.3), 5.0)
            details['sleep_s'] = round(sleep_s, 3)
            if running is True:
                time.sleep(sleep_s)
                events_payload = _call(
                    self.module.events, (), {'limit': 20}, cfg.timeout, 'events()')
                details['events'] = _payload_summary(events_payload)
                if not isinstance(events_payload, dict):
                    problems.append('events() returned {0}, expected dict'.format(
                        type(events_payload).__name__))
                else:
                    records = events_payload.get('records')
                    if not isinstance(records, list):
                        records = events_payload.get('events')
                    if not isinstance(records, list):
                        problems.append(
                            'events() has no list under "records" (keys: {0})'.format(
                                ', '.join(sorted(events_payload.keys()))))
                        records = []
                    event_seqs = [
                        item['seq'] for item in records
                        if isinstance(item, dict)
                        and isinstance(item.get('seq'), int)
                        and not isinstance(item.get('seq'), bool)
                    ]
                    if len(event_seqs) != len(records):
                        problems.append(
                            '{0}/{1} event record(s) lack an integer seq'.format(
                                len(records) - len(event_seqs), len(records)))
                    if len(event_seqs) > 1 and any(
                        event_seqs[i + 1] < event_seqs[i] for i in range(len(event_seqs) - 1)
                    ):
                        problems.append('event seq is not monotonic: {0}'.format(event_seqs[:10]))
                    top_seq = events_payload.get('last_seq', events_payload.get('seq'))
                    if event_seqs:
                        details['seq_source'] = 'records'
                        details['seq_first'] = event_seqs[0]
                        details['seq_last'] = event_seqs[-1]
                    elif isinstance(top_seq, int) and not isinstance(top_seq, bool):
                        details['seq_source'] = 'top-level'
                        details['seq_last'] = top_seq
                    else:
                        problems.append('events() exposes no seq value')
                    details['event_count'] = len(records)

            stop_payload = _call(self.module.stop_monitor, (), {}, cfg.timeout, 'stop_monitor()')
            stopped = True
            details['stop'] = _payload_summary(stop_payload)
            if isinstance(stop_payload, dict) and stop_payload.get('ok') is False:
                problems.append('stop_monitor() reported failure')
            status_after = _call(
                self.module.monitor_status, (), {}, cfg.timeout, 'monitor_status() after stop')
            details['status_after_stop'] = _payload_summary(status_after)
            try:
                running_after, _key = _running_flag(status_after)
                details['running_after_stop'] = running_after
                if running_after is not False:
                    problems.append('monitor_status() still reports running after stop_monitor()')
            except ValueError as exc:
                problems.append(str(exc))

            elapsed = time.perf_counter() - started_at
            details['monitor_cycle_s'] = round(elapsed, 3)
            details['problems'] = problems[:8]
            if elapsed >= MONITOR_BUDGET_S:
                problems.append(
                    'monitor cycle took {0:.1f}s (budget {1:g}s)'.format(elapsed, MONITOR_BUDGET_S))
            if problems:
                return 'FAIL', '; '.join(problems[:3]), details
            return (
                'PASS',
                'start/status/events/stop/status clean in {0:.2f}s ({1} event(s))'.format(
                    elapsed, details.get('event_count', 0)),
                details,
            )
        finally:
            if started and not stopped:
                try:
                    _call(self.module.stop_monitor, (), {}, min(cfg.timeout, 5.0), 'stop_monitor() cleanup')
                except Exception as exc:
                    details['cleanup_error'] = _describe_exc(exc)

    # ------------------------------------------------------------------ #
    # Check 7: only_failures filter
    # ------------------------------------------------------------------ #
    def check_only_failures(self):
        cfg = self.cfg
        if cfg.skip_monitor:
            return self._skip('skipped by --skip-monitor')
        reason = self._require_module()
        if reason:
            return self._skip(reason, True)
        if not self.console_live or self.target_pid is None:
            return self._skip('no live Genesis console for the only_failures check (see check 2)', True)

        self.monitor_attempted = True
        self._capture_baselines()

        details = {'pid': self.target_pid, 'events_limit': 200, 'sleep_s': None}
        started = False
        stopped = False
        problems = []
        try:
            start_payload = _call(
                self.module.start_monitor, (),
                {'pid': self.target_pid, 'poll_ms': cfg.poll_ms, 'tail_lines': cfg.tail},
                cfg.timeout, 'start_monitor() [filter]')
            started = True
            details['start'] = _payload_summary(start_payload)
            if not isinstance(start_payload, dict):
                return 'FAIL', 'start_monitor() returned {0}, expected dict'.format(
                    type(start_payload).__name__), details
            if 'ok' in start_payload and start_payload.get('ok') is not True:
                return 'FAIL', 'start_monitor() failed: {0}{1}'.format(
                    _clip(str(start_payload.get('error') or start_payload), 160),
                    ' [environment: {0}]'.format(self.integrity_block) if self.integrity_block else '',
                ), details

            sleep_s = min(max(cfg.poll_ms * 2.0 / 1000.0, 0.3), 3.0)
            details['sleep_s'] = round(sleep_s, 3)
            time.sleep(sleep_s)
            all_payload = _call(
                self.module.events, (), {'limit': 200}, cfg.timeout,
                'events(only_failures=False)')
            fail_payload = _call(
                self.module.events, (), {'limit': 200, 'only_failures': True}, cfg.timeout,
                'events(only_failures=True)')
            details['all'] = _payload_summary(all_payload)
            details['failures'] = _payload_summary(fail_payload)
            all_records, all_error = _event_records(all_payload, 'events()')
            fail_records, fail_error = _event_records(
                fail_payload, 'events(only_failures=True)')
            if all_error:
                problems.append(all_error)
            if fail_error:
                problems.append(fail_error)
            all_records = all_records or []
            fail_records = fail_records or []

            for index, record in enumerate(all_records):
                if not isinstance(record, dict) or not isinstance(record.get('has_error'), bool):
                    problems.append(
                        'unfiltered event #{0} has no boolean has_error'.format(index))
                    break
            for index, record in enumerate(fail_records):
                if not isinstance(record, dict):
                    problems.append('filtered event #{0} is not a dict'.format(index))
                    break
                if record.get('has_error') is not True:
                    problems.append(
                        'only_failures=True admitted a record with has_error={0!r}'.format(
                            record.get('has_error')))
                    break

            expected_failures = [
                record for record in all_records
                if isinstance(record, dict) and record.get('has_error') is True
            ]
            filtered_keys = set()
            for record in fail_records:
                if isinstance(record, dict):
                    filtered_keys.add(record.get('seq', record.get('raw')))
            omitted = 0
            for record in expected_failures:
                if record.get('seq', record.get('raw')) not in filtered_keys:
                    omitted += 1
            if omitted:
                problems.append(
                    'only_failures=True omitted {0} record(s) with has_error=True'.format(omitted))
            if not expected_failures and fail_records:
                problems.append(
                    'only_failures=True returned {0} record(s) while the unfiltered '
                    'events report has none with has_error=True'.format(len(fail_records)))
            details['event_count'] = len(all_records)
            details['expected_failures'] = len(expected_failures)
            details['filtered_count'] = len(fail_records)

            stop_payload = _call(
                self.module.stop_monitor, (), {}, cfg.timeout, 'stop_monitor() [filter]')
            stopped = True
            details['stop'] = _payload_summary(stop_payload)
            if isinstance(stop_payload, dict) and stop_payload.get('ok') is False:
                problems.append('stop_monitor() reported failure during the filter check')
            details['problems'] = problems[:8]
            if problems:
                return 'FAIL', '; '.join(problems[:3]), details
            if not all_records:
                return (
                    'PASS',
                    'no monitor events in {0:.1f}s: filter vacuously excludes all records'.format(sleep_s),
                    details,
                )
            return (
                'PASS',
                '{0} event(s), {1} with has_error=True, {2} admitted by only_failures'.format(
                    len(all_records), len(expected_failures), len(fail_records)),
                details,
            )
        finally:
            if started and not stopped:
                try:
                    _call(self.module.stop_monitor, (), {}, min(cfg.timeout, 5.0),
                          'stop_monitor() cleanup [filter]')
                except Exception as exc:
                    details['cleanup_error'] = _describe_exc(exc)

    # ------------------------------------------------------------------ #
    # Check 8: leakage
    # ------------------------------------------------------------------ #
    def check_leakage(self):
        cfg = self.cfg
        if cfg.skip_monitor:
            return self._skip('skipped by --skip-monitor')
        if not self.monitor_attempted:
            return self._skip('monitor lifecycle was not attempted (see check 6)', True)

        problems = []
        details = {'child_method': self.child_method}
        if self.module is not None:
            try:
                status_payload = _call(
                    self.module.monitor_status, (), {}, min(cfg.timeout, 5.0), 'monitor_status()')
                details['monitor_status'] = _payload_summary(status_payload)
                try:
                    running, _key = _running_flag(status_payload)
                    details['running_after_stop'] = running
                    if running:
                        problems.append('monitor_status() still reports running after stop_monitor()')
                except ValueError as exc:
                    details['monitor_status_error'] = str(exc)
            except Exception as exc:
                details['monitor_status_error'] = _describe_exc(exc)

        if self.psutil is not None:
            if self.child_before_monitor is None:
                problems.append(
                    'could not enumerate child python processes before the monitor started')
            before = set(self.child_before_monitor or ())
            details['child_pids_before'] = sorted(before)

            def leftover_children():
                current = _child_python_pids(self.psutil)
                if current is None:
                    return None
                return set(current) - before

            leftover = _wait_until(leftover_children, 2.5)
            if leftover is None:
                problems.append('could not enumerate child python processes after stop_monitor()')
                leftover = set()
            details['child_pids_leftover'] = sorted(leftover)
            if leftover:
                problems.append('child python process(es) still alive: {0}'.format(sorted(leftover)))
        else:
            before = self.python_before_monitor
            if before is None:
                problems.append('tasklist could not enumerate python.exe; process leakage unverified')
            else:
                def leftover_python():
                    return _all_python_pids() - set(before) - {os.getpid()}

                leftover = _wait_until(leftover_python, 2.5)
                details['python_pids_before'] = sorted(before)
                details['python_pids_leftover'] = sorted(leftover)
                if leftover:
                    problems.append(
                        'new python.exe pid(s) appeared since monitor start: {0} '
                        '(ownership unproven without psutil)'.format(sorted(leftover)))

        thread_before = set(self.thread_before_monitor)

        def leftover_threads():
            current = _thread_map()
            return {
                ident: name for ident, name in current.items()
                if ident not in thread_before and name != CALL_THREAD_NAME
            }

        threads = _wait_until(leftover_threads, 2.0)
        details['threads_before'] = sorted(
            set(self.thread_before_monitor.values())) if self.thread_before_monitor else []
        details['threads_leftover'] = sorted(threads.values())
        if threads:
            problems.append('thread(s) still alive after stop: {0}'.format(sorted(threads.values())))
        details['problems'] = problems[:8]
        if problems:
            return 'FAIL', '; '.join(problems[:3]), details
        return (
            'PASS',
            'no leaked child python processes ({0}) and no lingering monitor threads'.format(
                self.child_method),
            details,
        )

    # ------------------------------------------------------------------ #
    # Check 9: server tools
    # ------------------------------------------------------------------ #
    def check_server_tools(self):
        cfg = self.cfg
        if not cfg.via_server:
            return self._skip('not requested (pass --via-server)')

        package_entry = str(PKG_DIR)
        if package_entry not in sys.path:
            sys.path.insert(0, package_entry)
        details = {'package_dir': package_entry}
        threads_before = _thread_map()
        if self.psutil is not None:
            children_before = _child_python_pids(self.psutil)
        else:
            children_before = _all_python_pids()
        try:
            server = _call(
                importlib.import_module, ('server',), {}, cfg.timeout + 10.0, 'import server')
        except Exception as exc:
            details['error'] = _describe_exc(exc)
            return (
                'FAIL',
                'cannot import server from {0}: {1} (run with .venv\\Scripts\\python.exe)'.format(
                    package_entry, _describe_exc(exc)),
                details,
            )
        details['server_file'] = getattr(server, '__file__', None)

        # -- import side effects (stdio safety) ---------------------------- #
        threads_after = _thread_map()
        if self.psutil is not None:
            children_after = _child_python_pids(self.psutil)
        else:
            children_after = _all_python_pids()
        new_threads = sorted(
            name for ident, name in threads_after.items()
            if ident not in threads_before and name != CALL_THREAD_NAME
        )
        new_children = sorted(set(children_after or ()) - set(children_before or ()))
        try:
            history_length = len(getattr(server, '_command_history'))
        except Exception:
            history_length = None
        side_effects = {
            'new_threads': new_threads,
            'new_child_pids': new_children,
            'server_root': getattr(server, '_root', '<missing>'),
            'demand_active': getattr(server, '_demand_active', '<missing>'),
            'command_history_length': history_length,
        }
        details['import_side_effects'] = side_effects

        problems = []
        root_value = side_effects['server_root']
        if root_value not in (None, '<missing>'):
            problems.append('server._root is set after import (unexpected Genesis connection)')
        if side_effects['demand_active'] is True:
            problems.append('server._demand_active is True after import')
        if history_length not in (0, None):
            problems.append('server._command_history is non-empty after import')
        if new_threads:
            problems.append('importing server left thread(s): {0}'.format(new_threads))
        if new_children:
            problems.append('importing server spawned process(es): {0}'.format(new_children))

        # -- tool inventory ----------------------------------------------- #
        registry, registry_source, registry_error = _mcp_tool_names(server)
        details['registry_source'] = registry_source
        details['tool_count'] = len(registry) if registry is not None else None
        details['expected_tool_count'] = EXPECTED_SERVER_TOOL_COUNT
        missing_module = [
            name for name in NEW_TOOL_NAMES if not callable(getattr(server, name, None))
        ]
        missing_registry = (
            sorted(set(NEW_TOOL_NAMES) - registry) if registry is not None else None
        )
        details['missing_module_callables'] = missing_module
        details['missing_from_registry'] = missing_registry
        details['registry_error'] = registry_error
        if missing_module:
            problems.append('server module lacks callable(s): {0}'.format(', '.join(missing_module)))
        if registry is None:
            problems.append('could not inspect server.mcp tool registry: {0}'.format(registry_error))
        else:
            if missing_registry:
                problems.append('server.mcp does not register: {0}'.format(', '.join(missing_registry)))
            if len(registry) != EXPECTED_SERVER_TOOL_COUNT:
                problems.append(
                    'server.mcp registers {0} tools, expected {1}'.format(
                        len(registry), EXPECTED_SERVER_TOOL_COUNT))

        # -- read-only calls with defaults -------------------------------- #
        call_names = list(READ_ONLY_TOOL_CALLS)
        not_called = ['start_genesis_console_monitor', 'stop_genesis_console_monitor']
        if not self.console_live:
            call_names.remove('read_genesis_console')
            details['skipped_calls'] = ['read_genesis_console (no live console)']
        calls = {}
        for name in call_names:
            function = getattr(server, name, None)
            if not callable(function):
                calls[name] = {'status': 'missing'}
                continue
            try:
                value = _call(function, (), {}, cfg.timeout, '{0}()'.format(name))
            except Exception as exc:
                calls[name] = {'status': 'error', 'error': _describe_exc(exc)}
                problems.append('{0}() raised {1}'.format(name, _describe_exc(exc)))
                continue
            entry = {'status': 'ok', 'returned_type': type(value).__name__}
            if isinstance(value, dict):
                if 'ok' in value:
                    entry['ok'] = value.get('ok')
                    if value.get('ok') is False:
                        entry['status'] = 'failed'
                        entry['error'] = _clip(str(value.get('error') or ''), 160)
                        problems.append('{0}() returned ok=False'.format(name))
                entry['keys'] = sorted(value.keys())[:12]
            elif isinstance(value, list):
                entry['length'] = len(value)
            elif value is None:
                entry['status'] = 'failed'
                problems.append('{0}() returned None'.format(name))
            calls[name] = entry
        details['calls'] = calls
        details['not_called'] = not_called
        details['forbidden_tools_never_called'] = [
            'end_genesis_demand', 'disconnect_genesis', 'run_genesis_com', 'run_genesis_aux',
        ]
        details['problems'] = problems[:8]
        if problems:
            return 'FAIL', '; '.join(problems[:3]), details
        return (
            'PASS',
            '{0} tools registered (expected {1}); 7/7 console tools present; '
            '{2} read-only call(s) ok; import side-effect free'.format(
                len(registry), EXPECTED_SERVER_TOOL_COUNT,
                sum(1 for entry in calls.values() if entry.get('status') == 'ok')),
            details,
        )


def _mcp_tool_names(server_module):
    """Return (set of registered tool names or None, source, error)."""
    mcp = getattr(server_module, 'mcp', None)
    if mcp is None:
        return None, 'missing server.mcp', 'server has no mcp attribute'
    manager = getattr(mcp, '_tool_manager', None)
    tools = getattr(manager, '_tools', None)
    if isinstance(tools, dict):
        return set(tools.keys()), 'mcp._tool_manager._tools', None
    last_error = None
    for owner, label in ((manager, 'tool_manager.list_tools'), (mcp, 'mcp.list_tools')):
        if owner is None:
            continue
        function = getattr(owner, 'list_tools', None)
        if not callable(function):
            continue
        try:
            async def _collect(function=function):
                value = function()
                if inspect.isawaitable(value):
                    value = await value
                return value

            data = _call(lambda: asyncio.run(_collect()), (), {}, 20.0, label)
        except Exception as exc:
            last_error = _describe_exc(exc)
            continue
        names = set()
        for item in data or []:
            name = getattr(item, 'name', None)
            if name is None and isinstance(item, dict):
                name = item.get('name')
            if isinstance(name, str):
                names.add(name)
        if names:
            return names, label, None
    return None, 'unavailable', last_error or 'tool registry not inspectable'


# --------------------------------------------------------------------------- #
# Entry point
# --------------------------------------------------------------------------- #
def main(argv=None):
    cfg = _parse_args(argv)
    runner = Runner(cfg)
    return runner.run()


def _configure_streams():
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors='replace')
        except Exception:
            pass


if __name__ == '__main__':
    _configure_streams()
    _exit_code = 3
    try:
        _exit_code = main()
    except SystemExit:
        raise
    except BaseException as exc:  # noqa: BLE001 - last-resort: no traceback spam
        try:
            print('HARNESS ERROR: {0}'.format(_describe_exc(exc)), file=sys.stderr)
        except Exception:
            pass
        _exit_code = 3
    try:
        sys.stdout.flush()
        sys.stderr.flush()
    except Exception:
        pass
    # Hard exit guarantees a hung module thread cannot keep the interpreter alive.
    os._exit(int(_exit_code))
