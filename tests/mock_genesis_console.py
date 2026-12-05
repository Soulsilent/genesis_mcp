#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Mock Genesis console producer for end-to-end console-capture tests.

The real Genesis ``get.exe`` echoes every COM command into its own console
window, e.g.::

    *******COMMAND    05Dec2026.105203.987 GFX 15852 1 03.05(187654)(05) Windows disp_on (-1)

Long records soft-wrap at the console buffer width, and the header is padded so
the command text always starts at a fixed column (``COMMAND_COLUMN``).  This
script reproduces that shape without touching the real Genesis installation:

* it allocates and owns a **real** console window (``FreeConsole`` ->
  ``AllocConsole``), retitles it with a distinctive marker
  (``*MOCK-PRODUCER*`` by default) and resizes the console buffer/window so the
  soft-wrap points are deterministic (``--width``);
* it writes a synthetic stream of Genesis-like ``COMMAND`` records, bare
  returned-value lines between them, and optionally a record whose ``COMMAND``
  token is deliberately split across a soft-wrap boundary (``--split-command``);
* it keeps the window alive for ``--duration`` seconds and exits ``0`` (also on
  Ctrl+C);
* ``--self-test`` exercises the writer against an in-memory sink, so the
  formatting/record-generation logic is testable with no console at all.

Usage
-----
::

    python tests/mock_genesis_console.py --width 110 --records 20 --interval 200 --duration 120
    python tests/mock_genesis_console.py --title "*MOCK-PRODUCER*"      # marker is configurable
    python tests/mock_genesis_console.py --split-command --width 110    # COMMAND token split
    python tests/mock_genesis_console.py --self-test                    # no console needed

Exit codes
----------
0   duration elapsed, request stream completed, or Ctrl+C
1   ``--self-test`` reported a failure
2   invalid command line
3   a real console window could not be allocated (or non-Windows host)

Standard library only, Python 3.8 compatible.  The console window is the
process's own console; this script never attaches to, reads from, or writes to
any other console (in particular never to a live Genesis window).

Caveats
-------
A console in QuickEdit *selection* mode pauses output, which would block
``WriteConsoleW`` (and therefore the producer) until the selection is cleared.
Since this fixture is meant for unattended capture tests, it disables QuickEdit
on its own console and flushes pending input at startup.  The visible window
width may be clamped by the desktop/font size, but the *buffer* width set via
``SetConsoleScreenBufferSize`` is what determines the soft-wrap points.
"""

import argparse
import datetime
import io
import os
import re
import sys
import time

# ---------------------------------------------------------------------------
# Fixed format of a Genesis command echo
# ---------------------------------------------------------------------------
DEFAULT_TITLE = '*MOCK-PRODUCER*'
DEFAULT_WIDTH = 100
DEFAULT_RECORDS = 12
DEFAULT_INTERVAL_MS = 250
DEFAULT_DURATION = 60.0
DEFAULT_FAKE_PID = 42424
DEFAULT_BUFFER_ROWS = 2000

COMMAND_PREFIX = '*******COMMAND'
#: 0-based column at which the command text starts.  The real ``get.exe`` pads
#: its header so the command text always begins here (77 for a 5-digit PID).
COMMAND_COLUMN = 77
GENESIS_VERSION = '03.05'
GENESIS_BUILD = '187654'
GENESIS_PATCH = '05'
WINDOWS_FIELD = 'Windows'

MONTHS = ('Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun',
          'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec')

#: Default status cycle: includes 0, a negative code, and positive codes.
STATUS_CYCLE = (0, -1, 3, 112111, -1, 42)

COMMAND_CYCLE = (
    'disp_on',
    'disp_off',
    'open_job -t mock_job -step step_01',
    'get_layer -layer TOP',
    'matrix -step step_01',
    'check -type drill -layer NCDRILL',
)

#: Bare returned-value lines printed between records (never contain COMMAND).
RETURN_VALUES = ('0', '-1', '(1, 2)', '03.05', '187654', 'job_mock_console')

#: One deliberately long, multi-hundred-character command (forces soft-wrap).
LONG_COMMAND = (
    'open_job -t job_mock_console -step step_01 -layers '
    + ','.join('L%02d' % index for index in range(1, 41))
    + ' -attributes copper,soldermask -origin 0,0 -units mm -scale 1 '
    + ' '.join('param_%02d=%d' % (index, index * 7) for index in range(1, 18))
)

#: Columns left free on the current row for the deliberate COMMAND split.
SPLIT_KEEP = 3

#: Fixed clock used by ``--self-test`` so its output is byte-stable.
SELF_TEST_TIME = datetime.datetime(2026, 12, 5, 10, 52, 3, 987000)

_SELF_TEST_RE = re.compile(
    r'\*{7}COMMAND {4}\d{2}[A-Za-z]{3}\d{4}\.\d{6}\.\d{3} '
    r'GFX \d+ 1 03\.05\(187654\)\(05\) Windows ')


# ---------------------------------------------------------------------------
# Pure formatting / record generation (no Win32, no clock, no I/O)
# ---------------------------------------------------------------------------
def format_timestamp(when=None):
    """Return Genesis' ``DDMonYYYY.HHMMSS.mmm`` timestamp for *when*."""
    when = when or datetime.datetime.now()
    return '%02d%s%04d.%02d%02d%02d.%03d' % (
        when.day, MONTHS[when.month - 1], when.year,
        when.hour, when.minute, when.second, when.microsecond // 1000)


def format_status(status):
    """Render a status code the way Genesis appends it to a command record."""
    return '(%d)' % int(status)


def format_header(pid=DEFAULT_FAKE_PID, when=None, column=COMMAND_COLUMN):
    """Return the padded command echo header.

    The result always ends with a single space after ``Windows`` (the real
    ``get.exe`` format) and is padded with spaces so its length is at least
    *column*; hence the command text starts at exactly *column* unless a very
    long ``pid`` pushes the header further right.
    """
    header = '%s    %s GFX %d 1 %s(%s)(%s) %s ' % (
        COMMAND_PREFIX, format_timestamp(when), int(pid),
        GENESIS_VERSION, GENESIS_BUILD, GENESIS_PATCH, WINDOWS_FIELD)
    if len(header) < int(column):
        header += ' ' * (int(column) - len(header))
    return header


def format_command_record(command, status=0, pid=DEFAULT_FAKE_PID, when=None,
                          column=COMMAND_COLUMN):
    """Return one complete synthetic ``COMMAND`` echo line (no newline)."""
    return '%s%s %s' % (format_header(pid, when, column), command,
                        format_status(status))


def split_filler(width=DEFAULT_WIDTH, keep=SPLIT_KEEP):
    """Return filler text that leaves *keep* columns on the current console row.

    Written without a trailing newline immediately before a ``COMMAND`` record,
    it makes the 14-character ``*******COMMAND`` token straddle the soft-wrap
    boundary (``***`` at the end of one row, ``****COMMAND`` at the start of
    the next), which is the deliberate token-split scenario.
    """
    width = int(width)
    keep = int(keep)
    if width < 1:
        width = 1
    if keep < 0:
        keep = 0
    if keep >= width:
        keep = max(0, width - 1)
    length = width - keep
    seed = 'LAYER_OK '
    return (seed * (length // len(seed) + 1))[:length]


def build_record_plan(records=DEFAULT_RECORDS, statuses=None, split_command=False,
                      long_command=True, width=DEFAULT_WIDTH, split_keep=SPLIT_KEEP):
    """Build the deterministic list of console records to emit.

    Each record is a dict:

    ``command``  command text (without the echo header)
    ``status``   status code rendered as ``(<status>)`` at the end of the line
    ``outputs``  bare returned-value lines printed after the record
    ``pre_raw``  text written *without* a newline before the record (split case)

    The second-to-last record carries :data:`LONG_COMMAND` (when possible), and
    the last record carries the deliberate split filler when *split_command* is
    true, so both land in the tail of the console buffer for capture tests.
    """
    count = max(0, int(records))
    values = tuple(int(value) for value in (statuses or STATUS_CYCLE))
    plan = []
    for index in range(count):
        plan.append({
            'command': COMMAND_CYCLE[index % len(COMMAND_CYCLE)],
            'status': values[index % len(values)],
            'outputs': [],
            'pre_raw': '',
        })
        if index % 3 == 0 and index != count - 1:
            plan[-1]['outputs'].append(
                RETURN_VALUES[(index // 3) % len(RETURN_VALUES)])
    if count >= 2 and long_command:
        plan[count - 2]['command'] = LONG_COMMAND
    if count >= 1 and split_command:
        plan[count - 1]['pre_raw'] = split_filler(width, split_keep)
    return plan


class ConsoleEmitter(object):
    """Line writer used by both the real console and the in-memory self-test."""

    def __init__(self, write, newline='\r\n'):
        self._write = write
        self._newline = newline

    def write(self, text):
        if text:
            self._write(text)

    def line(self, text=''):
        self._write(text + self._newline)


def emit_record(emitter, record, pid=DEFAULT_FAKE_PID, when=None,
                column=COMMAND_COLUMN):
    """Write one plan record (split filler, command echo, bare value lines)."""
    if record.get('pre_raw'):
        emitter.write(record['pre_raw'])
    emitter.line(format_command_record(record['command'], record.get('status', 0),
                                       pid, when, column))
    for value in record.get('outputs') or ():
        emitter.line(str(value))


def render_plan(plan, pid=DEFAULT_FAKE_PID, when=None, column=COMMAND_COLUMN,
                newline='\r\n'):
    """Render a plan to a string; used by ``--self-test`` and unit tests."""
    sink = io.StringIO()
    emitter = ConsoleEmitter(sink.write, newline=newline)
    for record in plan:
        emit_record(emitter, record, pid, when, column)
    return sink.getvalue()


def simulate_console_wrap(stream, width):
    """Model conhost soft-wrap of a raw console stream; offline checks only.

    This is intentionally *not* used by the real writer: conhost does the
    wrapping there.  It lets unit tests/``--self-test`` assert what the console
    rows must look like for a given width.
    """
    width = max(1, int(width))
    rows = []
    row = []
    column = 0
    for char in stream:
        if char == '\r':
            continue
        if char == '\n':
            rows.append(''.join(row))
            row = []
            column = 0
            continue
        if column >= width:
            rows.append(''.join(row))
            row = []
            column = 0
        row.append(char)
        column += 1
    if row or column:
        rows.append(''.join(row))
    return rows


# ---------------------------------------------------------------------------
# Self-test: exercises the writer against a StringIO sink (no console)
# ---------------------------------------------------------------------------
def _self_test_checks(width=DEFAULT_WIDTH, records=DEFAULT_RECORDS):
    """Return ``(checks, details)`` for the offline self-test.

    ``checks`` is a list of ``(name, ok, detail)`` tuples; ``details`` holds
    printable evidence lines.
    """
    checks = []

    def check(name, condition, detail=''):
        checks.append((name, bool(condition), detail))
        return bool(condition)

    width = int(width)
    count = max(3, int(records))
    plan = build_record_plan(records=count, split_command=True, width=width)
    text = render_plan(plan, pid=DEFAULT_FAKE_PID, when=SELF_TEST_TIME,
                       newline='\r\n')
    lines = text.split('\r\n')
    rows = simulate_console_wrap(text, width)
    command_lines = [line for line in lines if COMMAND_PREFIX in line]

    check('plan-record-count', len(plan) == count, 'plan=%d expected=%d' % (len(plan), count))
    check('one-command-line-per-record', len(command_lines) == count,
          'command lines=%d expected=%d' % (len(command_lines), count))
    check('timestamp-format', format_timestamp(SELF_TEST_TIME) == '05Dec2026.105203.987',
          format_timestamp(SELF_TEST_TIME))
    check('header-fixed-width', len(format_header(DEFAULT_FAKE_PID, SELF_TEST_TIME)) == COMMAND_COLUMN,
          'header length=%d' % len(format_header(DEFAULT_FAKE_PID, SELF_TEST_TIME)))

    column_ok = True
    shape_ok = True
    status_ok = True
    for record, line in zip(plan, command_lines):
        offset = len(record['pre_raw']) + COMMAND_COLUMN
        if line.find(record['command']) != offset:
            column_ok = False
        if not _SELF_TEST_RE.search(line):
            shape_ok = False
        if not line.endswith(format_status(record['status'])):
            status_ok = False
    check('command-text-fixed-column', column_ok,
          'expected command start at %d (+split filler)' % COMMAND_COLUMN)
    check('genesis-record-shape', shape_ok, _SELF_TEST_RE.pattern)
    check('status-suffix-present', status_ok)

    statuses = [record['status'] for record in plan]
    check('status-coverage',
         0 in statuses and any(value < 0 for value in statuses)
         and any(value > 0 for value in statuses),
         'statuses=%s' % (statuses,))

    bare_lines = [line for line in lines if line and line in RETURN_VALUES]
    check('bare-output-lines', bool(bare_lines),
          'bare lines=%r' % (bare_lines[:3],))
    check('bare-output-not-command', all(COMMAND_PREFIX not in line for line in bare_lines))

    long_records = [record for record in plan if len(record['command']) > 200]
    check('long-command-length', len(LONG_COMMAND) > 200 and bool(long_records),
          'LONG_COMMAND length=%d' % len(LONG_COMMAND))
    check('long-command-single-line',
          '\r' not in LONG_COMMAND and '\n' not in LONG_COMMAND)
    check('long-command-rendered', LONG_COMMAND in text)

    long_line = next((line for line in lines if LONG_COMMAND in line), None)
    expected_rows = 0
    if long_line is not None:
        expected_rows = (len(long_line) + width - 1) // width
    command_row_indices = [index for index, row in enumerate(rows)
                           if row.startswith(COMMAND_PREFIX)]
    long_row_index = None
    if count >= 2 and len(command_row_indices) >= count - 1:
        long_row_index = command_row_indices[count - 2]
    long_rows = []
    if long_row_index is not None and expected_rows:
        long_rows = rows[long_row_index:long_row_index + expected_rows]
    full_rows = [row for row in long_rows if len(row) == width]
    check('long-command-soft-wraps',
          long_line is not None and len(long_rows) == expected_rows
          and len(full_rows) >= 2,
          'width=%d rows=%d full=%d expected=%d'
          % (width, len(long_rows), len(full_rows), expected_rows))
    check('long-command-intact-after-joining',
          long_line is not None and ''.join(long_rows) == long_line)

    last = plan[-1]
    filler = last.get('pre_raw') or ''
    start_column = len(filler) % width
    check('split-filler-length', len(filler) == width - SPLIT_KEEP,
          'filler=%d expected=%d' % (len(filler), width - SPLIT_KEEP))
    check('split-token-crosses-wrap',
          start_column + len(COMMAND_PREFIX) > width,
          'start column=%d token=%d width=%d' % (start_column, len(COMMAND_PREFIX), width))

    split_row = None
    for index in range(len(rows) - 1):
        if rows[index].endswith('***') and rows[index + 1].startswith('****COMMAND'):
            split_row = index
            break
    check('split-token-in-simulated-rows', split_row is not None,
          'no row ended with *** followed by ****COMMAND')

    details = ['first record: ' + command_lines[0] if command_lines else 'no records']
    if long_rows:
        details.append('long record rows at width %d: %d rows (%d full-width, command %d chars)'
                       % (width, len(long_rows), len(full_rows), len(LONG_COMMAND)))
    if split_row is not None:
        details.append('split boundary: ...%r | %r...'
                       % (rows[split_row][-18:], rows[split_row + 1][:24]))
    return checks, details


def run_self_test(width=DEFAULT_WIDTH, records=DEFAULT_RECORDS):
    """Run the offline self-test, print a short report, return ``True`` on pass."""
    try:
        checks, details = _self_test_checks(width=width, records=records)
    except Exception as exc:  # pragma: no cover - defensive
        print('self-test: ERROR %s: %s' % (type(exc).__name__, exc))
        return False
    failed = [item for item in checks if not item[1]]
    for name, ok, detail in checks:
        if not ok:
            print('self-test: FAIL %s%s' % (name, (' (%s)' % detail) if detail else ''))
    for line in details:
        print('self-test: ' + line)
    print('self-test: %d checks, %d failed' % (len(checks), len(failed)))
    return not failed


# ---------------------------------------------------------------------------
# Real console window (Win32)
# ---------------------------------------------------------------------------
if os.name == 'nt':  # pragma: no cover - only exercised by real-console runs
    import ctypes
    import ctypes.wintypes as _wt

    _GENERIC_READ = 0x80000000
    _GENERIC_WRITE = 0x40000000
    _FILE_SHARE_READ = 0x00000001
    _FILE_SHARE_WRITE = 0x00000002
    _OPEN_EXISTING = 3
    _SW_SHOWNOACTIVATE = 4
    _WRITE_CHUNK = 1024
    _ENABLE_QUICK_EDIT_MODE = 0x0040
    _ENABLE_EXTENDED_FLAGS = 0x0080
    _INVALID_HANDLES = (None, 0, -1, ctypes.c_void_p(-1).value)

    class _COORD(ctypes.Structure):
        _fields_ = [('X', ctypes.c_short), ('Y', ctypes.c_short)]

    class _SMALL_RECT(ctypes.Structure):
        _fields_ = [('Left', ctypes.c_short), ('Top', ctypes.c_short),
                    ('Right', ctypes.c_short), ('Bottom', ctypes.c_short)]

    class _CONSOLE_SCREEN_BUFFER_INFO(ctypes.Structure):
        _fields_ = [('dwSize', _COORD),
                    ('dwCursorPosition', _COORD),
                    ('wAttributes', ctypes.c_ushort),
                    ('srWindow', _SMALL_RECT),
                    ('dwMaximumWindowSize', _COORD)]

    _CTRL_HANDLER = ctypes.WINFUNCTYPE(_wt.BOOL, _wt.DWORD)

    _KERNEL32 = ctypes.WinDLL('kernel32', use_last_error=True)
    _USER32 = ctypes.WinDLL('user32', use_last_error=True)

    _KERNEL32.FreeConsole.argtypes = []
    _KERNEL32.FreeConsole.restype = _wt.BOOL
    _KERNEL32.AllocConsole.argtypes = []
    _KERNEL32.AllocConsole.restype = _wt.BOOL
    _KERNEL32.GetConsoleWindow.argtypes = []
    _KERNEL32.GetConsoleWindow.restype = _wt.HWND
    _KERNEL32.SetConsoleTitleW.argtypes = [_wt.LPCWSTR]
    _KERNEL32.SetConsoleTitleW.restype = _wt.BOOL
    _KERNEL32.GetConsoleTitleW.argtypes = [_wt.LPWSTR, _wt.DWORD]
    _KERNEL32.GetConsoleTitleW.restype = _wt.DWORD
    _KERNEL32.GetConsoleScreenBufferInfo.argtypes = [
        _wt.HANDLE, ctypes.POINTER(_CONSOLE_SCREEN_BUFFER_INFO)]
    _KERNEL32.GetConsoleScreenBufferInfo.restype = _wt.BOOL
    _KERNEL32.SetConsoleScreenBufferSize.argtypes = [_wt.HANDLE, _COORD]
    _KERNEL32.SetConsoleScreenBufferSize.restype = _wt.BOOL
    _KERNEL32.SetConsoleWindowInfo.argtypes = [
        _wt.HANDLE, _wt.BOOL, ctypes.POINTER(_SMALL_RECT)]
    _KERNEL32.SetConsoleWindowInfo.restype = _wt.BOOL
    _KERNEL32.CreateFileW.argtypes = [
        _wt.LPCWSTR, _wt.DWORD, _wt.DWORD, _wt.LPVOID, _wt.DWORD, _wt.DWORD,
        _wt.HANDLE]
    _KERNEL32.CreateFileW.restype = _wt.HANDLE
    _KERNEL32.WriteConsoleW.argtypes = [
        _wt.HANDLE, _wt.LPCWSTR, _wt.DWORD, ctypes.POINTER(_wt.DWORD),
        _wt.LPVOID]
    _KERNEL32.WriteConsoleW.restype = _wt.BOOL
    _KERNEL32.CloseHandle.argtypes = [_wt.HANDLE]
    _KERNEL32.CloseHandle.restype = _wt.BOOL
    _KERNEL32.SetConsoleCtrlHandler.argtypes = [_CTRL_HANDLER, _wt.BOOL]
    _KERNEL32.SetConsoleCtrlHandler.restype = _wt.BOOL
    _KERNEL32.GetConsoleMode.argtypes = [_wt.HANDLE, ctypes.POINTER(_wt.DWORD)]
    _KERNEL32.GetConsoleMode.restype = _wt.BOOL
    _KERNEL32.SetConsoleMode.argtypes = [_wt.HANDLE, _wt.DWORD]
    _KERNEL32.SetConsoleMode.restype = _wt.BOOL
    _KERNEL32.FlushConsoleInputBuffer.argtypes = [_wt.HANDLE]
    _KERNEL32.FlushConsoleInputBuffer.restype = _wt.BOOL
    _USER32.ShowWindow.argtypes = [_wt.HWND, ctypes.c_int]
    _USER32.ShowWindow.restype = _wt.BOOL

    class WindowsConsole(object):
        """A console window owned by this process, plus a ``write`` sink."""

        def __init__(self, width=DEFAULT_WIDTH, title=DEFAULT_TITLE,
                     buffer_rows=DEFAULT_BUFFER_ROWS):
            self.width = int(width)
            self.title = str(title)
            self.buffer_rows = int(buffer_rows)
            self.handle = None
            self.hwnd = 0
            self.last_error = 0
            self.closed = False
            self.quick_edit_disabled = False
            self._ctrl_handler = None
            self.report = {}

        # -- helpers ---------------------------------------------------------
        def get_info(self):
            info = _CONSOLE_SCREEN_BUFFER_INFO()
            if not _KERNEL32.GetConsoleScreenBufferInfo(self.handle,
                                                        ctypes.byref(info)):
                raise ctypes.WinError(ctypes.get_last_error())
            return info

        def get_title(self):
            buffer = ctypes.create_unicode_buffer(1024)
            _KERNEL32.GetConsoleTitleW(buffer, 1024)
            return buffer.value

        def _disable_quick_edit(self):
            """Turn off QuickEdit on this console and drop pending input.

            A console in selection mode pauses output and blocks
            ``WriteConsoleW``; an unattended producer must not freeze because
            someone clicked in its window.
            """
            handle = _KERNEL32.CreateFileW(
                'CONIN$', _GENERIC_READ | _GENERIC_WRITE,
                _FILE_SHARE_READ | _FILE_SHARE_WRITE, None,
                _OPEN_EXISTING, 0, None)
            if handle is None or int(handle) in _INVALID_HANDLES:
                return False
            try:
                mode = _wt.DWORD(0)
                if not _KERNEL32.GetConsoleMode(handle, ctypes.byref(mode)):
                    return False
                new_mode = ((mode.value | _ENABLE_EXTENDED_FLAGS)
                            & ~_ENABLE_QUICK_EDIT_MODE)
                if not _KERNEL32.SetConsoleMode(handle, new_mode):
                    return False
                _KERNEL32.FlushConsoleInputBuffer(handle)
                return True
            finally:
                _KERNEL32.CloseHandle(handle)

        def _window_metrics(self, info):
            window = info.srWindow
            win_w = int(window.Right) - int(window.Left) + 1
            win_h = int(window.Bottom) - int(window.Top) + 1
            return win_w, win_h

        # -- lifecycle -------------------------------------------------------
        def open(self):
            """Allocate a fresh console window, resize it and return a report."""
            _KERNEL32.FreeConsole()
            if not _KERNEL32.AllocConsole():
                raise ctypes.WinError(ctypes.get_last_error())
            _KERNEL32.SetConsoleTitleW(self.title)
            handle = _KERNEL32.CreateFileW(
                'CONOUT$', _GENERIC_READ | _GENERIC_WRITE,
                _FILE_SHARE_READ | _FILE_SHARE_WRITE, None,
                _OPEN_EXISTING, 0, None)
            if handle is None or int(handle) in _INVALID_HANDLES:
                error = ctypes.get_last_error()
                _KERNEL32.FreeConsole()
                raise ctypes.WinError(error)
            self.handle = handle
            self.hwnd = _KERNEL32.GetConsoleWindow() or 0
            self.quick_edit_disabled = self._disable_quick_edit()
            self._apply_geometry()
            if self.hwnd:
                _USER32.ShowWindow(self.hwnd, _SW_SHOWNOACTIVATE)
            self.report = self._build_report()
            return self.report

        def _apply_geometry(self):
            target_w = max(1, min(self.width, 32767))
            info = self.get_info()
            win_w, win_h = self._window_metrics(info)
            if win_w > target_w:
                # The buffer cannot be narrower than the window: shrink the
                # viewport first, then the buffer.
                rect = _SMALL_RECT(0, 0, target_w - 1, max(0, win_h - 1))
                if not _KERNEL32.SetConsoleWindowInfo(self.handle, True,
                                                     ctypes.byref(rect)):
                    raise ctypes.WinError(ctypes.get_last_error())
                info = self.get_info()
                win_w, win_h = self._window_metrics(info)
            target_h = max(self.buffer_rows, win_h, int(info.dwSize.Y))
            if int(info.dwSize.X) != target_w or int(info.dwSize.Y) != target_h:
                if not _KERNEL32.SetConsoleScreenBufferSize(
                        self.handle, _COORD(target_w, target_h)):
                    raise ctypes.WinError(ctypes.get_last_error())
            # Best effort: make the visible viewport as wide as the buffer.
            info = self.get_info()
            win_w, win_h = self._window_metrics(info)
            max_w = int(info.dwMaximumWindowSize.X)
            want_w = min(target_w, max_w) if max_w > 0 else target_w
            want_w = min(want_w, int(info.dwSize.X))
            if want_w > win_w:
                rect = _SMALL_RECT(0, 0, want_w - 1,
                                   min(win_h, int(info.dwSize.Y)) - 1)
                _KERNEL32.SetConsoleWindowInfo(self.handle, True,
                                               ctypes.byref(rect))

        def _build_report(self):
            info = self.get_info()
            win_w, win_h = self._window_metrics(info)
            buffer_width = int(info.dwSize.X)
            buffer_height = int(info.dwSize.Y)
            return {
                'pid': os.getpid(),
                'hwnd': int(self.hwnd or 0),
                'title_requested': self.title,
                'title_actual': self.get_title(),
                'width_requested': int(self.width),
                'buffer_width': buffer_width,
                'buffer_height': buffer_height,
                'window_width': win_w,
                'window_height': win_h,
                'width_applied': buffer_width == int(self.width),
                'quick_edit_disabled': bool(self.quick_edit_disabled),
            }

        def install_ctrl_handler(self, callback):
            """Register a console control handler; *callback* gets the event id."""

            def _dispatch(ctrl_type):
                try:
                    callback(int(ctrl_type))
                except Exception:
                    pass
                return True

            self._ctrl_handler = _CTRL_HANDLER(_dispatch)
            if not _KERNEL32.SetConsoleCtrlHandler(self._ctrl_handler, True):
                raise ctypes.WinError(ctypes.get_last_error())
            return self._ctrl_handler

        # -- output ----------------------------------------------------------
        def write(self, text):
            if not text or self.handle is None:
                return
            for start in range(0, len(text), _WRITE_CHUNK):
                chunk = text[start:start + _WRITE_CHUNK]
                written = _wt.DWORD(0)
                ok = _KERNEL32.WriteConsoleW(
                    self.handle, chunk, len(chunk), ctypes.byref(written), None)
                if not ok:
                    error = ctypes.get_last_error()
                    self.last_error = error
                    if error in (0, 5, 6, 8):
                        # Console window closed (or detached) underneath us.
                        self.closed = True
                        return
                    raise ctypes.WinError(error)

        def close(self):
            handle, self.handle = self.handle, None
            try:
                if handle is not None and int(handle) not in _INVALID_HANDLES:
                    _KERNEL32.CloseHandle(handle)
            except Exception:
                pass
            try:
                _KERNEL32.FreeConsole()
            except Exception:
                pass


# ---------------------------------------------------------------------------
# Stream driver
# ---------------------------------------------------------------------------
def _note(message, quiet):
    if quiet:
        return
    try:
        sys.stderr.write('mock-console: %s\n' % message)
        sys.stderr.flush()
    except Exception:
        pass


def _sleep_until(target, stop, slice_seconds=0.05):
    """Sleep until ``time.monotonic() >= target``; ``False`` if stopped early."""
    while True:
        if stop['requested']:
            return False
        remaining = target - time.monotonic()
        if remaining <= 0:
            return True
        time.sleep(remaining if remaining < slice_seconds else slice_seconds)


def _wait_forever(stop):
    while not stop['requested']:
        time.sleep(0.2)


def build_parser():
    parser = argparse.ArgumentParser(
        prog='mock_genesis_console.py',
        description='Mock Genesis console producer: allocates its own console '
                    'window and writes synthetic get.exe command echoes.')
    parser.add_argument('--width', type=int, default=DEFAULT_WIDTH, metavar='N',
                        help='console buffer/window width in columns, which fixes '
                             'the soft-wrap points (default %(default)s)')
    parser.add_argument('--duration', type=float, default=DEFAULT_DURATION,
                        metavar='S',
                        help='keep the window alive this many seconds, then exit 0; '
                             '0 keeps it open until Ctrl+C (default %(default)s)')
    parser.add_argument('--interval', type=int, default=DEFAULT_INTERVAL_MS,
                        metavar='MS',
                        help='delay between records in milliseconds (default %(default)s)')
    parser.add_argument('--records', type=int, default=DEFAULT_RECORDS,
                        metavar='N',
                        help='number of COMMAND records to write (default %(default)s)')
    parser.add_argument('--title', default=DEFAULT_TITLE, metavar='T',
                        help='console window title marker (default %(default)s)')
    parser.add_argument('--quiet', action='store_true',
                        help='suppress diagnostics on stderr (console output is unchanged)')
    parser.add_argument('--self-test', action='store_true',
                        help='exercise the writer against an in-memory sink; '
                             'no console is allocated')
    parser.add_argument('--split-command', action='store_true',
                        help='deliberately split the COMMAND token across a '
                             'soft-wrap boundary on the last record')
    parser.add_argument('--status', dest='statuses', type=int, action='append',
                        metavar='CODE',
                        help='status code to cycle through; repeatable '
                             '(default %s)' % (STATUS_CYCLE,))
    parser.add_argument('--pid', type=int, default=DEFAULT_FAKE_PID, metavar='PID',
                        help='synthetic PID written into the records; this never '
                             'targets a real process (default %(default)s)')
    parser.add_argument('--buffer-rows', type=int, default=DEFAULT_BUFFER_ROWS,
                        metavar='N',
                        help='console buffer height in rows (default %(default)s)')
    return parser


def _validate_args(args):
    problems = []
    if args.width < 20:
        problems.append('--width must be >= 20 (soft-wrap must stay meaningful)')
    if args.records < 0:
        problems.append('--records must be >= 0')
    if args.interval < 0:
        problems.append('--interval must be >= 0')
    if args.duration < 0:
        problems.append('--duration must be >= 0')
    if args.buffer_rows < 50:
        problems.append('--buffer-rows must be >= 50')
    if args.pid <= 0:
        problems.append('--pid must be > 0')
    try:
        args.title.encode('utf-16-le')
    except Exception:
        problems.append('--title must be a Unicode string')
    return problems


def main(argv=None):
    args = build_parser().parse_args(argv)

    if args.self_test:
        return 0 if run_self_test(width=args.width, records=args.records) else 1

    problems = _validate_args(args)
    if problems:
        for problem in problems:
            _note('invalid argument: %s' % problem, args.quiet)
        return 2
    if os.name != 'nt':
        _note('a real console window requires Windows; run --self-test instead',
              args.quiet)
        return 3

    stop = {'requested': False, 'ctrl_type': None}

    def _request_stop(ctrl_type):
        stop['requested'] = True
        stop['ctrl_type'] = int(ctrl_type)

    plan = build_record_plan(records=args.records, statuses=args.statuses,
                             split_command=args.split_command, width=args.width)
    interval_seconds = max(0.0, args.interval / 1000.0)
    duration = max(0.0, float(args.duration))

    start = time.monotonic()
    deadline = (start + duration) if duration > 0 else None

    console = WindowsConsole(width=args.width, title=args.title,
                             buffer_rows=args.buffer_rows)
    try:
        report = console.open()
    except OSError as exc:
        _note('cannot allocate a console window: %s' % (exc,), args.quiet)
        return 3

    written = 0
    try:
        console.install_ctrl_handler(_request_stop)
        _note('pid=%d hwnd=%s title=%r buffer=%dx%d window=%dx%d '
              'width_requested=%d width_applied=%s quick_edit_disabled=%s'
              % (report['pid'], report['hwnd'], report['title_actual'],
                 report['buffer_width'], report['buffer_height'],
                 report['window_width'], report['window_height'],
                 report['width_requested'], report['width_applied'],
                 report['quick_edit_disabled']),
              args.quiet)
        _note('records=%d interval=%dms duration=%.2fs split=%s'
              % (len(plan), args.interval, duration, bool(args.split_command)),
              args.quiet)

        emitter = ConsoleEmitter(console.write, newline='\r\n')
        try:
            for record in plan:
                if stop['requested']:
                    break
                if deadline is not None and time.monotonic() >= deadline:
                    break
                emit_record(emitter, record, pid=args.pid)
                written += 1
                target = time.monotonic() + interval_seconds
                if deadline is not None:
                    target = min(target, deadline)
                if not _sleep_until(target, stop):
                    break
            else:
                # All records are out: hold the window open for --duration so
                # external readers can capture the buffer.
                if deadline is not None:
                    if not stop['requested']:
                        _sleep_until(deadline, stop)
                else:
                    _wait_forever(stop)
        except KeyboardInterrupt:
            stop['requested'] = True
    finally:
        elapsed = time.monotonic() - start
        _note('exiting: %d/%d records, %.2fs elapsed, ctrl_type=%s'
              % (written, len(plan), elapsed, stop['ctrl_type']), args.quiet)
        console.close()
    return 0


if __name__ == '__main__':
    sys.exit(main())
