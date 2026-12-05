#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Genesis console capture bridge: elevated JSONL tailer + low-integrity reader.

Why this module exists
----------------------
``AttachConsole`` needs a caller whose mandatory integrity level is at least the
console owner's.  Measured on this host (2026-12-05): Genesis ``get.exe`` runs
elevated (High integrity console), while the MCP server's ``.venv`` interpreter
carries a ``Low Mandatory Level`` label (inherited), so the server **and every
child it spawns** fail ``AttachConsole(15852)`` with ``WinError 5``
(``ERROR_ACCESS_DENIED``).  ``C:\\Python\\Python38\\python.exe`` (no label) can
attach and read fine.

The universal fix is a split with a file as the trust boundary:

* an **elevated tailer** (this module, ``--serve``) runs in one dedicated
  process, attached to the Genesis console, and appends parsed records as JSON
  Lines to a log file;
* the **low-integrity MCP server** only reads that file (``read_log``), which
  needs no console and no elevation at all.

That works on any machine regardless of which process started the server, and it
needs no child process for the capture path (a low-integrity child would fail
exactly like its parent).

Record assembly and parsing are **not** re-implemented here: the tailer drives
``genesis_console``'s own low-level row reader (``_open_console``,
``_read_rows``, ``_update_info``, ``_row_payload``) and its row/line primitives
(``_row_continues``, ``_line_is_open_command``, ``_read_banner``) plus
``parse_records``.  Only the plumbing (polling, diffing, JSONL writing, log
reading, CLI) is new.

Log format (JSON Lines, UTF-8, one object per record, LF terminator)
--------------------------------------------------------------------
::

    {"seq": 7, "ts_utc": "2026-12-05T03:16:20.123Z", "source": "bridge",
     "kind": "command", "timestamp": "05Dec2026.111620.100", "pid": 15852,
     "version": "03.05(187654)(05)", "command": "disp_on", "status": -1,
     "ok": null, "error_description": "...", "has_error": false,
     "error_lines": [], "warning_lines": [], "extra_lines": [],
     "bare_lines": [], "raw": "***********COMMAND ..."}

* ``seq`` is the producer's monotonic record number (1-based, continues after a
  restart, never reused inside one log file).  Use it as the ``since_seq``
  cursor; ``last_seq`` from :func:`read_log` is the value to pass back.
* ``ts_utc`` is when the producer wrote the line (UTC, milliseconds).
* ``source`` is always ``"bridge"`` here; it is not the ``genesis_console``
  ``source`` (``snapshot``/``monitor``/``parse``).
* every other key is the ``genesis_console.parse_records`` schema unchanged;
  ``ok`` stays ``null`` because the parenthesised console value is *not* a
  Genesis return code.
* ``truncated`` appears only when a field had to be clipped (``raw`` is capped
  at :data:`RAW_LIMIT` characters); the log is therefore JSON-safe and bounded.
* ``raw`` is written as UTF-8 (``ensure_ascii=False``), so CJK text survives
  round-trip; readers must open the file with ``encoding="utf-8"``.

Durability / resume
-------------------
Each line is written and flushed on its own.  A producer killed mid-write can
leave one truncated last line; it is harmless (``read_log`` skips it with a
warning) and the next start repairs the boundary by appending a newline before
writing.  Restart resumes ``seq`` from the last complete line and rebuilds the
consecutive-duplicate window from the last :data:`RESUME_TAIL_LINES` lines, so a
restarted tailer does not re-append the console tail it already captured.  Run
**one** tailer per log file: rotation renames the current file to ``.1`` and the
writer intentionally does not coordinate with a second producer.

Stopping
--------
The tailer polls for ``<log_path>.stop`` (see :func:`stop_path_for`); creating
that file makes it exit cleanly after the current poll.  That works across
integrity levels (a normal user can create the file, the elevated tailer reads
it) and needs no killing.  ``Ctrl+C`` reaches the tailer only while it is still
attached to its own console -- once attached to the Genesis console, use the stop
file or close its window and kill the printed PID.

Fallback rule
-------------
:func:`attach_or_bridge` uses the direct snapshot first.  It switches to the
bridge log **only** for an integrity/access failure, i.e. the error text matches
``WinError 5``, ``ERROR_ACCESS_DENIED``, ``AttachConsole``, or "access is
denied".  Any other failure (no target, timeout, console closed) is reported as
``mode='direct'`` and is not papered over with a possibly stale log.

Safety
------
Read-only: no COM/AUX command is sent, nothing is written to the console, no
child process is created, and no key is injected.  Console text is an
observation, not proof of data effects.  Importing this module is inert: no
attach, no thread, no file write, no dependency beyond the standard library and
``genesis_console`` (never ``server``, never ``psutil``).

The consumer is not a generic JSONL reader: :func:`read_log`/:func:`probe_log`
only open ``.jsonl``/``.log`` files under :func:`allowed_log_roots` (the
repository ``workspace/`` tree, ``%TEMP%`` and ``GENESIS_MCP_CONSOLE_LOG_DIR``),
with ``..`` and symlinks resolved before the containment test.

CLI (see ``--help``)::

    python genesis_console_bridge.py --serve --pid 15852 --log <path>
    python genesis_console_bridge.py --read --log <path> [--limit N]
                                     [--since-seq N] [--only-failures]
    python genesis_console_bridge.py --probe --log <path>
    python genesis_console_bridge.py --auto [--pid P]

Exit codes: ``--serve`` returns 0 on a clean stop (stop file, time limit, target
exited, Ctrl+C), 2 when the console cannot be attached, 3 when the log cannot be
written and 4 after repeated console read failures.  ``--read``/``--auto``
return 0 when the payload is usable, 1 otherwise; ``--probe`` returns 0 when the
log exists.  Argument errors are argparse's usual ``SystemExit(2)``.

Python 3.8 compatible, standard library only.
"""

from __future__ import annotations

import argparse
import collections
import datetime
import hashlib
import json
import math
import os
import re
import sys
import time

import genesis_console as gc

__all__ = ['serve', 'read_log', 'probe_log', 'attach_or_bridge', 'main',
           'start_command', 'stop_path_for']

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------
MODULE_NAME = 'genesis_console_bridge'
BRIDGE_SOURCE = 'bridge'
LAUNCHER_NAME = 'start_console_tailer.cmd'

REPO_DIR = os.path.dirname(os.path.abspath(__file__))
#: Default log: ``<repo>/workspace/reports/genesis-console.jsonl`` (git-ignored).
#: The launcher always passes ``--log`` explicitly; this is the fallback.
DEFAULT_LOG_PATH = os.path.join(REPO_DIR, 'workspace', 'reports',
                                'genesis-console.jsonl')

DEFAULT_POLL_MS = 300
MIN_POLL_MS = 50
MAX_POLL_MS = 60000
DEFAULT_TAIL_ROWS = 400
MIN_TAIL_ROWS = 1
MAX_TAIL_ROWS = gc.WINDOW_ROWS          # the row window genesis_console compares
DEFAULT_ROTATE_BYTES = 32 * 1024 * 1024
DEFAULT_READ_LIMIT = 50
MAX_READ_LIMIT = 2000
MAX_READ_FAILURES = 10                  # consecutive polls before --serve gives up

#: Field caps that keep one JSONL line small and JSON-safe.
RAW_LIMIT = 4096
FIELD_LIMIT = 2048
LIST_ITEM_LIMIT = 512
LIST_LIMIT = 20
LINE_LIMIT = 96 * 1024

#: Consecutive-duplicate window (fingerprints) and how much of the log tail is
#: rescanned on restart to rebuild it.
DEDUPE_WINDOW = 256
RESUME_TAIL_LINES = 512
TAIL_SCAN_BYTES = 256 * 1024

#: ``read_log``/``probe_log`` may only read bridge logs under the repository
#: ``workspace/`` tree, ``%TEMP%`` or an explicitly configured extra root.
CONSOLE_LOG_DIR_ENV = 'GENESIS_MCP_CONSOLE_LOG_DIR'
LOG_FILE_SUFFIXES = ('.jsonl', '.log')

#: Schema order of a record in the log (``genesis_console.parse_records``).
RECORD_KEYS = ('kind', 'timestamp', 'pid', 'version', 'command', 'status', 'ok',
               'error_description', 'has_error', 'error_lines', 'warning_lines',
               'extra_lines', 'bare_lines', 'raw')
LIST_KEYS = ('error_lines', 'warning_lines', 'extra_lines', 'bare_lines')
WRAPPER_KEYS = ('seq', 'ts_utc', 'source')

ONLY_FAILURES_MEANS = (
    'has_error is True (Genesis printed a console diagnostic after the record); '
    'the parenthesised console value is not a Genesis return code')

#: An integrity/access failure is the only reason to fall back to the log.
INTEGRITY_ERROR_RE = re.compile(
    r'(?:WinError\s+5\b'
    r'|ERROR_ACCESS_DENIED'
    r'|AttachConsole\b'
    r'|\baccess\s+is\s+denied\b'
    r'|\baccess\s+denied\b)',
    re.IGNORECASE)


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------
def _utc_text(timestamp=None):
    """UTC ISO-8601 text with milliseconds (``...Z``); never raises."""
    try:
        if timestamp is None:
            moment = datetime.datetime.now(datetime.timezone.utc)
        else:
            moment = datetime.datetime.fromtimestamp(float(timestamp),
                                                     datetime.timezone.utc)
    except (OverflowError, OSError, ValueError):
        moment = datetime.datetime.now(datetime.timezone.utc)
    return moment.isoformat(timespec='milliseconds').replace('+00:00', 'Z')


def _normalize_log_path(log_path):
    """Absolute log path; ``ValueError`` for anything that is not a path."""
    try:
        raw = os.fspath(log_path)
    except TypeError:
        raise ValueError('log_path must be a filesystem path')
    if isinstance(raw, bytes):
        raw = raw.decode('utf-8', 'replace')
    if not isinstance(raw, str) or not raw.strip():
        raise ValueError('log_path must be a non-empty filesystem path')
    return os.path.abspath(raw)


def stop_path_for(log_path):
    """Path of the stop file that makes a ``--serve`` tailer exit cleanly."""
    return _normalize_log_path(log_path) + '.stop'


# ---------------------------------------------------------------------------
# Read-path allowlist (the consumer must never be a generic JSONL reader)
# ---------------------------------------------------------------------------
def _resolved(root):
    """Normalised real path for containment tests; ``None`` when unusable."""
    try:
        return os.path.normcase(os.path.realpath(os.path.abspath(root)))
    except (OSError, ValueError, TypeError):
        return None


def allowed_log_roots():
    """Roots :func:`read_log`/:func:`probe_log` may read from.

    The defaults are the repository ``workspace/`` tree (which contains the
    default log directory) and this process's ``%TEMP%``.  Extra roots come
    from the ``GENESIS_MCP_CONSOLE_LOG_DIR`` environment variable: one or more
    directories separated by ``;`` (or the platform path separator).  Symlinks
    and ``..`` segments are resolved before containment is tested.
    """
    candidates = [os.path.join(REPO_DIR, 'workspace')]
    candidates.extend([os.environ.get('TEMP'), os.environ.get('TMP')])
    try:
        import tempfile
        # The directory tempfile actually uses; normally %TEMP%, but the
        # standard library falls back when that location is not writable.
        candidates.append(tempfile.gettempdir())
    except (OSError, ValueError):
        pass
    extra = os.environ.get(CONSOLE_LOG_DIR_ENV) or ''
    if extra:
        # ``;`` is always a separator; on POSIX the platform separator also is.
        separators = ';' if os.pathsep == ';' else ';' + os.pathsep
        pattern = '[' + re.escape(separators) + ']'
        candidates.extend(re.split(pattern, extra))
    roots = []
    for candidate in candidates:
        candidate = (candidate or '').strip().strip('"').strip("'")
        if not candidate:
            continue
        resolved = _resolved(candidate)
        if resolved and resolved not in roots:
            roots.append(resolved)
    return roots


def _log_path_error(path):
    """Why *path* may not be read, or ``None`` when it is an allowed log."""
    text = str(path)
    if not text.lower().endswith(LOG_FILE_SUFFIXES):
        return ('log_path must name a bridge log ending with %s: %s; only the '
                'directories in %s can be added to the read path'
                % (' or '.join(LOG_FILE_SUFFIXES), text, CONSOLE_LOG_DIR_ENV))
    resolved = _resolved(text)
    if resolved is None:
        return 'log_path is not a usable filesystem path: %r' % (text,)
    roots = allowed_log_roots()
    for root in roots:
        prefix = root if root.endswith(os.sep) else root + os.sep
        if resolved == root or resolved.startswith(prefix):
            return None
    return ('log_path %s is outside the allowed bridge-log roots (%s); set %s to '
            'one or more directories (separated by %s or ";") to allow it'
            % (text, ', '.join(roots) or 'none', CONSOLE_LOG_DIR_ENV, os.pathsep))


def _log_path_hint():
    return ('The bridge reader only accepts .jsonl/.log files under the repository '
            'workspace/ tree, %%TEMP%%, or a directory listed in %s.'
            % CONSOLE_LOG_DIR_ENV)


def validate_log_path(log_path):
    """Return the absolute path when it is an allowed bridge log.

    Raises ``ValueError`` naming :data:`CONSOLE_LOG_DIR_ENV` for a path outside
    :func:`allowed_log_roots`, without a ``.jsonl``/``.log`` suffix, or with a
    ``..``/symlink escape.  The MCP server calls this so a rejected path fails
    at the tool boundary; :func:`read_log`/:func:`probe_log` apply the same rule
    but return a structured ``{'ok': False, 'error', 'hint'}`` instead.
    """
    path = _normalize_log_path(log_path)
    try:
        is_directory = os.path.isdir(path)
    except (OSError, ValueError):
        is_directory = False
    if is_directory:
        raise ValueError('log_path is a directory, not a bridge log file: %s' % path)
    error = _log_path_error(path)
    if error is not None:
        raise ValueError(error)
    return path


def _reader_log_path(log_path):
    """``(path, error)`` for read_log()/probe_log(); non-path arguments raise.

    A string that is empty, contains NUL or is otherwise unusable becomes a
    structured error instead of an exception, so the documented "never raises"
    contract holds for every value a caller can pass as a path.  A non-string
    (``None``, ``42``) remains a ``ValueError`` because that is a type error.
    """
    if isinstance(log_path, bytes):
        log_path = log_path.decode('utf-8', 'replace')
    if isinstance(log_path, str):
        if not log_path.strip():
            return '', 'log_path must be a non-empty filesystem path'
        try:
            path = _normalize_log_path(log_path)
        except (OSError, ValueError) as exc:
            return log_path, str(exc)
    else:
        path = _normalize_log_path(log_path)          # raises for non-paths
    try:
        if os.path.isdir(path):
            return path, 'log_path is a directory, not a bridge log file: %s' % path
    except (OSError, ValueError):
        pass
    return path, _log_path_error(path)


def _coerce_int(value, minimum, maximum, name):
    """Integer validated and clamped into ``[minimum, maximum]``."""
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError('%s must be an integer' % name)
    return max(minimum, min(maximum, value))


def _validate_limit(limit):
    if isinstance(limit, bool) or not isinstance(limit, int) or \
            not 1 <= limit <= MAX_READ_LIMIT:
        raise ValueError('limit must be between 1 and %d' % MAX_READ_LIMIT)


def _validate_since_seq(since_seq):
    if since_seq is None:
        return
    if isinstance(since_seq, bool) or not isinstance(since_seq, int) or since_seq < 0:
        raise ValueError('since_seq must be a non-negative integer or None')


def _validate_bool(value, name):
    if not isinstance(value, bool):
        raise ValueError('%s must be a boolean' % name)


def _json_safe(value, depth=0):
    """Return JSON-serialisable data: no bytes, no tuples, no NaN/Infinity."""
    if value is None or isinstance(value, str):
        return value
    if isinstance(value, bool):
        return value
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, bytes):
        return value.decode('utf-8', 'replace')
    if isinstance(value, (list, tuple, set, frozenset)):
        if depth >= 4:
            return str(value)
        return [_json_safe(item, depth + 1) for item in list(value)[:LIST_LIMIT]]
    if isinstance(value, dict):
        if depth >= 4:
            return str(value)
        items = list(value.items())[:LIST_LIMIT]
        return dict((str(key), _json_safe(item, depth + 1)) for key, item in items)
    return str(value)


def _clip(text, limit):
    """``(text, clipped)``; only strings are clipped."""
    if not isinstance(text, str):
        return text, False
    if len(text) <= limit:
        return text, False
    return text[:limit], True


def _bounded_record(record):
    """Bound one parsed record for the log; ``(payload, truncated)``.

    ``raw`` is capped at :data:`RAW_LIMIT`; every other string at
    :data:`FIELD_LIMIT`; list fields keep at most :data:`LIST_LIMIT` items of at
    most :data:`LIST_ITEM_LIMIT` characters.  Values are converted with
    :func:`_json_safe` first, so no bytes or tuples can reach ``json.dumps``.
    """
    payload = {}
    truncated = False
    for key, value in (record or {}).items():
        if key in WRAPPER_KEYS:
            continue
        if isinstance(value, (list, tuple)):
            items = []
            for item in list(value)[:LIST_LIMIT]:
                item = _json_safe(item)
                if isinstance(item, str):
                    item, clipped = _clip(item, LIST_ITEM_LIMIT)
                    truncated = truncated or clipped
                items.append(item)
            if len(value) > LIST_LIMIT:
                truncated = True
            payload[key] = items
            continue
        value = _json_safe(value)
        value, clipped = _clip(value, RAW_LIMIT if key == 'raw' else FIELD_LIMIT)
        truncated = truncated or clipped
        payload[key] = value
    return payload, truncated


def _fingerprint(fields):
    """Stable hash of the record fields (no ``seq``/``ts_utc``/``source``)."""
    body = dict((key, fields.get(key)) for key in RECORD_KEYS if key in fields)
    canonical = json.dumps(body, sort_keys=True, ensure_ascii=False,
                           allow_nan=False)
    return hashlib.sha256(canonical.encode('utf-8')).hexdigest()


def _line_text(line):
    """Serialise one log line, clipping further if it would exceed the cap.

    With the field caps in :func:`_bounded_record` this is only a belt-and-braces
    guard; the reductions below always terminate because every step strictly
    shrinks the payload (4 Ki raw -> 1 Ki -> empty -> list fields emptied).
    """
    text = json.dumps(line, ensure_ascii=False, allow_nan=False)
    if len(text) <= LINE_LIMIT:
        return text
    raw = line.get('raw')
    if isinstance(raw, str) and len(raw) > 1024:
        line['raw'] = raw[:1024]
        line['truncated'] = True
        return _line_text(line)
    if any(line.get(key) for key in LIST_KEYS):
        for key in LIST_KEYS:
            if key in line:
                line[key] = []
        line['truncated'] = True
        return _line_text(line)
    if raw:
        line['raw'] = ''
        line['truncated'] = True
        return _line_text(line)
    return text


# ---------------------------------------------------------------------------
# JSONL writer (producer side)
# ---------------------------------------------------------------------------
class _LogWriteError(RuntimeError):
    """The log could not be written; ``--serve`` stops instead of losing data."""


def _read_tail_bytes(path, max_bytes):
    try:
        with open(path, 'rb') as handle:
            handle.seek(0, os.SEEK_END)
            size = handle.tell()
            handle.seek(max(0, size - int(max_bytes)))
            return handle.read()
    except OSError:
        return b''


def _tail_payloads(path, max_lines=RESUME_TAIL_LINES,
                   max_bytes=TAIL_SCAN_BYTES):
    """Parse the last *max_lines* JSON objects of *path*; ``[]`` on any error."""
    data = _read_tail_bytes(path, max_bytes)
    if not data:
        return []
    text = data.decode('utf-8', 'replace')
    lines = text.split('\n')
    if len(data) >= int(max_bytes) and lines:
        lines = lines[1:]                     # first line may be cut in half
    payloads = []
    for line in lines[-int(max_lines):]:
        line = line.strip()
        if not line:
            continue
        try:
            payload = json.loads(line)
        except ValueError:
            continue
        if isinstance(payload, dict):
            payloads.append(payload)
    return payloads


def _last_payload(path):
    payloads = _tail_payloads(path, max_lines=8, max_bytes=64 * 1024)
    return payloads[-1] if payloads else None


def _repair_tail(path):
    """Append the missing newline after a truncated last line; ``True`` if fixed."""
    try:
        size = os.path.getsize(path)
        if size <= 0:
            return False
        with open(path, 'rb') as handle:
            handle.seek(-1, os.SEEK_END)
            if handle.read(1) == b'\n':
                return False
        with open(path, 'ab') as handle:
            handle.write(b'\n')
        return True
    except OSError:
        return False


class _JsonlWriter(object):
    """Append-only JSONL writer with resume, dedupe, flush-per-line and rotation."""

    def __init__(self, log_path, rotate_bytes=DEFAULT_ROTATE_BYTES):
        self.log_path = _normalize_log_path(log_path)
        self.rotate_bytes = max(0, int(rotate_bytes))
        self.seq = 0
        self.records_written = 0
        self.duplicates_skipped = 0
        self.rotations = 0
        self.repaired_tail = False
        self.resumed_from = 0
        self._handle = None
        self._size = 0
        self._recent = collections.deque(maxlen=DEDUPE_WINDOW)
        self._recent_set = set()

    # -- lifecycle ---------------------------------------------------------
    def open(self):
        directory = os.path.dirname(self.log_path)
        if directory and not os.path.isdir(directory):
            os.makedirs(directory, exist_ok=True)
        self.repaired_tail = _repair_tail(self.log_path)
        payloads = _tail_payloads(self.log_path)
        last_seq = 0
        for payload in payloads:
            seq = payload.get('seq')
            if isinstance(seq, int) and not isinstance(seq, bool) and seq > last_seq:
                last_seq = seq
        if not last_seq:
            backup = self.log_path + '.1'
            if os.path.isfile(backup):
                for payload in _tail_payloads(backup):
                    seq = payload.get('seq')
                    if isinstance(seq, int) and not isinstance(seq, bool) and seq > last_seq:
                        last_seq = seq
        self.seq = last_seq
        self.resumed_from = last_seq
        for payload in payloads[-DEDUPE_WINDOW:]:
            self._remember(_fingerprint(payload))
        self._open_handle()
        return self

    def _open_handle(self):
        self._handle = open(self.log_path, 'a', encoding='utf-8', newline='\n')
        try:
            self._size = os.path.getsize(self.log_path)
        except OSError:
            self._size = 0

    def close(self):
        handle, self._handle = self._handle, None
        if handle is not None:
            try:
                handle.flush()
            except (OSError, ValueError):
                pass
            try:
                handle.close()
            except (OSError, ValueError):
                pass

    # -- writing -----------------------------------------------------------
    def _remember(self, fingerprint):
        if len(self._recent) == self._recent.maxlen:
            evicted = self._recent[0]
            if evicted not in list(self._recent)[1:]:
                self._recent_set.discard(evicted)
        self._recent.append(fingerprint)
        self._recent_set.add(fingerprint)

    def append(self, record):
        """Append one record; ``None`` when it was a duplicate of a recent one."""
        payload, truncated = _bounded_record(record)
        candidate = self.seq + 1
        line = collections.OrderedDict()
        line['seq'] = candidate
        line['ts_utc'] = _utc_text()
        line['source'] = BRIDGE_SOURCE
        for key in RECORD_KEYS:
            if key in payload:
                line[key] = payload[key]
        for key in payload:
            if key not in RECORD_KEYS:
                line[key] = payload[key]
        if truncated:
            line['truncated'] = True
        text = _line_text(line)
        fingerprint = _fingerprint(line)
        if fingerprint in self._recent_set:
            self.duplicates_skipped += 1
            return None
        encoded = (text + '\n').encode('utf-8')
        self._rotate_if_needed(len(encoded))
        handle = self._handle
        if handle is None:
            raise _LogWriteError('the log file is not open')
        try:
            handle.write(text + '\n')
            handle.flush()
        except (OSError, ValueError) as exc:
            raise _LogWriteError('writing %s failed: %s' % (self.log_path, exc))
        self._size += len(encoded)
        self.seq = candidate
        self.records_written += 1
        self._remember(fingerprint)
        return line

    def _rotate_if_needed(self, incoming):
        limit = self.rotate_bytes
        if limit <= 0 or self._size <= 0 or self._size + incoming <= limit:
            return
        handle, self._handle = self._handle, None
        if handle is not None:
            try:
                handle.flush()
            except (OSError, ValueError):
                pass
            try:
                handle.close()
            except (OSError, ValueError):
                pass
        backup = self.log_path + '.1'
        try:
            os.replace(self.log_path, backup)
        except OSError:
            # Keep appending to the same file rather than losing records.
            self._open_handle()
            return
        self.rotations += 1
        self._open_handle()

    def stats(self):
        return {'log_path': self.log_path, 'seq': self.seq,
                'resumed_from': self.resumed_from,
                'records_written': self.records_written,
                'duplicates_skipped': self.duplicates_skipped,
                'rotations': self.rotations, 'size_bytes': self._size,
                'repaired_tail': self.repaired_tail}


# ---------------------------------------------------------------------------
# Row -> logical-line assembly across polls (reuses genesis_console primitives)
# ---------------------------------------------------------------------------
class _RowAssembler(object):
    """Turn physical console rows into complete logical lines across polls.

    This is the same state machine ``genesis_console._Monitor._ingest`` uses
    (``_row_continues`` / ``_line_is_open_command`` / a held-back trailing
    banner), minus the ring buffer, so a record split across two polls is joined
    and never parsed twice.
    """

    def __init__(self):
        self._pending = None
        self._open_command = False
        self._carry = ''

    def reset(self):
        self._pending = None
        self._open_command = False
        self._carry = ''

    @property
    def partial(self):
        return bool(self._carry or self._pending)

    def feed(self, rows):
        lines = []
        for row in rows or []:
            if not isinstance(row, dict):
                continue
            text = row.get('s', '')
            if self._pending is None:
                self._pending = text
            else:
                self._pending += text
            if not gc._row_continues(self._pending, row, self._open_command):
                line = self._pending.rstrip()
                if line.strip():
                    lines.append(line)
                    self._open_command = gc._line_is_open_command(line)
                self._pending = None
        if self._carry:
            lines.insert(0, self._carry)
            self._carry = ''
        # A trailing banner is not a complete record: its payload arrives in the
        # next poll.  Hold it back instead of emitting a command with no command.
        if lines and gc._read_banner(lines[-1])[0] is not None:
            self._carry = lines.pop()
        return lines


# ---------------------------------------------------------------------------
# Live console source (attach + incremental read, in *this* process)
# ---------------------------------------------------------------------------
class _LiveConsoleSource(object):
    """Attach once and hand the producer only the rows that appeared since.

    Must only be constructed by the elevated tailer: ``genesis_console``
    deliberately never attaches in an importing process, and attaching here
    destroys this process's own console association (which is why the tailer
    writes its output through the log file, not through the console).
    """

    def __init__(self, pid=None, title='', tail_rows=DEFAULT_TAIL_ROWS):
        self.pid = pid
        self.title = title
        self.window = max(1, min(int(tail_rows), MAX_TAIL_ROWS))
        self.process = None
        self.console_title = ''
        self.width = 0
        self.height = 0
        self._state = None
        self._prev = None
        self._prev_top = 0
        self._prev_count = 0

    # -- lifecycle ---------------------------------------------------------
    def open(self):
        candidate, error, hint = gc._resolve_console_target(self.pid, self.title)
        if candidate is None:
            return {'ok': False, 'error': error, 'hint': hint}
        state, error = gc._open_console(candidate['pid'])
        if state is None:
            return {'ok': False, 'error': error,
                    'hint': ('AttachConsole needs a caller at least as privileged as the '
                             'console owner: start the tailer from an elevated shell with '
                             'C:\\Python\\Python38\\python.exe (see %s).' % LAUNCHER_NAME)}
        self._state = state
        self.pid = candidate['pid']
        self.process = candidate.get('process') or '?'
        self.console_title = gc._console_title() or candidate.get('title') or ''
        self.width = state.width
        self.height = state.height
        window = self._read_window()
        if window is None:
            self.close()
            return {'ok': False,
                    'error': 'reading the console screen buffer failed',
                    'hint': 'The console may have been closed or resized.'}
        self._remember(window)
        return {'ok': True, 'pid': self.pid, 'process': self.process,
                'title': self.console_title, 'width': self.width,
                'height': self.height, 'cursor': state.cursor,
                'rows': [gc._row_payload(row, self.width) for row in window[0]],
                'resync': True}

    def close(self):
        state, self._state = self._state, None
        if state is not None:
            try:
                gc._close_console(state)
            except Exception:
                pass

    # -- reading -----------------------------------------------------------
    def _read_window(self):
        if self._state is None or not gc._update_info(self._state):
            return None
        state = self._state
        self.width = state.width
        self.height = state.height
        bottom = max(0, state.cursor - 1)
        top = max(0, bottom - self.window + 1)
        count = bottom - top + 1
        rows = gc._read_rows(state.handle, state.width, top, count)
        if rows is None:
            return None
        return rows, top, count

    def _remember(self, window):
        rows, top, count = window
        self._prev = rows
        self._prev_top = top
        self._prev_count = count

    def poll(self):
        window = self._read_window()
        if window is None:
            return {'ok': False,
                    'error': 'the console is no longer readable (get.exe may have exited)'}
        current, top, count = window
        if count == self._prev_count and current == self._prev:
            return {'ok': True, 'rows': [], 'resync': False,
                    'cursor': self._state.cursor}
        new_rows = []
        resync = False
        if count > self._prev_count and top == self._prev_top:
            new_rows = current[self._prev_count:]
        elif count == self._prev_count:
            delta = top - self._prev_top
            if delta > 0:
                new_rows = current[count - min(delta, count):]
            elif delta < 0:
                new_rows = current
                resync = True
            else:
                shift = 0
                for step in range(1, count):
                    if current[:count - step] == self._prev[step:]:
                        shift = step
                        break
                if shift:
                    new_rows = current[count - shift:]
        else:
            new_rows = current
            resync = True
        self._remember(window)
        return {'ok': True,
                'rows': [gc._row_payload(row, self.width) for row in new_rows],
                'resync': resync, 'cursor': self._state.cursor}

    def alive(self):
        state = self._state
        if state is None:
            return False
        try:
            return gc._process_alive(state.pid)
        except Exception:
            return False


# ---------------------------------------------------------------------------
# Producer: serve()
# ---------------------------------------------------------------------------
def _stderr(text):
    try:
        sys.stderr.write('genesis_console_bridge: %s\n' % text)
        sys.stderr.flush()
    except Exception:
        pass


def _stdout(text):
    try:
        sys.stdout.write(text + '\n')
        sys.stdout.flush()
    except Exception:
        pass


def _sleep(seconds, stop_event):
    """Sleep *seconds*; ``False`` when a stop was requested meanwhile."""
    if stop_event is not None:
        try:
            return not stop_event.wait(seconds)
        except Exception:
            pass
    time.sleep(seconds)
    return True


def _consume_stop_file(stop_path):
    if not stop_path:
        return False
    try:
        if not os.path.exists(stop_path):
            return False
    except OSError:
        return False
    try:
        os.remove(stop_path)
    except OSError:
        pass
    return True


def serve(pid=None, title='', log_path=DEFAULT_LOG_PATH, poll_ms=DEFAULT_POLL_MS,
          tail_rows=DEFAULT_TAIL_ROWS, rotate_bytes=DEFAULT_ROTATE_BYTES,
          max_seconds=0.0, max_polls=0, stop_event=None, stop_path=None,
          source=None):
    """Run the elevated JSONL tailer (long-running) and return an exit code.

    Attaches to the Genesis console **in this process** (the elevated one; no
    child is spawned, because a low-integrity child would be denied exactly like
    its parent), polls the console tail every *poll_ms*, parses new records with
    ``genesis_console.parse_records`` and appends them to *log_path* as JSON
    Lines.  Consecutive duplicates are skipped; ``seq`` resumes from the log tail
    after a restart; each line is flushed on its own.

    *source* is an injection point for offline tests (any object with
    ``open()``/``poll()``/``alive()``/``close()``); it defaults to
    :class:`_LiveConsoleSource`.  *max_seconds* / *max_polls* / *stop_event* /
    *stop_path* bound the run; ``serve()`` never raises for expected failures.
    """
    gc._validate_pid(pid)
    title = gc._validate_title(title)
    poll_ms = _coerce_int(poll_ms, MIN_POLL_MS, MAX_POLL_MS, 'poll_ms')
    tail_rows = _coerce_int(tail_rows, MIN_TAIL_ROWS, MAX_TAIL_ROWS, 'tail_rows')
    if isinstance(rotate_bytes, bool) or not isinstance(rotate_bytes, int):
        raise ValueError('rotate_bytes must be an integer')
    rotate_bytes = max(0, rotate_bytes)
    if isinstance(max_polls, bool) or not isinstance(max_polls, int) or max_polls < 0:
        raise ValueError('max_polls must be a non-negative integer')
    if isinstance(max_seconds, bool) or \
            not isinstance(max_seconds, (int, float)) or \
            not math.isfinite(float(max_seconds)) or max_seconds < 0:
        raise ValueError('max_seconds must be a non-negative finite number')

    path = _normalize_log_path(log_path)
    stop_file = stop_path_for(path) if stop_path is None else _normalize_log_path(stop_path)
    # A stale stop file from a previous run must not end this one immediately.
    if _consume_stop_file(stop_file):
        _stderr('removed a stale stop file: %s' % stop_file)
    if source is None:
        source = _LiveConsoleSource(pid=pid, title=title, tail_rows=tail_rows)

    try:
        opened = source.open()
    except Exception as exc:                       # pragma: no cover - defensive
        _stderr('opening the console failed: %s: %s' % (type(exc).__name__, exc))
        return 2
    if not opened or not opened.get('ok'):
        error = (opened or {}).get('error') or 'the console could not be opened'
        hint = (opened or {}).get('hint') or ''
        _stderr('%s' % error)
        if hint:
            _stderr('hint: %s' % hint)
        return 2

    writer = _JsonlWriter(path, rotate_bytes=rotate_bytes)
    try:
        writer.open()
    except OSError as exc:
        _stderr('cannot write the log %s: %s' % (path, exc))
        try:
            source.close()
        except Exception:
            pass
        return 3

    poll_seconds = poll_ms / 1000.0
    assembler = _RowAssembler()
    started = time.monotonic()
    deadline = (started + float(max_seconds)) if float(max_seconds) > 0 else None
    polls = 0
    read_failures = 0
    last_alive_check = started
    alive = True
    exit_code = 0

    _stderr('serving pid=%s process=%s title=%r log=%s poll_ms=%d tail_rows=%d'
            % (opened.get('pid'), opened.get('process'), opened.get('title'),
               path, poll_ms, tail_rows))

    def consume(rows, resync):
        if resync:
            assembler.reset()
        lines = assembler.feed(rows)
        if not lines:
            return
        for record in gc.parse_records(lines):
            writer.append(record)

    try:
        if opened.get('rows'):
            consume(opened.get('rows'), True)
        while True:
            if stop_event is not None and stop_event.is_set():
                break
            if deadline is not None and time.monotonic() >= deadline:
                break
            if max_polls and polls >= max_polls:
                break
            if _consume_stop_file(stop_file):
                _stderr('stop file found: %s' % stop_file)
                break

            poll = source.poll()
            polls += 1
            if not poll or not poll.get('ok'):
                read_failures += 1
                _stderr('read failure %d: %s'
                        % (read_failures, (poll or {}).get('error') or 'unknown'))
                try:
                    alive = bool(source.alive())
                except Exception:
                    alive = False
                last_alive_check = time.monotonic()
                if not alive:
                    _stderr('the target console went away; stopping')
                    break
                if read_failures >= MAX_READ_FAILURES:
                    _stderr('giving up after %d consecutive read failures' % read_failures)
                    exit_code = 4
                    break
                if not _sleep(poll_seconds, stop_event):
                    break
                continue
            read_failures = 0
            consume(poll.get('rows') or [], bool(poll.get('resync')))
            now = time.monotonic()
            if now - last_alive_check >= 1.0:
                last_alive_check = now
                try:
                    alive = bool(source.alive())
                except Exception:
                    alive = False
                if not alive:
                    _stderr('get.exe exited; stopping after the last captured record')
                    break
            if not _sleep(poll_seconds, stop_event):
                break
    except KeyboardInterrupt:
        _stderr('interrupted')
        exit_code = 0
    except _LogWriteError as exc:
        _stderr('%s' % exc)
        exit_code = 3
    finally:
        try:
            source.close()
        except Exception:
            pass
        stats = writer.stats()
        writer.close()
        _stderr('stopped: polls=%d records=%d duplicates=%d seq=%d rotations=%d log=%s'
                % (polls, stats['records_written'], stats['duplicates_skipped'],
                   stats['seq'], stats['rotations'], path))
    return exit_code


# ---------------------------------------------------------------------------
# Consumer: read_log() / probe_log()
# ---------------------------------------------------------------------------
def read_log(log_path, limit=DEFAULT_READ_LIMIT, since_seq=None,
             only_failures=False, include_raw=False, poll_ms=DEFAULT_POLL_MS):
    """Read the bridge log and return the last *limit* matching records.

    Works at any integrity level: it only opens the file (``encoding="utf-8"``,
    so CJK survives) and never touches a console.  The returned dict always has
    ``ok``, ``log_path``, ``records``, ``count``, ``last_seq``,
    ``stale_seconds``, ``age_note`` and ``warnings``.

    Tolerated: a missing file (``ok: False`` + ``hint``), a truncated last line
    and unreadable lines (skipped with a warning).  *since_seq* keeps records
    with ``seq > since_seq``; *only_failures* keeps ``has_error is True`` (never
    a ``status != 0`` test).  *stale_seconds* is the age of the file's last
    write; ``age_note`` explains it when it exceeds three polls, but an idle
    Genesis console also produces no line, so it is not proof of a dead tailer.

    Only bridge logs under ``allowed_log_roots()`` (the repository
    ``workspace/`` tree, ``%TEMP%`` and ``GENESIS_MCP_CONSOLE_LOG_DIR``) with a
    ``.jsonl``/``.log`` suffix are readable; any other path returns the same
    structured ``ok: False`` payload naming that environment variable.  A
    non-string path (``None``, ``42``) raises ``ValueError``, while an unusable
    string (empty, NUL, a directory) returns ``ok: False`` + ``error`` instead.
    """
    path, path_error = _reader_log_path(log_path)
    _validate_limit(limit)
    _validate_since_seq(since_seq)
    _validate_bool(only_failures, 'only_failures')
    _validate_bool(include_raw, 'include_raw')
    poll_ms = _coerce_int(poll_ms, MIN_POLL_MS, MAX_POLL_MS, 'poll_ms')

    result = {'ok': False, 'log_path': path, 'records': [], 'count': 0,
              'last_seq': 0, 'stale_seconds': None, 'age_note': None,
              'warnings': [], 'exists': False, 'size_bytes': 0,
              'only_failures_means': ONLY_FAILURES_MEANS,
              'console_status_note': gc.CONSOLE_STATUS_NOTE,
              'warning': gc.WARNING_TEXT}
    if path_error is not None:
        result.update(error=path_error, warnings=[path_error],
                      hint=_log_path_hint())
        return result
    try:
        stat = os.stat(path)
    except (OSError, ValueError):
        result['warnings'] = ['no bridge log exists at %s' % path]
        result['hint'] = start_command(path)
        return result
    result['exists'] = True
    result['size_bytes'] = int(stat.st_size)

    matched = collections.deque(maxlen=limit)
    last_seq = 0
    invalid_lines = 0
    first_invalid = None
    truncated_tail = False
    line_count = 0
    try:
        handle = open(path, 'r', encoding='utf-8', errors='replace', newline='')
    except (OSError, ValueError) as exc:
        result['warnings'] = ['cannot read %s: %s' % (path, exc)]
        result['hint'] = ('Check the file permissions; the log is written by the elevated '
                          'tailer and read-only here.')
        return result
    try:
        for raw in handle:
            line_count += 1
            stripped = raw.rstrip('\r\n')
            if not stripped.strip():
                continue
            try:
                payload = json.loads(stripped)
            except ValueError:
                invalid_lines += 1
                if first_invalid is None:
                    first_invalid = (line_count, stripped[:120])
                if not raw.endswith(('\n', '\r')):
                    truncated_tail = True
                continue
            if not isinstance(payload, dict):
                invalid_lines += 1
                continue
            seq = payload.get('seq')
            if isinstance(seq, int) and not isinstance(seq, bool) and seq > last_seq:
                last_seq = seq
            if since_seq is not None and not (isinstance(seq, int) and
                                              not isinstance(seq, bool) and
                                              seq > since_seq):
                continue
            if only_failures and payload.get('has_error') is not True:
                continue
            matched.append(payload)
    except OSError as exc:
        result['warnings'] = ['reading %s failed: %s' % (path, exc)]
        return result
    finally:
        handle.close()

    records = [dict(payload) for payload in matched]
    if not include_raw:
        for record in records:
            record.pop('raw', None)

    stale_seconds = max(0.0, time.time() - stat.st_mtime)
    stale_after = 3.0 * (poll_ms / 1000.0)
    age_note = None
    if stale_seconds > stale_after:
        age_note = ('no log line was written for %.1f s, which is more than 3 x poll '
                    '(%.0f ms = %.1f s): the tailer may be stopped, blocked, or simply '
                    'idle because Genesis printed nothing new; run --probe %s and check '
                    'the elevated tailer window'
                    % (stale_seconds, poll_ms, stale_after, path))
    warnings = []
    if invalid_lines:
        warnings.append('%d unreadable log line(s) were skipped (first at line %d: %r)'
                        % (invalid_lines, first_invalid[0], first_invalid[1]))
    if truncated_tail:
        warnings.append('the last log line is incomplete (the tailer was probably '
                        'interrupted mid-write); that line was skipped')
    if not records:
        if since_seq is not None or only_failures:
            warnings.append('no record matched the requested filters (last_seq=%d)'
                            % last_seq)
        elif result['size_bytes'] == 0:
            warnings.append('the log file exists but is empty; the tailer has not '
                            'written a record yet')
        else:
            warnings.append('the log contains no usable record')

    result.update(ok=True, records=records, count=len(records), last_seq=last_seq,
                  stale_seconds=round(stale_seconds, 3), age_note=age_note,
                  warnings=warnings, line_count=line_count)
    return result


def probe_log(log_path):
    """Tiny log status: exists/size/mtime/last_seq/last_ts; never raises.

    Applies the same :func:`validate_log_path` allowlist as :func:`read_log`:
    a disallowed path returns ``ok: False`` with ``error``/``hint`` naming
    ``GENESIS_MCP_CONSOLE_LOG_DIR`` instead of being probed.
    """
    path, path_error = _reader_log_path(log_path)
    result = {'ok': False, 'log_path': path, 'exists': False, 'size_bytes': 0,
              'mtime_utc': None, 'age_seconds': None, 'last_seq': None,
              'last_ts': None}
    if path_error is not None:
        result.update(error=path_error, hint=_log_path_hint())
        return result
    try:
        stat = os.stat(path)
    except (OSError, ValueError):
        result['hint'] = start_command(path)
        return result
    result.update(ok=True, exists=True, size_bytes=int(stat.st_size),
                  mtime_utc=_utc_text(stat.st_mtime),
                  age_seconds=round(max(0.0, time.time() - stat.st_mtime), 3))
    payload = _last_payload(path)
    if payload is not None:
        seq = payload.get('seq')
        result['last_seq'] = seq if isinstance(seq, int) and not isinstance(seq, bool) else None
        result['last_ts'] = payload.get('ts_utc')
    return result


# ---------------------------------------------------------------------------
# Consumer: attach_or_bridge()
# ---------------------------------------------------------------------------
def _direct_snapshot(pid, title, tail_lines):
    """The direct console read (monkeypatched in tests; spawns one child)."""
    return gc.snapshot(pid=pid, title=title, tail_lines=tail_lines)


def _is_integrity_error(text):
    return bool(INTEGRITY_ERROR_RE.search(text or ''))


def start_command(log_path=DEFAULT_LOG_PATH, pid=None):
    """The exact command a human runs to start the elevated tailer."""
    path = _normalize_log_path(log_path)
    launcher = os.path.join(REPO_DIR, LAUNCHER_NAME)
    module = os.path.join(REPO_DIR, MODULE_NAME + '.py')
    parts = ['"C:\\Python\\Python38\\python.exe"', '"%s"' % module, '--serve']
    if pid:
        parts.extend(['--pid', str(int(pid))])
    parts.extend(['--log', '"%s"' % path])
    return ('Run "%s" (it self-elevates), or in an already elevated shell: %s'
            % (launcher, ' '.join(parts)))


def attach_or_bridge(pid=None, title='', log_path=DEFAULT_LOG_PATH, tail_lines=40):
    """Read the console directly, falling back to the bridge log on access denial.

    ``mode='direct'`` when :func:`genesis_console.snapshot` works, ``mode='bridge'``
    when it is denied by integrity level (``WinError 5`` / ``ERROR_ACCESS_DENIED``
    / ``AttachConsole`` failure) and the JSONL log is read instead.  Any other
    failure is reported as ``mode='direct'`` with ``direct_error`` -- a stale log
    is never substituted for a different problem.  Never raises for expected
    failures.
    """
    path = _normalize_log_path(log_path)
    tail_lines = _coerce_int(tail_lines, 1, gc.MAX_TAIL_LINES, 'tail_lines')
    try:
        gc._validate_pid(pid)
        title = gc._validate_title(title)
    except ValueError as exc:
        return {'ok': False, 'mode': 'direct', 'direct_error': str(exc),
                'records': [], 'count': 0, 'last_seq': None,
                'hint': 'Pass pid as a positive integer (or omit it to auto-detect).',
                'target': {'pid': pid, 'process': None, 'title': title or None},
                'bridge_log_path': path, 'bridge_log_exists': False,
                'bridge_log': None, 'warnings': [str(exc)],
                'console_status_note': gc.CONSOLE_STATUS_NOTE,
                'warning': gc.WARNING_TEXT}

    probe = probe_log(path)
    base = {'ok': False, 'mode': None, 'direct_error': None, 'records': [],
            'count': 0, 'last_seq': None, 'bridge_log_path': path,
            'bridge_log_exists': bool(probe.get('exists')), 'bridge_log': probe,
            'target': {'pid': pid, 'process': None, 'title': title or None},
            'console_status_note': gc.CONSOLE_STATUS_NOTE,
            'warning': gc.WARNING_TEXT}

    try:
        direct = _direct_snapshot(pid, title, tail_lines)
    except Exception as exc:
        direct = {'ok': False,
                  'error': '%s: %s' % (type(exc).__name__, exc),
                  'hint': 'the direct console read raised an exception'}
    if not isinstance(direct, dict):
        direct = {'ok': False, 'error': 'the direct console read returned no payload'}

    if direct.get('ok'):
        records = [dict(record) for record in direct.get('records') or []
                   if isinstance(record, dict)]
        base.update(ok=True, mode='direct', records=records, count=len(records),
                    target=direct.get('target') or base['target'],
                    rows_read=direct.get('rows_read'),
                    truncated=direct.get('truncated'),
                    source=direct.get('source') or 'snapshot',
                    warnings=list(direct.get('warnings') or []),
                    bridge_log_exists=bool(probe.get('exists')))
        if probe.get('exists'):
            base['bridge_note'] = ('a bridge log also exists at %s; the direct read '
                                   'was used' % path)
        return base

    error = direct.get('error') or 'the direct console read failed'
    base['direct_error'] = error
    if not _is_integrity_error(error):
        base.update(ok=False, mode='direct',
                    hint=direct.get('hint') or 'Fix the direct console read.',
                    warnings=[error],
                    next_step=('A bridge log is only used when the direct read is denied '
                               'by integrity level (WinError 5 / ERROR_ACCESS_DENIED / '
                               'AttachConsole); this failure is different.'))
        return base

    bridged = read_log(path, limit=DEFAULT_READ_LIMIT, include_raw=True)
    base.update(ok=bool(bridged.get('ok')), mode='bridge',
                records=bridged.get('records') or [],
                count=bridged.get('count', 0),
                last_seq=bridged.get('last_seq'),
                stale_seconds=bridged.get('stale_seconds'),
                age_note=bridged.get('age_note'),
                warnings=list(bridged.get('warnings') or []),
                bridge_log_path=path,
                bridge_log_exists=bool(probe.get('exists')),
                bridge_log=probe,
                hint=bridged.get('hint') or start_command(path, pid=pid),
                next_step=('The direct console read was denied by integrity level, so the '
                           'bridge log is authoritative here. Start the elevated tailer '
                           'with: %s' % start_command(path, pid=pid)))
    return base


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------
def _print_json(payload):
    """Print JSON through the binary stdio (console code pages are unsafe)."""
    text = json.dumps(payload, ensure_ascii=False, indent=2)
    try:
        gc._print(text)
    except Exception:
        _stdout(text)


def build_parser():
    parser = argparse.ArgumentParser(
        prog=MODULE_NAME + '.py',
        description='Genesis console capture bridge: an elevated tailer writes parsed '
                    'COM/AUX echoes as JSON Lines; any process (including the low-integrity '
                    'MCP server) reads that file without touching a console.',
        epilog=('Examples:\n'
                '  (elevated) python genesis_console_bridge.py --serve --pid 15852 --log %s\n'
                '  python genesis_console_bridge.py --read --log %s --limit 20\n'
                '  python genesis_console_bridge.py --probe --log %s\n'
                '  python genesis_console_bridge.py --auto\n'
                % (DEFAULT_LOG_PATH, DEFAULT_LOG_PATH, DEFAULT_LOG_PATH)),
        formatter_class=argparse.RawDescriptionHelpFormatter)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--serve', action='store_true',
                      help='run the elevated JSONL tailer (long-running; needs a High '
                           'integrity console)')
    mode.add_argument('--read', action='store_true',
                      help='read the JSONL log (works at any integrity level)')
    mode.add_argument('--probe', action='store_true',
                      help='print the log status (exists/size/mtime/last_seq/last_ts)')
    mode.add_argument('--auto', action='store_true',
                      help='try a direct console read, fall back to the bridge log on '
                           'WinError 5 / AttachConsole denial')
    parser.add_argument('--pid', type=int, default=0,
                        help='target get.exe pid (default: auto-detect)')
    parser.add_argument('--title', default='',
                        help='console window title pattern for auto-detection '
                             '(wildcards allowed)')
    parser.add_argument('--log', default=DEFAULT_LOG_PATH,
                        help='JSON Lines log path (default: %(default)s)')
    parser.add_argument('--poll-ms', type=int, default=DEFAULT_POLL_MS,
                        help='--serve poll interval in milliseconds (default: %(default)s)')
    parser.add_argument('--tail-rows', type=int, default=DEFAULT_TAIL_ROWS,
                        help='--serve console rows compared per poll (default: %(default)s)')
    parser.add_argument('--rotate-bytes', type=int, default=DEFAULT_ROTATE_BYTES,
                        help='--serve rotates the log at this size; 0 disables '
                             '(default: %(default)s)')
    parser.add_argument('--max-seconds', type=float, default=0.0,
                        help='--serve stops after N seconds; 0 runs until stopped '
                             '(default: %(default)s)')
    parser.add_argument('--limit', type=int, default=DEFAULT_READ_LIMIT,
                        help='--read: maximum records returned (default: %(default)s)')
    parser.add_argument('--since-seq', type=int, default=None,
                        help='--read: only records with seq > N')
    parser.add_argument('--only-failures', action='store_true',
                        help='--read: only records where has_error is True')
    parser.add_argument('--include-raw', action='store_true',
                        help='--read/--auto: include the raw console text of each record')
    return parser


def main(argv=None):
    """CLI entry point; returns the process exit code (argparse errors raise)."""
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.serve:
        try:
            return serve(pid=args.pid or None, title=args.title, log_path=args.log,
                         poll_ms=args.poll_ms, tail_rows=args.tail_rows,
                         rotate_bytes=args.rotate_bytes,
                         max_seconds=args.max_seconds)
        except ValueError as exc:
            _stderr('invalid argument: %s' % exc)
            return 2
    if args.read:
        try:
            payload = read_log(args.log, limit=args.limit, since_seq=args.since_seq,
                               only_failures=args.only_failures,
                               include_raw=args.include_raw)
        except ValueError as exc:
            _stderr('invalid argument: %s' % exc)
            return 2
        _print_json(payload)
        return 0 if payload.get('ok') else 1
    if args.probe:
        payload = probe_log(args.log)
        _print_json(payload)
        return 0 if payload.get('exists') else 1
    if args.auto:
        payload = attach_or_bridge(pid=args.pid or None, title=args.title,
                                   log_path=args.log)
        _print_json(payload)
        return 0 if payload.get('ok') else 1
    parser.print_help()
    return 2


if __name__ == '__main__':
    raise SystemExit(main())
