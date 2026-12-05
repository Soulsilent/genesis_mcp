#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Genesis console tail engine (read-only).

Reads the Windows console screen buffer of the Genesis ``get.exe`` process and
turns the COM/AUX command-echo stream (``*******COMMAND ...`` records) into
structured JSON-able dicts.

Why a child process?
--------------------
A process can belong to only one console at a time.  ``FreeConsole`` +
``AttachConsole`` in an MCP server would hijack (or destroy) the server's stdio
handles, so **this module never attaches in the importing process**.  Every
attach happens in a short-lived child interpreter (``sys.executable``,
``CREATE_NO_WINDOW``, no inherited stdio).  Importing the module is inert: it
only defines constants and functions.

Measured console layout (live, Genesis 10.05, ``get.exe`` PID 15852, 2026-12-05)
-----------------------------------------------------------------------------
* Buffer ``dwSize`` = **120 x 9001 cells**, cursor ``(0, 9000)``, window
  ``(0, 8971, 119, 9000)``.  The buffer is full and scrolls (~20 rows/min), so
  row 0 is always mid-history and a tail window can start inside a record.
* A record is one write: **11 stars + marker + 80-char banner**, then **40 or 41
  spaces**, and the payload starts on the **next row at column 0/1**.  Nothing
  is ever positioned by column: a record begins at column 0, and text longer
  than the buffer width wraps at the last cell::

      ***********COMMAND    05Dec2026.104434.316 GFX 15852 1 03.05(187654)(05) Windows
       script_run,name=C:/Python/Python38/python.exe,...,env3=runmode=T (
      -1)

* Reading several rows with one ``ReadConsoleOutputCharacterW`` call is
  **wrong** when the buffer contains full-width (CJK/DBCS) characters: the
  console returns one WCHAR per wide character although it occupies two cells,
  so every following row boundary shifts by one character (this is what made a
  banner look like ``***********COMMA`` + ``ND   05Dec...`` in an earlier tool
  that chunked a multi-row read).  This module reads **one row per API call**,
  which is exact (~10 us per row) and keeps wide characters intact.
* The raw cell text of a row is kept verbatim (padding included) so that a wrap
  landing on a space does not lose it; a line is rstripped only when it closes.
* A row is "full" (wrapped) when its visible text occupies ``width`` cells,
  computed with East Asian width.  The one ambiguity is a wrapped row whose
  last cell is a space: it looks one cell short.  ``_row_continues`` resolves it
  from parser state - a row that wide is continued only while the open COMMAND
  echo has not printed its ``(<status>)`` yet.

Console attach needs a High-integrity process
---------------------------------------------
``AttachConsole`` fails with ``ERROR_ACCESS_DENIED`` when the caller runs at a
lower mandatory integrity level than the console owner.  Measured live: the
project venv interpreter (``uv`` redirector, both the launcher process and the
interpreter it spawns) runs at **Low** integrity on this host, while the
elevated ``get.exe`` console is **High**; every child inherits the parent's
level.  Under the venv the module therefore returns a clean
``{'ok': False, 'error': 'AttachConsole(...) failed (WinError 5)', 'hint': ...}``
instead of raising.  Running the same snapshot from ``C:\\Python\\Python38``
(High) works.  No AttachConsole is ever attempted in the importing process.

Record grammar
--------------
``***********COMMAND    DDMonYYYY.HHMMSS.mmm GFX <pid> 1 <ver>(<build>)(<x>) Windows <command text> (<status>)``

The leading marker is one of ``COMMAND``, ``WARNING``, ``ERROR`` or
``INTERNAL`` (all four were observed live); the banner is always 80 characters
and always starts at column 0, and each banner is followed by its payload on
the next row(s).  Record kinds:

* ``COMMAND`` -- a COM/AUX command echo; only these carry the trailing
  ``(<status>)`` number.
* ``WARNING`` / ``ERROR`` / ``INTERNAL`` -- diagnostic banners with a message
  line (``INTERNAL`` carries things like ``Bad syntax in Command=...``).

**The ``(<status>)`` number is NOT a Genesis return code.** Live measurement
(3,498 echoes) found only ten distinct values -- ``-1, 22, 25, 26, 27, 28, 29,
30, 31, 32`` -- and none of them is an ``ALL_ERRS`` code; commands that
certainly succeeded (``set_group,group=0``) echo ``-1`` while the transport
returned ``0``.  Therefore :func:`parse_records` records the raw integer in
``status``, always sets ``ok`` to ``None`` (unknown), and never looks the value
up in ``ALL_ERRS``.  Real failures show up on **separate console lines**
(``Status raised : module - ...``, ``ERROR``/``INTERNAL`` banners,
``Bad syntax in Command=...``); those lines are attached to the preceding
command record as ``error_lines`` and set ``has_error=True``.  ``has_error``
therefore means "Genesis printed a diagnostic after this echo", never "the
command failed" and never "the data was written".

Record schema (``parse_records`` -> list of dicts, in console order)
-------------------------------------------------------------------
``kind`` is ``'command'``, ``'output'``, ``'error'``, ``'warning'`` or
``'internal'``.  Every record carries every key::

    seq, kind, timestamp, pid, version, command, status, ok,
    error_description, has_error, error_lines, warning_lines,
    extra_lines, bare_lines, raw, source

* ``kind='command'``: ``timestamp`` / ``pid`` / ``version`` / ``command`` /
  ``status`` are filled; ``ok`` is always ``None``; ``error_lines`` holds the
  diagnostic lines (banner + message) printed after the command; ``has_error``
  is True when at least one such line was an ``ERROR``/``INTERNAL`` banner or
  an error-marked line (``Status raised :`` etc.); ``warning_lines`` holds
  ``WARNING`` banners and their message; ``extra_lines`` holds wrapped
  continuation fragments that had to be joined to complete the echo; ``raw`` is
  the whole record text (banner + payload, rows joined with ``'\\n'``).
* ``kind='output'``: the command keys are ``None``, ``bare_lines`` holds the
  line (returned values, ``read file - ...`` traces, or a tail window that
  starts inside older output), ``raw`` is the line.  Output is **never**
  fabricated into a command record.
* standalone ``'error'``/``'warning'``/``'internal'`` records: a diagnostic
  banner with no preceding command inside the window; ``error_lines`` /
  ``warning_lines`` hold the banner and message lines, ``has_error`` is True for
  error/internal (``bare_lines`` stays empty - use the typed list).
* ``error_description`` explains the console echo value (never a catalog
  lookup); :func:`analyze_records` adds the aggregate picture.
* ``seq`` is assigned by the producer: 0..n-1 for ``parse_records`` /
  ``snapshot`` (source ``'snapshot'``), monotonically increasing for the
  monitor (source ``'monitor'``).  Sequences from different sources are not
  comparable.

Public API
----------
``list_consoles()``, ``snapshot()``, ``monitor_status()``, ``start_monitor()``,
``events()``, ``stop_monitor()``, ``load_error_catalog()``,
``describe_status()``, ``analyze_records()``, ``parse_records()``.

CLI::

    python genesis_console.py --list
    python genesis_console.py --once --tail 40 [--pid P | --title PATTERN]
    python genesis_console.py --json --tail 40 [--pid P | --title PATTERN]

Safety: read-only.  No COM/AUX command is ever sent and nothing is written to
the console.  Console text is an observation, not proof of data effects.
"""

from __future__ import annotations

import argparse
import ctypes
import fnmatch
import json
import math
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
import unicodedata
from collections import deque

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------
GENERIC_READ = 0x80000000
GENERIC_WRITE = 0x40000000
FILE_SHARE_READ = 0x00000001
FILE_SHARE_WRITE = 0x00000002
OPEN_EXISTING = 3
CREATE_NO_WINDOW = 0x08000000
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
STILL_ACTIVE = 259
INVALID_HANDLES = (None, 0, -1, ctypes.c_void_p(-1).value)

WINDOW_ROWS = 400           # rows compared per poll by the sampler child
MIN_POLL_MS = 50
DEFAULT_POLL_MS = 300
MAX_TAIL_LINES = 2000
MAX_RECORDS = 1000          # bounded ring buffer of the monitor
MAX_RESTARTS = 5
START_TIMEOUT = 8.0
STOP_TIMEOUT = 5.0

#: ``***********<MARKER>    <stamp> GFX <pid> <n> <version> Windows``
HEADER_RE = re.compile(
    r'\*{3,}(?P<marker>COMMAND|WARNING|ERROR|INTERNAL)\s+'
    r'(?P<stamp>\d{2}[A-Za-z]{3}\d{4}\.\d{6}\.\d{3})\s+GFX\s+(?P<pid>\d+)'
    r'\s+(?P<flags>\d+)\s+(?P<version>\S+)\s+Windows')
#: ``<command text> (<status>)``
STATUS_RE = re.compile(r'^(?P<text>.*?)\s*\((?P<status>-?\d+)\)\s*$')
#: a status fragment that landed alone on the next physical row
STATUS_FRAGMENT_RE = re.compile(r'^\s*\(?\s*-?\d+\s*\)?\s*$')

#: Marker set of the diagnostic banners (never a command echo).
DIAGNOSTIC_MARKERS = ('WARNING', 'ERROR', 'INTERNAL')
#: Lines Genesis prints *after* a record when something went wrong.  Only
#: verified live patterns are listed; a plain word like "error" is not enough.
DIAGNOSTIC_RE = re.compile(
    r'^\s*(?:'
    r'Status raised\s*:'
    r'|Bad syntax\b'
    r'|Badly placed\b'
    r'|unable to open\b'
    r'|file/dir causing error\b'
    r'|WINDOWS\b.*\berror\b'
    r'|Error\s*:'
    r'|ERROR\b'
    r'|FATAL\b'
    r'|.*\bCommand not found\b'
    r"|.*\bcan't open file\b"
    r')', re.IGNORECASE)

CONSOLE_STATUS_NOTE = (
    'The parenthesised number after a console echo is NOT a Genesis return code: '
    'only -1 and 22..32 were ever observed, none is an ALL_ERRS code, and commands '
    'that demonstrably succeeded still echo -1.  It is recorded raw as "status" and '
    '"ok" stays null.')

WARNING_TEXT = ('Console text is not proof of data effects: it only echoes what '
                'Genesis printed. Confirm real effects with INFO/FEATURES read-back.')

_IS_WINDOWS = os.name == 'nt'
_SCRIPT = os.path.abspath(__file__)

# Test/verification counters (import-safety evidence; never used in logic).
_ATTACH_CALLS = 0
_CHILD_SPAWNS = 0

_kernel32 = None
_user32 = None
_win32_error = ''
_win32_lock = threading.Lock()


# ---------------------------------------------------------------------------
# Win32 layer
# ---------------------------------------------------------------------------
class COORD(ctypes.Structure):
    _fields_ = [('X', ctypes.c_short), ('Y', ctypes.c_short)]


class SMALL_RECT(ctypes.Structure):
    _fields_ = [('Left', ctypes.c_short), ('Top', ctypes.c_short),
                ('Right', ctypes.c_short), ('Bottom', ctypes.c_short)]


class CONSOLE_SCREEN_BUFFER_INFO(ctypes.Structure):
    _fields_ = [('dwSize', COORD),
                ('dwCursorPosition', COORD),
                ('wAttributes', ctypes.c_ushort),
                ('srWindow', SMALL_RECT),
                ('dwMaximumWindowSize', COORD)]


class ConsoleState(object):
    """An attached console plus its current geometry and cursor row."""

    __slots__ = ('handle', 'pid', 'width', 'height', 'cursor')

    def __init__(self, handle, pid):
        self.handle = handle
        self.pid = pid
        self.width = 0
        self.height = 0
        self.cursor = 0


def _load_win32():
    """Load kernel32/user32 once; return True on Windows.

    Importing this module must stay inert, so the DLLs are loaded lazily on the
    first Win32 call rather than at import time.
    """
    global _kernel32, _user32, _win32_error
    if _kernel32 is not None or _win32_error:
        return _kernel32 is not None
    if not _IS_WINDOWS:
        _win32_error = 'this module can only read Windows console buffers'
        return False
    with _win32_lock:
        if _kernel32 is not None or _win32_error:
            return _kernel32 is not None
        try:
            import ctypes.wintypes as wintypes

            kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)
            user32 = ctypes.WinDLL('user32', use_last_error=True)
            kernel32.FreeConsole.argtypes = []
            kernel32.FreeConsole.restype = wintypes.BOOL
            kernel32.AttachConsole.argtypes = [wintypes.DWORD]
            kernel32.AttachConsole.restype = wintypes.BOOL
            kernel32.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                                             ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD,
                                             ctypes.c_void_p]
            kernel32.CreateFileW.restype = wintypes.HANDLE
            kernel32.GetConsoleScreenBufferInfo.argtypes = [
                wintypes.HANDLE, ctypes.POINTER(CONSOLE_SCREEN_BUFFER_INFO)]
            kernel32.GetConsoleScreenBufferInfo.restype = wintypes.BOOL
            kernel32.ReadConsoleOutputCharacterW.argtypes = [
                wintypes.HANDLE, wintypes.LPWSTR, wintypes.DWORD, COORD,
                ctypes.POINTER(wintypes.DWORD)]
            kernel32.ReadConsoleOutputCharacterW.restype = wintypes.BOOL
            kernel32.GetConsoleTitleW.argtypes = [wintypes.LPWSTR, wintypes.DWORD]
            kernel32.GetConsoleTitleW.restype = wintypes.DWORD
            kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
            kernel32.CloseHandle.restype = wintypes.BOOL
            kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
            kernel32.OpenProcess.restype = wintypes.HANDLE
            kernel32.QueryFullProcessImageNameW.argtypes = [
                wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR,
                ctypes.POINTER(wintypes.DWORD)]
            kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL
            kernel32.GetExitCodeProcess.argtypes = [
                wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
            kernel32.GetExitCodeProcess.restype = wintypes.BOOL
            user32.EnumWindows.argtypes = [ctypes.WINFUNCTYPE(
                wintypes.BOOL, wintypes.HWND, wintypes.LPARAM), wintypes.LPARAM]
            user32.EnumWindows.restype = wintypes.BOOL
            user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
            user32.GetClassNameW.restype = ctypes.c_int
            user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
            user32.GetWindowTextW.restype = ctypes.c_int
            user32.IsWindowVisible.argtypes = [wintypes.HWND]
            user32.IsWindowVisible.restype = wintypes.BOOL
            user32.GetWindowThreadProcessId.argtypes = [
                wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
            user32.GetWindowThreadProcessId.restype = wintypes.DWORD
            _kernel32, _user32 = kernel32, user32
        except Exception as exc:                     # pragma: no cover - non-Windows
            _win32_error = 'Win32 console APIs are unavailable: %s' % exc
        return _kernel32 is not None


def _process_name(pid):
    """Return the image file name of *pid* or ``''``."""
    if not _load_win32() or not pid:
        return ''
    kernel32 = _kernel32
    handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
    if handle in INVALID_HANDLES:
        return ''
    try:
        buffer = ctypes.create_unicode_buffer(1024)
        size = ctypes.c_ulong(1024)
        if not kernel32.QueryFullProcessImageNameW(handle, 0, buffer, ctypes.byref(size)):
            return ''
        return os.path.basename(buffer.value)
    finally:
        kernel32.CloseHandle(handle)


def _process_alive(pid):
    """True when *pid* exists and is still running."""
    if not _load_win32() or not pid:
        return False
    kernel32 = _kernel32
    handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
    if handle in INVALID_HANDLES:
        return False
    try:
        code = ctypes.c_ulong(0)
        if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
            return False
        return code.value == STILL_ACTIVE
    finally:
        kernel32.CloseHandle(handle)


def _enum_console_windows():
    """Enumerate visible classic console windows as ``[{'pid','title'}]``."""
    if not _load_win32():
        return []
    user32 = _user32
    wintypes = ctypes.wintypes
    found = []

    def _callback(hwnd, _lparam):
        name = ctypes.create_unicode_buffer(64)
        user32.GetClassNameW(hwnd, name, 64)
        if name.value != 'ConsoleWindowClass':
            return True
        if not user32.IsWindowVisible(hwnd):
            return True
        title = ctypes.create_unicode_buffer(1024)
        user32.GetWindowTextW(hwnd, title, 1024)
        pid = wintypes.DWORD(0)
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if pid.value:
            found.append({'pid': int(pid.value), 'title': title.value})
        return True

    callback = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)(_callback)
    try:
        user32.EnumWindows(callback, 0)
    except Exception:                                # pragma: no cover - defensive
        return []
    result = []
    seen = set()
    for item in found:
        if item['pid'] in seen:
            continue
        seen.add(item['pid'])
        result.append(item)
    return result


def _is_genesis_process(process_name, title=''):
    """True only for the Genesis console programs.

    Identity comes from the process image name, never from the window title:
    ``get.exe`` is a child of ``gfx.exe`` and several windows can share the same
    ``cmd.exe`` title, so a title is a hint for humans (and for the mock
    producer), not evidence.
    """
    return (process_name or '').lower() in ('get.exe', 'genesis.exe')


def list_consoles():
    """List visible console windows: ``[{'pid','process','title','is_genesis'}]``.

    Never attaches to a console, never raises.  ``is_genesis`` is True when the
    owning process is ``get.exe``/``genesis.exe`` (title containing "genesis" is
    a weaker hint and is included for convenience).
    """
    return [{'pid': item['pid'],
             'process': name,
             'title': item['title'],
             'is_genesis': _is_genesis_process(name)}
            for item in _enum_console_windows()
            for name in [_process_name(item['pid']) or '?']]


# ---------------------------------------------------------------------------
# Console attach / read (child process only)
# ---------------------------------------------------------------------------
def _open_console(pid):
    """Attach the *current* process to *pid*'s console; ``(state, error)``."""
    global _ATTACH_CALLS
    if not _load_win32():
        return None, _win32_error
    kernel32 = _kernel32
    _ATTACH_CALLS += 1
    kernel32.FreeConsole()
    if not kernel32.AttachConsole(int(pid)):
        return None, 'AttachConsole(%d) failed (WinError %d)' % (pid, ctypes.get_last_error())
    handle = kernel32.CreateFileW('CONOUT$', GENERIC_READ | GENERIC_WRITE,
                                  FILE_SHARE_READ | FILE_SHARE_WRITE, None,
                                  OPEN_EXISTING, 0, None)
    if handle in INVALID_HANDLES:
        error = 'CreateFileW("CONOUT$") failed (WinError %d)' % ctypes.get_last_error()
        kernel32.FreeConsole()
        return None, error
    state = ConsoleState(handle, int(pid))
    if not _update_info(state):
        kernel32.CloseHandle(handle)
        kernel32.FreeConsole()
        return None, 'GetConsoleScreenBufferInfo failed (WinError %d)' % ctypes.get_last_error()
    return state, ''


def _close_console(state):
    if state is None:
        return
    try:
        _kernel32.CloseHandle(state.handle)
    finally:
        _kernel32.FreeConsole()


def _update_info(state):
    info = CONSOLE_SCREEN_BUFFER_INFO()
    if not _kernel32.GetConsoleScreenBufferInfo(state.handle, ctypes.byref(info)):
        return False
    state.width = int(info.dwSize.X)
    state.height = int(info.dwSize.Y)
    state.cursor = int(info.dwCursorPosition.Y)
    return True


def _console_title():
    """Title of the console this process is attached to (``''`` when unknown)."""
    if not _load_win32():
        return ''
    buffer = ctypes.create_unicode_buffer(1024)
    if not _kernel32.GetConsoleTitleW(buffer, 1024):
        return ''
    return buffer.value


def _read_row(handle, width, y):
    """Read exactly one screen-buffer row (the only exact way; see module doc)."""
    wintypes = ctypes.wintypes
    buffer = ctypes.create_unicode_buffer(width)
    got = wintypes.DWORD(0)
    if not _kernel32.ReadConsoleOutputCharacterW(handle, buffer, width, COORD(0, y),
                                                 ctypes.byref(got)):
        return None
    return buffer[:got.value]


def _read_rows(handle, width, top, count):
    rows = []
    for y in range(top, top + count):
        row = _read_row(handle, width, y)
        if row is None:
            return None
        rows.append(row)
    return rows


# ---------------------------------------------------------------------------
# Row model: width-aware "is this physical row full?" and line reassembly
# ---------------------------------------------------------------------------
def _cells(text):
    """Number of console cells *text* occupies (East Asian wide/full = 2)."""
    total = 0
    for char in text:
        total += 2 if unicodedata.east_asian_width(char) in ('W', 'F') else 1
    return total


def row_is_full(text, width):
    """True when a physical row is wrapped (its visible text fills *width*).

    Fast path for ASCII rows; the cell computation only runs when a row is long
    enough that wide characters could matter.
    """
    visible = (text or '').rstrip()
    if not visible or width <= 0:
        return False
    if len(visible) >= width:
        return True
    if len(visible) * 2 < width:
        return False
    return _cells(visible) >= width


def _row_payload(text, width):
    """Describe one raw console row: verbatim cells plus wrap flags.

    ``s`` keeps the row **verbatim** (all ``width`` cells, padding included):
    trailing padding must survive a join, otherwise a wrap that lands on a space
    would silently swallow that space.  The assembler rstrips only when it
    closes a logical line.
    """
    raw = text or ''
    visible = raw.rstrip()
    return {'s': raw, 'f': bool(row_is_full(raw, width)),
            'a': bool(width > 1 and _cells(visible) == width - 1)}


def _line_is_open_command(text):
    """True for a COMMAND banner whose payload has not printed a status yet.

    Genesis pads a record's last row and never pads a wrapped row, so a row that
    is not "full" normally ends a logical line.  The one ambiguous case is a
    wrapped row whose 120th cell happens to be a space: ``rstrip`` hides it and
    the row looks one cell short.  When the pending line is a COMMAND banner
    without its ``(<status>)`` yet, the line is provably unfinished, so such a
    row must continue it (this is the only case where a non-full row is joined).
    """
    match = HEADER_RE.match(text or '')
    if match is None or match.group('marker') != 'COMMAND':
        return False
    return STATUS_RE.match(text[match.end():].strip()) is None


def _row_continues(pending, row, open_command=False):
    """Whether *row* continues the pending logical line."""
    stripped = pending.strip()
    # A command payload that already ends with ``(<status>)`` is finished;
    # whatever follows (padding, diagnostics, the next banner) is not its text.
    # Banner lines are excluded: a *truncated* banner can also end in "(05)".
    if not stripped.startswith('*') and STATUS_RE.match(stripped) is not None:
        return False
    if row.get('f'):
        return True
    if not row.get('a'):
        return False
    # A row whose visible text is one cell short may be a wrapped row whose last
    # cell was a space.  Continue only while the command echo provably still
    # lacks its status.
    return open_command or _line_is_open_command(pending)


def assemble_lines(rows):
    """Reassemble logical lines from physical rows.

    *rows* is a list of ``{'s': text, 'f': is_full, 'a': maybe_full}`` dicts
    (``'f'`` means the row was definitely wrapped, ``'a'`` that its visible text
    is exactly one cell short of the buffer width - see :func:`_row_continues`).
    An empty row closes the pending line.  Returns ``list[str]``.
    """
    lines = []
    pending = None
    open_command = False
    for row in rows:
        text = row.get('s', '')
        if pending is None:
            pending = text
        else:
            pending += text
        if not _row_continues(pending, row, open_command):
            line = pending.rstrip()
            if line.strip():
                lines.append(line)
                open_command = _line_is_open_command(line)
            pending = None
    if pending is not None:
        line = pending.rstrip()
        if line.strip():
            lines.append(line)
    return lines


def _split_embedded_headers(lines):
    """Split a logical line that swallowed a following header row.

    A wrapped row that is exactly ``width`` cells long is indistinguishable
    from a complete row, so joining can merge two records; the header marker is
    the reliable boundary.
    """
    expanded = []
    for line in lines:
        guard = 0
        while guard < 50:
            guard += 1
            match = HEADER_RE.search(line)
            if match is None or match.start() == 0:
                break
            prefix = line[:match.start()]
            if prefix.strip():
                expanded.append(prefix)
            line = line[match.start():]
        expanded.append(line)
    return expanded


# ---------------------------------------------------------------------------
# Parsing
# ---------------------------------------------------------------------------
def _record(kind, source='parse'):
    return {'seq': 0, 'kind': kind, 'timestamp': None, 'pid': None,
            'version': None, 'command': None, 'status': None, 'ok': None,
            'error_description': None, 'has_error': False,
            'error_lines': [], 'warning_lines': [], 'extra_lines': [],
            'bare_lines': [], 'raw': '', 'source': source}


def describe_console_value(status):
    """Explain the parenthesised console echo value (never a return code)."""
    if status is None:
        return ('no parenthesised echo value was recorded (the echo was truncated '
                'or the command is still running); outcome unknown')
    return ('console echo value %d: not a Genesis return code, meaning unknown '
            '(Genesis 10.05 prints only -1 and 22..32 here and none is an ALL_ERRS '
            'code); it is not evidence of success or failure' % status)


def _parse_command_text(fragments):
    """Return ``(command_text, status_or_None)`` from one or more fragments."""
    text = fragments[0]
    match = STATUS_RE.match(text.strip())
    for fragment in fragments[1:]:
        text += fragment
        match = STATUS_RE.match(text.strip())
    if match is None:
        return text.strip(), None
    return match.group('text').strip(), int(match.group('status'))


def _fragment_looks_like_status_tail(fragment):
    """A short fragment that can only be the rest of ``(<status>)``."""
    stripped = fragment.strip()
    if not stripped or len(stripped) > 12:
        return False
    if not STATUS_FRAGMENT_RE.match(stripped):
        return False
    return '(' in stripped or stripped.endswith(')') or stripped[0].isdigit() or stripped[0] == '-'


def _read_banner(line):
    """Return ``(marker, match)`` when *line* starts with a record banner."""
    match = HEADER_RE.search(line)
    if match is None or match.start() != 0:
        return None, None
    return match.group('marker'), match


def _consume_diagnostic_block(lines, index):
    """Consume one diagnostic banner and its message lines.

    The message may wrap, and an ``INTERNAL`` detail line such as
    `` at gen_fs.c 3576`` continues it, so at least one non-banner line is taken
    after the banner before the next diagnostic line ends the block.
    """
    block = [lines[index]]
    index += 1
    while index < len(lines) and len(block) < 4:
        candidate = lines[index]
        if _read_banner(candidate)[0] is not None:
            break
        if len(block) >= 2 and DIAGNOSTIC_RE.match(candidate):
            break
        block.append(candidate)
        index += 1
    return block, index


def _consume_diagnostics(lines, index):
    """Consume the diagnostic lines printed after a record.

    Returns ``(entries, index)`` where each entry is ``(severity, lines)`` and
    severity is ``'warning'``, ``'error'`` or ``'internal'``.  Diagnostics run
    until the next record banner or a line that is ordinary output.
    """
    entries = []
    while index < len(lines):
        line = lines[index]
        marker, _match = _read_banner(line)
        if marker is not None:
            if marker == 'COMMAND':
                break
            block, index = _consume_diagnostic_block(lines, index)
            entries.append((marker.lower(), block))
            continue
        if DIAGNOSTIC_RE.match(line):
            entries.append(('error', [line]))
            index += 1
            continue
        break
    return entries, index


def _apply_diagnostics(record, entries):
    for severity, block in entries:
        if severity == 'warning':
            record['warning_lines'].extend(block)
        else:
            record['error_lines'].extend(block)
            record['has_error'] = True


def parse_records(lines):
    """Parse logical lines into record dicts (see the module docstring).

    ``lines`` are already reassembled logical lines (use :func:`assemble_lines`
    on physical rows).  A line that is not a ``COMMAND`` banner never becomes a
    command: it is returned as an ``'output'`` / ``'error'`` / ``'warning'`` /
    ``'internal'`` record.  The parenthesised echo value is stored raw in
    ``status`` and ``ok`` is always ``None``.
    """
    if not lines:
        return []
    source = 'parse'
    records = []
    expanded = _split_embedded_headers([line for line in lines if line is not None])
    index = 0
    while index < len(expanded):
        line = expanded[index]
        marker, match = _read_banner(line)
        if marker is None:
            record = _record('output', source)
            record['bare_lines'] = [line]
            record['raw'] = line
            records.append(record)
            index += 1
            continue

        if marker != 'COMMAND':
            block, index = _consume_diagnostic_block(expanded, index)
            record = _record(marker.lower(), source)
            record['timestamp'] = match.group('stamp')
            record['pid'] = int(match.group('pid'))
            record['version'] = match.group('version')
            record['raw'] = '\n'.join(block)
            if marker == 'WARNING':
                record['warning_lines'] = block
            else:
                record['has_error'] = True
                record['error_lines'] = block
            records.append(record)
            continue

        record = _record('command', source)
        record['timestamp'] = match.group('stamp')
        record['pid'] = int(match.group('pid'))
        record['version'] = match.group('version')
        fragments = []
        text = line[match.end():]
        if text.strip():
            fragments.append(text.strip())
        index += 1
        # The command echo normally starts on the next row; when the banner row
        # carried text it is the first fragment and no extra row is consumed.
        if not fragments and index < len(expanded) and _read_banner(expanded[index])[0] is None:
            fragments.append(expanded[index].strip())
            index += 1
        # Repair a status that wrapped onto its own row (last cell was a space).
        while len(fragments) < 3 and index < len(expanded):
            if _read_banner(expanded[index])[0] is not None:
                break
            if _parse_command_text(fragments)[1] is not None:
                break
            if not _fragment_looks_like_status_tail(expanded[index]):
                break
            fragments.append(expanded[index].strip())
            index += 1
        if fragments:
            command, status = _parse_command_text(fragments)
            record['command'] = command or None
            record['status'] = status
            record['extra_lines'] = [fragment for fragment in fragments[1:] if fragment]
            record['raw'] = '\n'.join([line] + [fragment for fragment in fragments if fragment])
        else:
            record['raw'] = line
        record['error_description'] = describe_console_value(record['status'])
        diagnostics, index = _consume_diagnostics(expanded, index)
        _apply_diagnostics(record, diagnostics)
        records.append(record)
    for seq, record in enumerate(records):
        record['seq'] = seq
    return records


def describe_status(catalog, status, domain='catalog'):
    """Human-readable text for a Genesis status value (never raises).

    ``domain='catalog'`` (default) is the **transport** domain: ``root.STATUS``
    read back from Genesis, where ``0`` is the wrapper's success convention and
    other codes may appear in ``ALL_ERRS``.  The text never asserts an outcome
    beyond the documented convention.

    ``domain='console'`` describes the parenthesised console echo value, which
    is *not* a return code at all (see the module docstring).
    """
    if domain == 'console':
        try:
            return describe_console_value(None if status is None else int(status))
        except (TypeError, ValueError):
            return describe_console_value(None)
    if status is None:
        return 'no Genesis status was recorded; outcome unknown'
    if isinstance(status, bool) or not isinstance(status, int):
        try:
            code = int(status)
        except (TypeError, ValueError):
            return 'status %r is not an integer; Genesis status is unknown' % (status,)
    else:
        code = status
    entries = catalog or {}
    if code == 0:
        return 'status 0 (success)'
    if code in entries:
        return entries[code]
    if code == -1:
        return ('status -1 is not an ALL_ERRS code; Genesis 10.05 emits it as an '
                'undocumented sentinel (often "no value returned"); outcome unknown.')
    if not entries:
        return 'Error description unavailable: ALL_ERRS could not be loaded or parsed.'
    return 'Genesis error code %d was not found in the loaded ALL_ERRS catalog.' % code


#: ``$<module> $<code><description>``, plus the ``#<code>`` typo variant and
#: records whose description is empty (``\s*`` instead of ``\s+``).
_CATALOG_RE = re.compile(r'^\s*(?:\$[A-Za-z0-9_.\-]+\s+)?[#$](-?\d+)\s*(.*)$')
_CATALOG_CACHE = {}
_CATALOG_LOCK = threading.Lock()


def _catalog_path(installation_path):
    """Resolve an installation root / errs dir / ALL_ERRS file to the file path."""
    try:
        raw = os.fspath(installation_path)
    except TypeError:
        return None
    if not raw:
        return None
    path = os.path.abspath(raw)
    if os.path.isfile(path):
        return path
    candidates = [
        path,
        os.path.join(path, 'ALL_ERRS'),
        os.path.join(path, 'errs', 'ALL_ERRS'),
        os.path.join(path, 'all', 'errs', 'ALL_ERRS'),
    ]
    for candidate in candidates:
        if os.path.isfile(candidate):
            return candidate
    return None


def load_error_catalog(installation_path):
    """Load ``ALL_ERRS`` into ``{code: description}``; ``{}`` when unreadable.

    *installation_path* may be the installation root (``C:\\genesis\\e105``),
    its ``all/errs`` directory, the ``ALL_ERRS`` file, or a parent directory.
    The file is decoded as latin-1 (cp1252 raises on several 8-bit bytes, utf-8
    on any of them), descriptions are whitespace-normalised, empty descriptions
    are kept as ``''``, and the first occurrence wins because 16 codes are
    duplicated across modules while the wire carries only the number.
    """
    path = _catalog_path(installation_path)
    if path is None:
        return {}
    try:
        stamp = os.stat(path).st_mtime
    except OSError:
        return {}
    with _CATALOG_LOCK:
        cached = _CATALOG_CACHE.get(path)
        if cached and cached[0] == stamp:
            return dict(cached[1])
    try:
        with open(path, 'rb') as handle:
            text = handle.read().decode('latin-1')
    except OSError:
        return {}
    catalog = {}
    for line in text.splitlines():
        match = _CATALOG_RE.match(line)
        if match is not None:
            catalog.setdefault(int(match.group(1)), ' '.join(match.group(2).split()))
    with _CATALOG_LOCK:
        _CATALOG_CACHE[path] = (stamp, dict(catalog))
    return catalog


def analyze_records(records, catalog=None):
    """Summarise records; never raises.

    Returns counts, the raw console echo-value histogram, per-command counts and
    the records that carry a console diagnostic (``has_error``).  The number in
    parentheses is **not** a Genesis return code, so nothing here is classified
    as succeeded/failed; ``error_description`` on a record explains the echo
    value instead.  *catalog* is accepted for signature compatibility and only
    reported as ``catalog_size`` -- console values are never looked up in it.
    """
    records = list(records or [])
    if catalog is None:
        catalog = {}
    status_counts = {}
    commands = {}
    errors = []
    warnings = []
    pids = set()
    command_count = 0
    output_count = 0
    diagnostic_count = 0
    has_error_count = 0
    for record in records:
        if not isinstance(record, dict):
            continue
        kind = record.get('kind')
        if kind == 'command':
            command_count += 1
        elif kind == 'output':
            output_count += 1
        else:
            diagnostic_count += 1
        pid = record.get('pid')
        if pid:
            try:
                pids.add(int(pid))
            except (TypeError, ValueError):
                pass
        command = record.get('command') or ''
        if command:
            key = command.split(',')[0].split(' ')[0]
            commands[key] = commands.get(key, 0) + 1
        status = record.get('status')
        if status is not None:
            key = str(status)
            status_counts[key] = status_counts.get(key, 0) + 1
        if record.get('warning_lines'):
            warnings.append({'seq': record.get('seq'),
                             'timestamp': record.get('timestamp'),
                             'warning_lines': list(record.get('warning_lines') or [])})
        if record.get('has_error'):
            has_error_count += 1
            errors.append({'seq': record.get('seq'),
                           'kind': kind,
                           'timestamp': record.get('timestamp'),
                           'command': command or None,
                           'status': status,
                           'error_lines': list(record.get('error_lines') or [])})
    return {'ok': True,
            'record_count': len(records),
            'command_count': command_count,
            'output_count': output_count,
            'diagnostic_count': diagnostic_count,
            'has_error_count': has_error_count,
            'failure_count': has_error_count,
            'status_counts': status_counts,
            'commands': commands,
            'errors': errors,
            'failures': errors,
            'warnings': warnings,
            'pids': sorted(pids),
            'catalog_size': len(catalog),
            'console_status_note': CONSOLE_STATUS_NOTE,
            'warning': WARNING_TEXT +
                       ' has_error means "Genesis printed a diagnostic line after this '
                       'echo", not "the command failed"; the parenthesised number is not a '
                       'return code.'}


# ---------------------------------------------------------------------------
# Child: one-shot snapshot
# ---------------------------------------------------------------------------
def _resolve_console_target(pid, title):
    """Return ``(candidate, error, hint)`` for a snapshot/worker child."""
    if pid is not None:
        if not _process_alive(pid):
            return None, 'no running process with pid %d' % pid, \
                'Run --list and pass a live get.exe pid.'
        return {'pid': int(pid), 'process': _process_name(pid) or '?', 'title': ''}, '', ''
    consoles = list_consoles()
    if not consoles:
        return None, 'no visible classic console window was found', \
            'Start Genesis in a classic console window (Windows Terminal/ConPTY hosts may not be enumerable).'
    if title:
        wildcard = any(char in title for char in '*?[')
        matches = [item for item in consoles
                   if fnmatch.fnmatch(item['title'], title) or
                   (not wildcard and title in item['title'])]
        if not matches:
            return None, 'no console window title matched %r' % title, \
                'Call list_consoles() to see the available titles.'
        matches.sort(key=lambda item: 0 if item['is_genesis'] else 1)
        return matches[0], '', ''
    genesis = [item for item in consoles if item['is_genesis']]
    if not genesis:
        return None, 'no console window looks like Genesis (get.exe/genesis.exe)', \
            'Pass pid=... explicitly or call list_consoles().'
    return genesis[0], '', ''


def _capture_once(pid, title, tail_lines):
    """Attach once in this (child) process and return the row window."""
    candidate, error, hint = _resolve_console_target(pid, title)
    if candidate is None:
        return {'ok': False, 'error': error, 'hint': hint,
                'target': {'pid': pid, 'process': None, 'title': title or None}}
    state, error = _open_console(candidate['pid'])
    if state is None:
        return {'ok': False, 'error': error,
                'hint': ('AttachConsole can fail when the console is elevated and this '
                         'process is not, or when the process has no console.'),
                'target': {'pid': candidate['pid'],
                           'process': candidate.get('process'),
                           'title': candidate.get('title') or None}}
    try:
        window = min(WINDOW_ROWS, max(1, state.height))
        bottom = max(0, state.cursor - 1)
        top = max(0, bottom - int(tail_lines) + 1)
        wanted = bottom - top + 1
        raw_rows = _read_rows(state.handle, state.width, top, wanted)
        if raw_rows is None:
            return {'ok': False, 'error': 'reading the console screen buffer failed',
                    'hint': 'The console may have been closed or resized.',
                    'target': {'pid': candidate['pid'],
                               'process': candidate.get('process'),
                               'title': candidate.get('title') or None}}
        rows = [_row_payload(row, state.width) for row in raw_rows]
        resolved_title = _console_title() or candidate.get('title') or ''
        return {'ok': True,
                'pid': candidate['pid'],
                'process': candidate.get('process') or _process_name(candidate['pid']) or '?',
                'title': resolved_title,
                'width': state.width,
                'height': state.height,
                'cursor': state.cursor,
                'window_rows': window,
                'top': top,
                'rows': rows}
    finally:
        _close_console(state)


def _child_snapshot(argv):
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument('--tail', type=int, default=40)
    parser.add_argument('--pid', type=int, default=0)
    parser.add_argument('--title', default='')
    args, _unknown = parser.parse_known_args(argv)
    payload = _capture_once(args.pid or None, args.title.strip(), max(1, args.tail))
    sys.stdout.write(json.dumps(payload, ensure_ascii=True) + '\n')
    sys.stdout.flush()
    return 0 if payload.get('ok') else 1


# ---------------------------------------------------------------------------
# Child: streaming sampler
# ---------------------------------------------------------------------------
def _emit(message):
    try:
        sys.stdout.write(json.dumps(message, ensure_ascii=True) + '\n')
        sys.stdout.flush()
    except (OSError, ValueError):
        pass


def _child_worker(argv):
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument('--tail', type=int, default=40)
    parser.add_argument('--poll-ms', type=int, default=DEFAULT_POLL_MS)
    parser.add_argument('--pid', type=int, default=0)
    parser.add_argument('--title', default='')
    args, _unknown = parser.parse_known_args(argv)
    poll = max(MIN_POLL_MS, int(args.poll_ms)) / 1000.0
    pid = args.pid or None
    title = args.title.strip()

    candidate, error, hint = _resolve_console_target(pid, title)
    if candidate is None:
        _emit({'t': 'error', 'error': error, 'hint': hint})
        return 2
    state, error = _open_console(candidate['pid'])
    if state is None:
        _emit({'t': 'error', 'error': error,
               'hint': ('AttachConsole can fail when the console is elevated and this '
                        'process is not.')})
        return 3
    try:
        _emit({'t': 'hello', 'pid': candidate['pid'],
               'process': candidate.get('process') or _process_name(candidate['pid']) or '?',
               'title': _console_title() or candidate.get('title') or '',
               'width': state.width, 'height': state.height, 'cursor': state.cursor})
        window = min(WINDOW_ROWS, max(1, state.height))
        bottom = max(0, state.cursor - 1)
        top = max(0, bottom - window + 1)
        count = bottom - top + 1
        current = _read_rows(state.handle, state.width, top, count)
        if current is None:
            _emit({'t': 'bye', 'reason': 'reading the console screen buffer failed'})
            return 4
        tail = max(0, int(args.tail))
        if tail:
            tail_rows = current[-tail:]
            _emit({'t': 'rows', 'rows': [_row_payload(row, state.width) for row in tail_rows]})
        prev = current
        prev_top = top
        prev_count = count
        last_check = time.time()
        while True:
            time.sleep(poll)
            now = time.time()
            if now - last_check >= 1.0:
                last_check = now
                if not _process_alive(candidate['pid']):
                    _emit({'t': 'bye', 'reason': 'process exited'})
                    return 0
            if not _update_info(state):
                _emit({'t': 'bye', 'reason': 'console closed'})
                return 0
            window = min(WINDOW_ROWS, max(1, state.height))
            bottom = max(0, state.cursor - 1)
            top = max(0, bottom - window + 1)
            count = bottom - top + 1
            current = _read_rows(state.handle, state.width, top, count)
            if current is None:
                _emit({'t': 'bye', 'reason': 'reading the console screen buffer failed'})
                return 0
            if count == prev_count and current == prev:
                prev_top = top
                prev = current
                continue
            new_rows = []
            if count > prev_count and top == prev_top:
                new_rows = current[prev_count:]
            elif count == prev_count:
                delta = top - prev_top
                if delta > 0:
                    new_rows = current[count - min(delta, count):]
                elif delta < 0:
                    prev_top, prev, prev_count = top, current, count
                    continue
                else:
                    shift = 0
                    for step in range(1, count):
                        if current[:count - step] == prev[step:]:
                            shift = step
                            break
                    if shift:
                        new_rows = current[count - shift:]
            else:
                prev_top, prev, prev_count = top, current, count
                continue
            if new_rows:
                _emit({'t': 'rows', 'rows': [_row_payload(row, state.width)
                                             for row in new_rows]})
            prev, prev_top, prev_count = current, top, count
    finally:
        _close_console(state)


# ---------------------------------------------------------------------------
# Parent: child runners
# ---------------------------------------------------------------------------
def _run_child(arguments, timeout):
    """Run this file in a child interpreter; ``(payload, detail)``.

    Output goes to temporary files rather than pipes: a sandboxed parent may be
    denied anonymous pipes, and the MCP server's own stdio must never be used.
    """
    global _CHILD_SPAWNS
    if not sys.executable:
        return None, 'no interpreter is available for the isolated console read'
    command = [sys.executable, '-B', _SCRIPT] + list(arguments)
    _CHILD_SPAWNS += 1
    try:
        with tempfile.TemporaryFile('w+', encoding='utf-8', errors='replace') as out, \
                tempfile.TemporaryFile('w+', encoding='utf-8', errors='replace') as err:
            completed = subprocess.run(command, stdout=out, stderr=err, text=True,
                                       stdin=subprocess.DEVNULL, timeout=timeout,
                                       check=False, cwd=None,
                                       creationflags=CREATE_NO_WINDOW if _IS_WINDOWS else 0)
            out.seek(0)
            stdout_text = out.read()
            err.seek(0)
            stderr_text = err.read()
    except subprocess.TimeoutExpired:
        return None, 'console read timed out after %.1f s' % timeout
    except OSError as exc:
        return None, 'could not start the console-read child: %s' % exc
    if completed.returncode != 0 and not stdout_text.strip():
        detail = (stderr_text or '').strip().splitlines()
        return None, 'console-read child exited %d%s' % (
            completed.returncode, (': ' + detail[-1]) if detail else '')
    try:
        payload = json.loads(stdout_text.strip() or '{}')
    except ValueError:
        detail = (stderr_text or '').strip().splitlines()
        return None, 'console-read child returned invalid JSON%s' % (
            (': ' + detail[-1]) if detail else '')
    if not isinstance(payload, dict):
        return None, 'console-read child returned an unexpected payload'
    return payload, ''


def _validate_tail(tail_lines):
    if isinstance(tail_lines, bool) or not isinstance(tail_lines, int) or not 1 <= tail_lines <= MAX_TAIL_LINES:
        raise ValueError('tail_lines must be between 1 and %d' % MAX_TAIL_LINES)


def _validate_pid(pid):
    if pid is None:
        return
    if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0:
        raise ValueError('pid must be a positive integer or None')


def _validate_title(title):
    if title is None:
        return ''
    if not isinstance(title, str) or len(title) > 256 or any(char in title for char in '\r\n\x00'):
        raise ValueError('title must be a string of at most 256 characters without NUL or newlines')
    return title.strip()


def _validate_timeout(timeout):
    if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or \
            not math.isfinite(timeout) or timeout <= 0:
        raise ValueError('timeout must be a positive finite number of seconds')
    return float(timeout)


def _failure(error, hint, target=None, source='snapshot'):
    return {'ok': False, 'error': error, 'hint': hint,
            'target': target or {'pid': None, 'process': None, 'title': None},
            'rows_read': 0, 'record_count': 0, 'records': [], 'raw_lines': [],
            'error_count': 0, 'warnings': [error], 'source': source,
            'truncated': True, 'console_status_note': CONSOLE_STATUS_NOTE,
            'warning': WARNING_TEXT}


def snapshot(pid=None, title='', tail_lines=40, timeout=15.0):
    """Read the last *tail_lines* console rows once and parse them.

    Returns ``{'ok','target','rows_read','record_count','records','raw_lines',
    'warnings','source','truncated'}`` on success and
    ``{'ok': False, 'error', 'hint', ...}`` for every expected failure (no
    target, attach denied, console closed, child timeout).  It never raises for
    those; invalid arguments raise ``ValueError``.
    """
    _validate_pid(pid)
    title = _validate_title(title)
    _validate_tail(tail_lines)
    timeout = _validate_timeout(timeout)
    arguments = ['--snapshot', '--tail', str(int(tail_lines))]
    if pid is not None:
        arguments += ['--pid', str(int(pid))]
    if title:
        arguments += ['--title', title]
    payload, detail = _run_child(arguments, timeout)
    if payload is None:
        return _failure(detail, 'Retry; if it persists, run --list in a normal console '
                                'to confirm the target is reachable.', source='snapshot')
    target = {'pid': payload.get('pid'), 'process': payload.get('process'),
              'title': payload.get('title')}
    if not payload.get('ok'):
        return _failure(payload.get('error') or 'console read failed',
                        payload.get('hint') or 'Call list_consoles() to inspect targets.',
                        payload.get('target') or target, source='snapshot')
    rows = payload.get('rows') or []
    warnings = []
    lines = assemble_lines(rows)
    records = parse_records(lines)
    for record in records:
        record['source'] = 'snapshot'
    truncated = len(rows) < int(tail_lines)
    if truncated:
        warnings.append('only %d of the requested %d console rows were available'
                        % (len(rows), int(tail_lines)))
    if records and records[0]['kind'] == 'output':
        truncated = True
        warnings.append('the console window starts inside a record; the oldest '
                        'line(s) are fragments and were kept as output records')
    if not any(record['kind'] == 'command' for record in records):
        warnings.append('no COMMAND echo was found in the requested rows')
    if payload.get('width'):
        warnings.append('buffer width is %d cells; wrapped rows were reassembled'
                        % int(payload['width']))
    return {'ok': True, 'target': target, 'rows_read': len(rows),
            'record_count': len(records), 'records': records,
            'error_count': sum(1 for record in records if record.get('has_error')),
            'raw_lines': [(row.get('s') or '').rstrip() for row in rows],
            'warnings': warnings, 'source': 'snapshot', 'truncated': truncated,
            'width': payload.get('width'), 'height': payload.get('height'),
            'cursor': payload.get('cursor'),
            'console_status_note': CONSOLE_STATUS_NOTE,
            'warning': WARNING_TEXT}


# ---------------------------------------------------------------------------
# Persistent monitor
# ---------------------------------------------------------------------------
class _Monitor(object):
    """Daemon-thread sampler that keeps a child attached and buffers records."""

    def __init__(self, pid, title, poll_ms, tail_lines):
        self.pid = pid
        self.title = title
        self.poll_ms = poll_ms
        self.tail_lines = tail_lines
        self.process = None
        self.console_title = None
        self.width = None
        self.records = deque(maxlen=MAX_RECORDS)
        self.seq = 0
        self.restarts = 0
        self.error = ''
        self.hint = ''
        self.child_pid = None
        self._child = None
        self._thread = None
        self._starting = False
        self._stop = threading.Event()
        self._started = threading.Event()
        self._lock = threading.Lock()
        self._pending = None              # unfinished logical line fragments
        self._carry = ''                  # complete line waiting for its payload
        self._open_command = False        # last line was a COMMAND banner w/o status
        self._recent_lines = deque(maxlen=200)
        self._resync = None               # lines replayed after a restart
        self._last_command_fp = None

    # -- lifecycle ---------------------------------------------------------
    @property
    def starting(self):
        """True between publishing this monitor and ``start()`` returning.

        ``start_monitor()`` publishes the monitor before calling ``start()``
        (which may wait up to ``START_TIMEOUT`` seconds for the child's first
        message), so a concurrent caller must treat "published but not yet
        running" as busy instead of creating a second sampler.
        """
        return self._starting

    def start(self):
        self._starting = True
        try:
            self._thread = threading.Thread(target=self._run, name='genesis-console-monitor',
                                            daemon=True)
            self._thread.start()
            self._started.wait(START_TIMEOUT)
            if self.error:
                self.stop()
                return {'ok': False, 'error': self.error, 'hint': self.hint,
                        'running': False, 'target': {'pid': self.pid, 'process': None,
                                                     'title': self.title or None},
                        'warning': WARNING_TEXT}
            if not self._started.is_set():
                self.stop()
                return {'ok': False,
                        'error': 'the console sampler did not report a target within %.0f s' % START_TIMEOUT,
                        'hint': 'Call list_consoles(); the console may be on another desktop.',
                        'running': False,
                        'target': {'pid': self.pid, 'process': None, 'title': self.title or None},
                        'warning': WARNING_TEXT}
            return {'ok': True, 'running': True,
                    'target': {'pid': self.pid, 'process': self.process,
                               'title': self.console_title},
                    'poll_ms': self.poll_ms, 'tail_lines': self.tail_lines,
                    'warning': WARNING_TEXT}
        finally:
            self._starting = False

    def stop(self):
        self._stop.set()
        child = self._child
        if child is not None and child.poll() is None:
            try:
                child.terminate()
            except OSError:
                pass
        thread = self._thread
        if thread is not None and thread.is_alive() and thread is not threading.current_thread():
            thread.join(STOP_TIMEOUT)
        self._flush_pending()
        return {'ok': True, 'running': False, 'stopped': True,
                'records': len(self.records), 'last_seq': self.seq}

    def _spawn(self):
        global _CHILD_SPAWNS
        arguments = [sys.executable, '-B', _SCRIPT, '--worker',
                     '--poll-ms', str(self.poll_ms), '--tail', str(self.tail_lines)]
        if self.pid is not None:
            arguments += ['--pid', str(self.pid)]
        elif self.title:
            arguments += ['--title', self.title]
        _CHILD_SPAWNS += 1
        try:
            child = subprocess.Popen(arguments, stdin=subprocess.DEVNULL,
                                     stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                     creationflags=CREATE_NO_WINDOW if _IS_WINDOWS else 0,
                                     cwd=None)
        except OSError as exc:
            with self._lock:
                self.error = 'could not start the console sampler: %s' % exc
                self.hint = ('Anonymous pipes may be denied to a sandboxed parent; '
                             'use snapshot() instead.')
            return None
        self._child = child
        with self._lock:
            self.child_pid = child.pid
        return child

    def _run(self):
        backoff = 0.5
        while not self._stop.is_set():
            child = self._spawn()
            if child is None:
                self._started.set()
                return
            try:
                self._consume(child.stdout)
            finally:
                try:
                    child.stdout.close()
                except (OSError, ValueError):
                    pass
                if child.poll() is None:
                    try:
                        child.kill()
                    except OSError:
                        pass
                try:
                    child.wait(timeout=5)
                except Exception:
                    pass
                with self._lock:
                    self._child = None
            if self._stop.is_set():
                break
            self.restarts += 1
            if self.restarts > MAX_RESTARTS:
                with self._lock:
                    self.error = ('the console sampler stopped %d times; giving up'
                                  % self.restarts)
                    self.hint = 'Call stop_monitor() then start_monitor() again.'
                break
            with self._lock:
                self._resync = list(self._recent_lines)
            self._stop.wait(backoff)
            backoff = min(backoff * 2, 4.0)
        self._started.set()

    def _consume(self, stream):
        while not self._stop.is_set():
            raw = stream.readline()
            if not raw:
                return
            try:
                message = json.loads(raw.decode('utf-8', 'replace'))
            except ValueError:
                continue
            if isinstance(message, dict):
                self._handle(message)

    def _handle(self, message):
        kind = message.get('t')
        if kind == 'hello':
            with self._lock:
                self.pid = message.get('pid') or self.pid
                self.process = message.get('process')
                self.console_title = message.get('title')
                self.width = message.get('width')
            self._started.set()
        elif kind == 'rows':
            self._ingest(message.get('rows') or [])
        elif kind == 'error':
            with self._lock:
                self.error = str(message.get('error') or 'console sampler failed')
                self.hint = str(message.get('hint') or '')
            self._started.set()
        # 'bye' is informational: the child exits and _run() restarts it.

    # -- record assembly ---------------------------------------------------
    def _ingest(self, rows):
        lines = []
        for row in rows:
            if not isinstance(row, dict):
                continue
            text = row.get('s', '')
            if self._pending is None:
                self._pending = text
            else:
                self._pending += text
            if not _row_continues(self._pending, row, self._open_command):
                line = self._pending.rstrip()
                if line.strip():
                    lines.append(line)
                    self._open_command = _line_is_open_command(line)
                self._pending = None
        if self._carry:
            lines.insert(0, self._carry)
            self._carry = ''
        if not lines:
            return
        # A trailing banner is not a complete record: its payload arrives in the
        # next row (possibly in the next poll).  Hold it back instead of
        # emitting a command record with no command.
        if _read_banner(lines[-1])[0] is not None:
            self._carry = lines.pop()
            if not lines:
                return
        with self._lock:
            resync = self._resync
            self._resync = None
        if resync:
            lines = self._drop_replay(lines, resync)
            if not lines:
                return
        records = parse_records(lines)
        with self._lock:
            self._recent_lines.extend(line for line in lines if line)
            for record in records:
                self._append_locked(record)

    @staticmethod
    def _drop_replay(lines, previous):
        """Drop the longest prefix of *lines* that repeats the recent history."""
        if not previous:
            return lines
        limit = min(len(lines), len(previous))
        for size in range(limit, 0, -1):
            if lines[:size] == previous[-size:]:
                return lines[size:]
        return lines

    def _append_locked(self, record):
        record['source'] = 'monitor'
        if record['kind'] == 'command':
            fingerprint = (record.get('timestamp'), record.get('command'),
                           record.get('status'), record.get('raw'))
            if fingerprint == self._last_command_fp:
                return
            self._last_command_fp = fingerprint
        self.seq += 1
        record['seq'] = self.seq
        self.records.append(record)

    def _flush_pending(self):
        with self._lock:
            carry = self._carry
            pending = self._pending
            self._carry = ''
            self._pending = None
            self._open_command = False
        lines = [line.rstrip() for line in (carry, pending) if line and line.strip()]
        if not lines:
            return
        records = parse_records(lines)
        with self._lock:
            self._recent_lines.extend(lines)
            for record in records:
                self._append_locked(record)

    # -- queries -----------------------------------------------------------
    def status(self):
        with self._lock:
            thread = self._thread
            running = bool(thread is not None and thread.is_alive() and not self._stop.is_set())
            payload = {'ok': True, 'running': running,
                       'pid': self.pid, 'process': self.process,
                       'title': self.console_title, 'poll_ms': self.poll_ms,
                       'tail_lines': self.tail_lines,
                       'records': len(self.records), 'last_seq': self.seq,
                       'child_pid': self.child_pid, 'restarts': self.restarts,
                       'alive': _process_alive(self.pid) if self.pid else False,
                       'error': self.error or None, 'hint': self.hint or None}
        if not payload['running']:
            payload['next_step'] = ('start_monitor() to begin sampling, or check error/hint; '
                                    'the ring buffer keeps the records already captured.')
        elif not payload['alive']:
            payload['next_step'] = ('get.exe exited: call stop_monitor(), then start_monitor(pid=<new pid>).')
        else:
            payload['next_step'] = 'Call events() for new records, stop_monitor() to stop.'
        payload['warning'] = WARNING_TEXT
        return payload

    def events(self, limit, since_seq, only_failures):
        with self._lock:
            records = list(self.records)
            last_seq = self.seq
        if since_seq is not None:
            records = [record for record in records if record.get('seq', 0) > since_seq]
        if only_failures:
            # "failure" is not derivable from the console echo value; it means
            # Genesis printed a diagnostic line after the record.
            records = [record for record in records if record.get('has_error')]
        records = [dict(record) for record in records[-limit:]]
        status = self.status()
        return {'ok': True, 'count': len(records), 'records': records,
                'last_seq': last_seq, 'monitor': status,
                'only_failures_means': 'has_error is True (a console diagnostic followed '
                                       'the record); the status number is not a return code',
                'warning': WARNING_TEXT}


_MONITOR = None
_MONITOR_LOCK = threading.Lock()
_ATEXIT_REGISTERED = False


def _atexit_stop():
    try:
        stop_monitor()
    except Exception:
        pass


def _clear_monitor(monitor):
    """Forget *monitor* if it is still the published one (start failed)."""
    global _MONITOR
    with _MONITOR_LOCK:
        if _MONITOR is monitor:
            _MONITOR = None


def start_monitor(pid=None, title='', poll_ms=300, tail_lines=40):
    """Start the background sampler (idempotence: only one at a time).

    The check-create-publish step is atomic under ``_MONITOR_LOCK`` and the
    monitor is published as *starting* before ``start()`` runs, so concurrent
    callers cannot start a second sampler (or a second worker child) while the
    first one waits for its child to report a target.  ``start()`` itself runs
    outside the lock because it may wait up to ``START_TIMEOUT`` seconds and
    ``monitor_status()`` / ``events()`` must stay non-blocking.  A failed start
    clears the slot so a later call can retry.
    """
    global _MONITOR, _ATEXIT_REGISTERED
    _validate_pid(pid)
    title = _validate_title(title)
    if isinstance(poll_ms, bool) or not isinstance(poll_ms, int) or not 100 <= poll_ms <= 10000:
        raise ValueError('poll_ms must be between 100 and 10000')
    _validate_tail(tail_lines)
    with _MONITOR_LOCK:
        if _MONITOR is not None and (getattr(_MONITOR, 'starting', False)
                                     or _MONITOR.status().get('running')):
            return {'ok': False, 'running': True,
                    'error': 'a console monitor is already running',
                    'hint': 'Call stop_monitor() first.', 'warning': WARNING_TEXT}
        monitor = _Monitor(pid, title, poll_ms, tail_lines)
        monitor._starting = True
        _MONITOR = monitor
        if not _ATEXIT_REGISTERED:
            import atexit
            atexit.register(_atexit_stop)
            _ATEXIT_REGISTERED = True
    try:
        result = monitor.start()
    except Exception:
        try:
            monitor.stop()
        except Exception:
            pass
        _clear_monitor(monitor)
        raise
    if not result.get('ok'):
        _clear_monitor(monitor)
    return result


def stop_monitor():
    """Stop the sampler and reap its child; safe to call repeatedly."""
    global _MONITOR
    with _MONITOR_LOCK:
        monitor = _MONITOR
        _MONITOR = None
    if monitor is None:
        return {'ok': True, 'running': False, 'stopped': False,
                'message': 'no console monitor is running'}
    result = monitor.stop()
    result['message'] = 'console monitor stopped'
    return result


def monitor_status():
    """Return monitor state without blocking on the child or on Genesis."""
    with _MONITOR_LOCK:
        monitor = _MONITOR
    if monitor is None:
        return {'ok': True, 'running': False, 'pid': None, 'process': None,
                'title': None, 'records': 0, 'last_seq': 0, 'child_pid': None,
                'restarts': 0, 'alive': False, 'error': None, 'hint': None,
                'next_step': 'start_monitor(pid=...) to begin sampling.',
                'warning': WARNING_TEXT}
    return monitor.status()


def events(limit=50, since_seq=None, only_failures=False):
    """Return buffered monitor records; never blocks and never waits on Genesis.

    ``only_failures=True`` keeps records where ``has_error`` is True, i.e.
    Genesis printed a diagnostic line (``Status raised``/``ERROR``/``INTERNAL``/
    ``Bad syntax`` ...) after the echo.  It is **not** a ``status != 0`` filter:
    the parenthesised console value is not a return code.
    """
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 200:
        raise ValueError('limit must be between 1 and 200')
    if since_seq is not None and (isinstance(since_seq, bool) or
                                  not isinstance(since_seq, int) or since_seq < 0):
        raise ValueError('since_seq must be a non-negative integer')
    if not isinstance(only_failures, bool):
        raise ValueError('only_failures must be a boolean')
    with _MONITOR_LOCK:
        monitor = _MONITOR
    if monitor is None:
        return {'ok': True, 'count': 0, 'records': [], 'last_seq': 0,
                'monitor': monitor_status(),
                'only_failures_means': 'has_error is True (a console diagnostic followed '
                                       'the record); the status number is not a return code',
                'message': 'no console monitor is running', 'warning': WARNING_TEXT}
    return monitor.events(limit, since_seq, only_failures)


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------
def _print(text):
    """Write one line through the binary stdio (console code pages are unsafe)."""
    data = (text + '\n').encode('utf-8', 'replace')
    try:
        sys.stdout.buffer.write(data)
        sys.stdout.buffer.flush()
    except Exception:
        try:
            print(text)
            sys.stdout.flush()
        except Exception:
            pass


def _format_record(record):
    kind = record.get('kind')
    if kind == 'output':
        return '        | %s' % (record.get('raw') or '')
    status = record.get('status')
    marker = 'ERR!' if record.get('has_error') else ('WARN' if kind == 'warning' else '    ')
    return '%s %-10s %-23s %-5s %s' % (
        marker, kind, record.get('timestamp') or '', status,
        (record.get('command') or record.get('raw') or '')[:160])


def main(argv=None):
    parser = argparse.ArgumentParser(
        description='Genesis console tail (read-only COM/AUX command echoes)')
    parser.add_argument('--list', action='store_true',
                        help='list visible console windows and exit')
    parser.add_argument('--once', action='store_true',
                        help='read the last --tail rows once and print parsed records')
    parser.add_argument('--json', action='store_true',
                        help='print the snapshot result as JSON (includes records)')
    parser.add_argument('--tail', type=int, default=40,
                        help='number of physical rows to read (default 40)')
    parser.add_argument('--pid', type=int, default=0, help='target process id')
    parser.add_argument('--title', default='', help='target window title (wildcards allowed)')
    parser.add_argument('--poll-ms', type=int, default=DEFAULT_POLL_MS,
                        help='sampler poll interval used by internal child modes')
    parser.add_argument('--snapshot', action='store_true', help=argparse.SUPPRESS)
    parser.add_argument('--worker', action='store_true', help=argparse.SUPPRESS)
    args = parser.parse_args(argv)

    if args.worker:
        return _child_worker(sys.argv[1:] if argv is None else list(argv))
    if args.snapshot:
        return _child_snapshot(sys.argv[1:] if argv is None else list(argv))

    if args.list:
        consoles = list_consoles()
        if not consoles:
            _print('no visible classic console window was found')
            return 2
        _print('%-7s %-12s %s' % ('PID', 'PROCESS', 'TITLE'))
        for item in consoles:
            _print('%-7d %-12s %s%s' % (item['pid'], item['process'], item['title'],
                                        '   <- Genesis' if item['is_genesis'] else ''))
        return 0

    if not args.once and not args.json:
        parser.print_help()
        return 2

    result = snapshot(pid=args.pid or None, title=args.title, tail_lines=args.tail)
    if args.json:
        _print(json.dumps(result, ensure_ascii=True, indent=2))
        return 0 if result.get('ok') else 1
    if not result.get('ok'):
        _print('ERROR: %s' % result.get('error'))
        _print('HINT : %s' % result.get('hint'))
        return 1
    target = result.get('target') or {}
    _print('target: pid=%s process=%s title=%s' % (target.get('pid'), target.get('process'),
                                                   target.get('title')))
    _print('rows=%d records=%d width=%s truncated=%s' % (
        result.get('rows_read'), result.get('record_count'), result.get('width'),
        result.get('truncated')))
    for record in result.get('records', []):
        _print(_format_record(record))
    for warning in result.get('warnings') or []:
        _print('note: %s' % warning)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
