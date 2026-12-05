# -*- coding: utf-8 -*-
r"""Offline, deterministic tests for ``genesis_console_bridge``.

Run with either interpreter (pytest is not installed in this venv)::

    .\.venv\Scripts\python.exe -B -m unittest tests.test_genesis_console_bridge -v
    .\.venv\Scripts\python.exe -B -m unittest discover -s tests -v

No real console is attached and no MCP server is imported: ``serve()`` is driven
through an injected fake console source, ``attach_or_bridge()`` always has
``genesis_console.snapshot`` monkeypatched, and the only ``--serve`` CLI call
uses invalid arguments and therefore returns before any attach.  Nothing is
written outside a temporary directory and no thread is left running.
"""
from __future__ import annotations

import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

REPO_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO_DIR not in sys.path:
    sys.path.insert(0, REPO_DIR)

import genesis_console as gc          # noqa: E402  (import after sys.path fix)
import genesis_console_bridge as bridge  # noqa: E402

WIDTH = 120
STAMP = '05Dec2026.104434.316'


# ---------------------------------------------------------------------------
# Synthetic console helpers (same layout as tests/test_genesis_console.py)
# ---------------------------------------------------------------------------
def banner(marker='COMMAND', stamp=STAMP):
    """Build an 80-character record banner exactly like Genesis prints it."""
    rest = stamp + ' GFX 15852 1 03.05(187654)(05) Windows'
    head = '*' * 11 + marker
    text = head + ' ' * (80 - len(head) - len(rest)) + rest
    assert len(text) == 80, len(text)
    return text


def console_rows(lines, width=WIDTH):
    """Turn logical lines into physical-row payloads like the sampler emits."""
    rows = []
    for line in lines:
        if len(line) <= width:
            rows.append(gc._row_payload(line.ljust(width), width))
            continue
        for start in range(0, len(line), width):
            rows.append(gc._row_payload(line[start:start + width].ljust(width), width))
    return rows


def records_for(*lines):
    return gc.parse_records(gc.assemble_lines(console_rows(list(lines))))


def command_record(command='disp_on', status=-1, stamp=STAMP):
    return records_for(banner(stamp=stamp), '%s (%s)' % (command, status))[0]


def error_record(command='open_entity,job=j1', stamp=STAMP):
    return records_for(banner(stamp=stamp), '%s (-1)' % command,
                       banner('ERROR', '05Dec2026.104436.000'),
                       'cannot open step')[0]


def warning_record(stamp='05Dec2026.104437.000'):
    return records_for(banner('WARNING', stamp), 'layer gto - text was broken')[0]


# ---------------------------------------------------------------------------
# Log helpers and a fake console source
# ---------------------------------------------------------------------------
def write_records(log_path, records):
    """Append *records* through the production writer; returns the written lines."""
    writer = bridge._JsonlWriter(log_path, rotate_bytes=0)
    writer.open()
    written = []
    try:
        for record in records:
            written.append(writer.append(record))
    finally:
        writer.close()
    return written


def log_lines(log_path):
    with open(log_path, 'r', encoding='utf-8', newline='') as handle:
        return [json.loads(line) for line in handle if line.strip()]


def valid_log_lines(log_path):
    """Parsed lines of a log that may contain a deliberately truncated line."""
    parsed = []
    with open(log_path, 'r', encoding='utf-8', newline='') as handle:
        for line in handle:
            if not line.strip():
                continue
            try:
                parsed.append(json.loads(line))
            except ValueError:
                continue
    return parsed


class FakeSource(object):
    """Scripted console source for ``serve()``; never touches a real console."""

    def __init__(self, batches=None, stop_event=None):
        self.batches = list(batches or [])
        self.stop_event = stop_event
        self.polls = 0          # number of poll() calls
        self.cursor = 0         # index of the next scripted batch
        self.opened = 0
        self.closed = 0
        self.alive_flag = True
        self.open_result = {
            'ok': True, 'pid': 15852, 'process': 'get.exe', 'title': 'FAKE',
            'width': WIDTH, 'height': 9001, 'cursor': 5000,
            'rows': [], 'resync': True,
        }

    def open(self):
        self.opened += 1
        return dict(self.open_result)

    def poll(self):
        self.polls += 1
        if self.cursor >= len(self.batches):
            if self.stop_event is not None:
                self.stop_event.set()
            return {'ok': True, 'rows': [], 'resync': False}
        batch = self.batches[self.cursor]
        self.cursor += 1
        if self.stop_event is not None and self.cursor >= len(self.batches):
            self.stop_event.set()
        return dict(batch)

    def alive(self):
        return self.alive_flag

    def close(self):
        self.closed += 1


def batch(lines, resync=False):
    return {'ok': True, 'rows': console_rows(lines), 'resync': resync}


def run_serve(**kwargs):
    """Call ``serve()`` with its progress lines captured (test output stays clean)."""
    with contextlib.redirect_stderr(io.StringIO()):
        return bridge.serve(**kwargs)


def serve_once(tmpdir, batches=None, open_lines=None, **kwargs):
    """Run ``serve()`` against a fake console; returns ``(code, log_path, source)``."""
    log_path = os.path.join(tmpdir, 'genesis-console.jsonl')
    stop_event = threading.Event()
    source = FakeSource(batches=batches or [], stop_event=stop_event)
    if open_lines is not None:
        source.open_result['rows'] = console_rows(open_lines)
    options = {'log_path': log_path, 'poll_ms': 50, 'tail_rows': 40,
               'rotate_bytes': 0, 'stop_event': stop_event, 'source': source}
    options.update(kwargs)
    code = run_serve(**options)
    return code, log_path, source


# ---------------------------------------------------------------------------
# JSON Lines format
# ---------------------------------------------------------------------------
class JsonlFormatTest(unittest.TestCase):
    def test_line_schema_and_round_trip(self):
        with tempfile.TemporaryDirectory() as tmp:
            code, log_path, _source = serve_once(
                tmp, batches=[batch([banner(), 'disp_on (-1)', '42'])])
            self.assertEqual(code, 0)
            lines = log_lines(log_path)
            with open(log_path, 'r', encoding='utf-8', newline='') as handle:
                first_text = handle.readline()
        self.assertEqual(list(lines[0])[:3], ['seq', 'ts_utc', 'source'])
        self.assertEqual(lines[0]['seq'], 1)
        self.assertEqual(lines[0]['source'], 'bridge')
        self.assertTrue(lines[0]['ts_utc'].endswith('Z'))
        self.assertEqual(lines[0]['kind'], 'command')
        self.assertEqual(lines[0]['command'], 'disp_on')
        self.assertEqual(lines[0]['status'], -1)
        self.assertIsNone(lines[0]['ok'])
        self.assertEqual(lines[0]['pid'], 15852)
        self.assertTrue(lines[0]['raw'].startswith('*'))
        self.assertEqual(lines[1]['kind'], 'output')
        self.assertEqual(lines[1]['bare_lines'], ['42'])
        self.assertEqual([line['seq'] for line in lines], [1, 2])
        # one record per line, LF terminated, no BOM, no ASCII escaping
        self.assertTrue(first_text.endswith('\n'))
        self.assertNotIn('\\u', first_text)

    def test_cjk_payload_is_written_as_utf8(self):
        command = 'set_group,group=测试组'
        with tempfile.TemporaryDirectory() as tmp:
            code, log_path, _source = serve_once(
                tmp, batches=[batch([banner(), command + ' (22)'])])
            self.assertEqual(code, 0)
            with open(log_path, 'rb') as handle:
                raw_bytes = handle.read()
            result = bridge.read_log(log_path, include_raw=True)
        self.assertIn(command.encode('utf-8'), raw_bytes)
        self.assertNotIn('\\u6d4b'.encode('ascii'), raw_bytes)
        self.assertEqual(result['records'][0]['command'], command)
        self.assertIn(command, result['records'][0]['raw'])

    def test_raw_is_truncated_and_marked(self):
        with tempfile.TemporaryDirectory() as tmp:
            log_path = os.path.join(tmp, 'genesis-console.jsonl')
            line = write_records(log_path, [{
                'kind': 'output', 'timestamp': None, 'pid': None, 'version': None,
                'command': None, 'status': None, 'ok': None,
                'error_description': None, 'has_error': False,
                'error_lines': [], 'warning_lines': [], 'extra_lines': [],
                'bare_lines': [], 'raw': 'x' * 10000}])[0]
            result = bridge.read_log(log_path, include_raw=True)
        self.assertIs(line['truncated'], True)
        self.assertEqual(len(line['raw']), bridge.RAW_LIMIT)
        self.assertLess(len(json.dumps(line)), bridge.LINE_LIMIT)
        self.assertEqual(len(result['records'][0]['raw']), bridge.RAW_LIMIT)
        self.assertIs(result['records'][0]['truncated'], True)

    def test_bytes_and_tuples_are_made_json_safe(self):
        with tempfile.TemporaryDirectory() as tmp:
            log_path = os.path.join(tmp, 'genesis-console.jsonl')
            line = write_records(log_path, [{
                'kind': 'output', 'raw': b'caf\xc3\xa9', 'error_lines': ('a', 'b'),
                'bare_lines': [b'x'], 'has_error': False}])[0]
            lines = log_lines(log_path)
        self.assertEqual(line['raw'], 'café')
        self.assertEqual(line['error_lines'], ['a', 'b'])
        self.assertEqual(line['bare_lines'], ['x'])
        self.assertEqual(lines[0], line)


# ---------------------------------------------------------------------------
# serve(): assembly, dedupe, resume, stop, rotation
# ---------------------------------------------------------------------------
class ServeTest(unittest.TestCase):
    def test_seeds_the_console_tail(self):
        with tempfile.TemporaryDirectory() as tmp:
            code, log_path, source = serve_once(
                tmp, open_lines=[banner(), 'disp_on (-1)', '42'])
            lines = log_lines(log_path)
        self.assertEqual(code, 0)
        self.assertEqual([line['kind'] for line in lines], ['command', 'output'])
        self.assertEqual([line['seq'] for line in lines], [1, 2])
        self.assertEqual(source.closed, 1)

    def test_rows_split_across_polls_are_joined(self):
        rows = console_rows([banner(), 'script_run,name=C:/x.py,env3=runmode=T (-1)'])
        with tempfile.TemporaryDirectory() as tmp:
            code, log_path, _source = serve_once(
                tmp, batches=[{'ok': True, 'rows': rows[:1], 'resync': False},
                              {'ok': True, 'rows': rows[1:], 'resync': False}])
            lines = log_lines(log_path)
        self.assertEqual(code, 0)
        self.assertEqual(len(lines), 1)
        self.assertEqual(lines[0]['command'], 'script_run,name=C:/x.py,env3=runmode=T')
        self.assertEqual(lines[0]['status'], -1)

    def test_consecutive_duplicates_are_skipped(self):
        same = [banner(), 'disp_on (-1)']
        with tempfile.TemporaryDirectory() as tmp:
            code, log_path, _source = serve_once(
                tmp, batches=[batch(same), batch(same, resync=True)])
            lines = log_lines(log_path)
        self.assertEqual(code, 0)
        self.assertEqual(len(lines), 1)
        self.assertEqual(lines[0]['seq'], 1)

    def test_seq_continues_across_a_simulated_restart(self):
        with tempfile.TemporaryDirectory() as tmp:
            code, log_path, _source = serve_once(
                tmp, open_lines=[banner(), 'disp_on (-1)'])
            self.assertEqual(code, 0)
            # Restart: the console tail is re-read (same first record) and a new
            # record follows.  The resumed dedupe window must drop the replay.
            code2, _log_path, _source2 = serve_once(
                tmp, open_lines=[banner(), 'disp_on (-1)'],
                batches=[batch([banner(stamp='05Dec2026.104435.000'),
                                'origin_on (22)'])])
            lines = log_lines(log_path)
        self.assertEqual(code2, 0)
        self.assertEqual([line['seq'] for line in lines], [1, 2])
        self.assertEqual([line['command'] for line in lines], ['disp_on', 'origin_on'])

    def test_truncated_last_line_is_repaired_on_restart(self):
        with tempfile.TemporaryDirectory() as tmp:
            code, log_path, _source = serve_once(
                tmp, open_lines=[banner(), 'disp_on (-1)'])
            self.assertEqual(code, 0)
            with open(log_path, 'ab') as handle:
                handle.write(b'{"seq": 99, "ts_utc":')     # no newline: truncated
            reader = bridge.read_log(log_path)
            self.assertTrue(reader['ok'])
            self.assertEqual(reader['count'], 1)
            self.assertTrue(any('incomplete' in item for item in reader['warnings']))
            code2, _log_path, _source2 = serve_once(
                tmp, open_lines=[banner(), 'disp_on (-1)'],
                batches=[batch([banner(stamp='05Dec2026.104435.000'), 'zoom_in (22)'])])
            with open(log_path, 'r', encoding='utf-8', newline='') as handle:
                raw_lines = [line for line in handle if line.strip()]
            lines = valid_log_lines(log_path)
            reader2 = bridge.read_log(log_path)
        self.assertEqual(code2, 0)
        self.assertEqual(len(raw_lines), 3)           # repaired garbage line kept apart
        self.assertIn('{"seq": 99', raw_lines[1])
        self.assertEqual([line['seq'] for line in lines], [1, 2])
        self.assertEqual(reader2['last_seq'], 2)
        self.assertTrue(any('unreadable' in item for item in reader2['warnings']))
        self.assertEqual(reader2['records'][-1]['command'], 'zoom_in')

    def test_stop_file_stops_the_tailer(self):
        with tempfile.TemporaryDirectory() as tmp:
            log_path = os.path.join(tmp, 'genesis-console.jsonl')
            stop_file = bridge.stop_path_for(log_path)
            stop_event = threading.Event()

            class StopFileSource(FakeSource):
                def poll(inner):
                    if inner.polls == 0:
                        with open(stop_file, 'w', encoding='utf-8') as handle:
                            handle.write('stop\n')
                    return FakeSource.poll(inner)

            source = StopFileSource(
                batches=[batch([banner(), 'disp_on (-1)']),
                         batch([banner(stamp='05Dec2026.104435.000'), 'origin_on (22)'])],
                stop_event=stop_event)
            code = run_serve(log_path=log_path, poll_ms=50, tail_rows=40,
                             rotate_bytes=0, stop_event=stop_event, source=source)
            self.assertEqual(code, 0)
            self.assertFalse(os.path.exists(stop_file))
            self.assertEqual([line['command'] for line in log_lines(log_path)],
                             ['disp_on'])

    def test_stale_stop_file_is_removed_at_startup(self):
        with tempfile.TemporaryDirectory() as tmp:
            log_path = os.path.join(tmp, 'genesis-console.jsonl')
            stop_file = bridge.stop_path_for(log_path)
            with open(stop_file, 'w', encoding='utf-8') as handle:
                handle.write('stale\n')
            stop_event = threading.Event()
            source = FakeSource(batches=[batch([banner(), 'disp_on (-1)'])],
                                stop_event=stop_event)
            code = run_serve(log_path=log_path, poll_ms=50, tail_rows=40,
                             rotate_bytes=0, stop_event=stop_event, source=source)
            self.assertEqual(code, 0)
            self.assertFalse(os.path.exists(stop_file))
            self.assertEqual(len(log_lines(log_path)), 1)

    def test_attach_failure_returns_2_and_writes_no_log(self):
        with tempfile.TemporaryDirectory() as tmp:
            log_path = os.path.join(tmp, 'genesis-console.jsonl')
            source = FakeSource()
            source.open_result = {
                'ok': False,
                'error': 'AttachConsole(15852) failed (WinError 5)',
                'hint': 'start the tailer elevated',
            }
            code = run_serve(log_path=log_path, source=source)
            self.assertEqual(code, 2)
            self.assertFalse(os.path.exists(log_path))

    def test_unwritable_log_returns_3(self):
        with tempfile.TemporaryDirectory() as tmp:
            blocker = os.path.join(tmp, 'blocker')
            with open(blocker, 'w', encoding='utf-8') as handle:
                handle.write('not a directory')
            log_path = os.path.join(blocker, 'genesis-console.jsonl')
            code = run_serve(log_path=log_path, source=FakeSource())
        self.assertEqual(code, 3)

    def test_repeated_read_failures_return_4(self):
        failures = [{'ok': False, 'error': 'buffer unreadable'}] * 20
        with tempfile.TemporaryDirectory() as tmp:
            code, log_path, _source = serve_once(tmp, batches=failures, poll_ms=50)
            self.assertEqual(code, 4)
            self.assertTrue(os.path.exists(log_path))

    def test_target_exit_on_read_failure_stops_cleanly(self):
        with tempfile.TemporaryDirectory() as tmp:
            stop_event = threading.Event()
            source = FakeSource(batches=[{'ok': False, 'error': 'console closed'}],
                                stop_event=stop_event)
            source.alive_flag = False
            start = time.monotonic()
            code = run_serve(log_path=os.path.join(tmp, 'log.jsonl'),
                             poll_ms=50, stop_event=stop_event, source=source)
            elapsed = time.monotonic() - start
        self.assertEqual(code, 0)
        self.assertLess(elapsed, 5.0)

    def test_max_polls_and_max_seconds_are_bounded(self):
        with tempfile.TemporaryDirectory() as tmp:
            log_path = os.path.join(tmp, 'genesis-console.jsonl')
            source = FakeSource()          # never sets a stop event
            code = run_serve(log_path=log_path, poll_ms=50, max_polls=2,
                             rotate_bytes=0, source=source)
            self.assertEqual(code, 0)
            self.assertEqual(source.polls, 2)
        with tempfile.TemporaryDirectory() as tmp:
            log_path = os.path.join(tmp, 'genesis-console.jsonl')
            source = FakeSource()
            start = time.monotonic()
            code = run_serve(log_path=log_path, poll_ms=50, max_seconds=0.12,
                             rotate_bytes=0, source=source)
            elapsed = time.monotonic() - start
        self.assertEqual(code, 0)
        self.assertLess(elapsed, 3.0)

    def test_arguments_are_validated(self):
        for kwargs in ({'poll_ms': '300'}, {'poll_ms': True}, {'tail_rows': 'x'},
                       {'pid': 0}, {'pid': True}, {'rotate_bytes': 'x'},
                       {'max_polls': -1}, {'max_seconds': -1},
                       {'max_seconds': float('nan')}, {'log_path': ''}):
            with self.assertRaises(ValueError, msg=repr(kwargs)):
                run_serve(source=FakeSource(), **kwargs)

    def test_rotation_keeps_the_newest_records(self):
        records = [command_record('disp_on', stamp='05Dec2026.10444%d.000' % index)
                   for index in range(4)]
        with tempfile.TemporaryDirectory() as tmp:
            log_path = os.path.join(tmp, 'genesis-console.jsonl')
            writer = bridge._JsonlWriter(log_path, rotate_bytes=250)
            writer.open()
            try:
                for record in records:
                    writer.append(record)
            finally:
                writer.close()
            rotations = writer.rotations
            self.assertTrue(os.path.exists(log_path + '.1'))
            # The policy only reads .jsonl/.log, so give the rotated file a
            # readable name before reading its content.
            rotated = os.path.join(tmp, 'genesis-console-rotated.jsonl')
            os.replace(log_path + '.1', rotated)
            current = bridge.read_log(log_path, limit=10, include_raw=True)
            backup = bridge.read_log(rotated, limit=10, include_raw=True)
        self.assertGreaterEqual(rotations, 1)
        self.assertEqual(current['count'], 1)
        self.assertEqual(current['records'][-1]['seq'], 4)
        self.assertEqual(backup['count'], 1)
        self.assertEqual(backup['records'][-1]['seq'], 3)

    def test_missing_parent_directory_is_created(self):
        with tempfile.TemporaryDirectory() as tmp:
            log_path = os.path.join(tmp, 'nested', 'deeper', 'genesis-console.jsonl')
            source = FakeSource(batches=[batch([banner(), 'disp_on (-1)'])],
                                stop_event=threading.Event())
            code = run_serve(log_path=log_path, poll_ms=50, rotate_bytes=0,
                             stop_event=source.stop_event, source=source)
            self.assertEqual(code, 0)
            self.assertTrue(os.path.isfile(log_path))

    def test_no_thread_is_left_running(self):
        before = threading.active_count()
        with tempfile.TemporaryDirectory() as tmp:
            serve_once(tmp, open_lines=[banner(), 'disp_on (-1)'])
        self.assertEqual(threading.active_count(), before)


# ---------------------------------------------------------------------------
# read_log()
# ---------------------------------------------------------------------------
class ReadLogTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.log_path = os.path.join(self._tmp.name, 'genesis-console.jsonl')

    def _seed(self):
        return write_records(self.log_path, [
            records_for('42')[0],
            command_record('disp_on'),
            error_record('open_entity,job=j1'),
            warning_record(),
        ])

    def test_missing_file_is_actionable(self):
        result = bridge.read_log(self.log_path)
        self.assertFalse(result['ok'])
        self.assertEqual(result['records'], [])
        self.assertEqual(result['last_seq'], 0)
        self.assertIn('start_console_tailer.cmd', result['hint'])
        self.assertIn('--serve', result['hint'])
        self.assertTrue(result['warnings'])
        self.assertIsNone(result['age_note'])

    def test_limit_and_since_seq_cursor(self):
        self._seed()
        everything = bridge.read_log(self.log_path, limit=10)
        self.assertTrue(everything['ok'])
        self.assertEqual(everything['count'], 4)
        self.assertEqual(everything['last_seq'], 4)
        tail = bridge.read_log(self.log_path, limit=2)
        self.assertEqual([record['seq'] for record in tail['records']], [3, 4])
        self.assertEqual(tail['last_seq'], 4)
        after = bridge.read_log(self.log_path, limit=10, since_seq=2)
        self.assertEqual([record['seq'] for record in after['records']], [3, 4])
        after_tail = bridge.read_log(self.log_path, limit=1, since_seq=2)
        self.assertEqual([record['seq'] for record in after_tail['records']], [4])

    def test_only_failures_means_has_error_is_true(self):
        self._seed()
        result = bridge.read_log(self.log_path, limit=10, only_failures=True)
        self.assertEqual(result['count'], 1)
        record = result['records'][0]
        self.assertIs(record['has_error'], True)
        self.assertTrue(record['error_lines'])
        self.assertEqual(record['command'], 'open_entity,job=j1')
        self.assertIn('has_error', result['only_failures_means'])
        self.assertEqual(result['last_seq'], 4)

    def test_include_raw_controls_the_raw_field(self):
        self._seed()
        without = bridge.read_log(self.log_path, limit=10)
        with_raw = bridge.read_log(self.log_path, limit=10, include_raw=True)
        for record in without['records']:
            self.assertNotIn('raw', record)
        self.assertIn('raw', with_raw['records'][0])
        self.assertIn('COMMAND', with_raw['records'][1]['raw'])

    def test_stale_producer_gets_an_age_note(self):
        self._seed()
        fresh = bridge.read_log(self.log_path, limit=1, poll_ms=300)
        self.assertIsNone(fresh['age_note'])
        old = time.time() - 10.0
        os.utime(self.log_path, (old, old))
        stale = bridge.read_log(self.log_path, limit=1, poll_ms=300)
        self.assertGreater(stale['stale_seconds'], 0.9)
        self.assertIn('poll', stale['age_note'])
        self.assertIn('idle', stale['age_note'])
        self.assertTrue(stale['age_note'].strip())

    def test_truncated_last_line_is_skipped(self):
        self._seed()
        with open(self.log_path, 'ab') as handle:
            handle.write(b'{"seq": 5, "ts_utc":')        # no newline
        result = bridge.read_log(self.log_path, limit=10)
        self.assertTrue(result['ok'])
        self.assertEqual(result['count'], 4)
        self.assertEqual(result['last_seq'], 4)
        self.assertTrue(any('incomplete' in item for item in result['warnings']))

    def test_unreadable_middle_line_is_skipped_with_a_warning(self):
        self._seed()
        with open(self.log_path, 'r', encoding='utf-8', newline='') as handle:
            lines = handle.readlines()
        lines.insert(2, 'not json at all\n')
        with open(self.log_path, 'w', encoding='utf-8', newline='\n') as handle:
            handle.writelines(lines)
        result = bridge.read_log(self.log_path, limit=10)
        self.assertTrue(result['ok'])
        self.assertEqual(result['count'], 4)
        self.assertTrue(any('unreadable' in item for item in result['warnings']))

    def test_filters_without_a_match_explain_themselves(self):
        self._seed()
        result = bridge.read_log(self.log_path, limit=10, since_seq=99)
        self.assertTrue(result['ok'])
        self.assertEqual(result['count'], 0)
        self.assertEqual(result['last_seq'], 4)
        self.assertTrue(any('filter' in item for item in result['warnings']))

    def test_empty_file_is_readable_but_warns(self):
        with open(self.log_path, 'w', encoding='utf-8') as handle:
            handle.write('')
        result = bridge.read_log(self.log_path)
        self.assertTrue(result['ok'])
        self.assertEqual(result['count'], 0)
        self.assertTrue(any('empty' in item for item in result['warnings']))

    def test_arguments_are_validated(self):
        for kwargs in ({'limit': 0}, {'limit': bridge.MAX_READ_LIMIT + 1},
                       {'limit': True}, {'since_seq': -1}, {'since_seq': True},
                       {'only_failures': 'yes'}, {'include_raw': 1},
                       {'log_path': None}, {'log_path': 42}, {'poll_ms': 'fast'}):
            call = {'log_path': self.log_path}
            call.update(kwargs)
            with self.assertRaises(ValueError, msg=repr(kwargs)):
                bridge.read_log(**call)

    def test_cjk_is_read_back_exactly(self):
        command = 'info,args=测试组'
        write_records(self.log_path, [
            records_for(banner(), command + ' (22)')[0]])
        result = bridge.read_log(self.log_path, limit=1, include_raw=True)
        self.assertEqual(result['records'][0]['command'], command)
        self.assertIn(command, result['records'][0]['raw'])

    def test_probe_log(self):
        missing = bridge.probe_log(self.log_path)
        self.assertFalse(missing['exists'])
        self.assertFalse(missing['ok'])
        self.assertIn('start_console_tailer.cmd', missing['hint'])
        self._seed()
        present = bridge.probe_log(self.log_path)
        self.assertTrue(present['ok'])
        self.assertTrue(present['exists'])
        self.assertGreater(present['size_bytes'], 0)
        self.assertEqual(present['last_seq'], 4)
        self.assertTrue(present['last_ts'].endswith('Z'))
        self.assertGreaterEqual(present['age_seconds'], 0.0)

    def test_probe_log_with_a_truncated_tail_reports_the_last_valid_seq(self):
        self._seed()
        with open(self.log_path, 'ab') as handle:
            handle.write(b'{"seq": 99, "ts_utc":')
        present = bridge.probe_log(self.log_path)
        self.assertEqual(present['last_seq'], 4)


# ---------------------------------------------------------------------------
# Read-path allowlist (F3): read_log()/probe_log() are not generic JSONL readers
# ---------------------------------------------------------------------------
class LogPathPolicyTest(unittest.TestCase):
    """Only workspace/, %TEMP% and GENESIS_MCP_CONSOLE_LOG_DIR logs are read."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = self._tmp.name
        self.allowed = os.path.join(self.root, 'allowed')
        self.outside = os.path.join(self.root, 'outside')
        os.makedirs(self.allowed)
        os.makedirs(self.outside)
        self.log_path = os.path.join(self.allowed, 'genesis-console.jsonl')

    def _env(self, **overrides):
        env = {'TEMP': self.allowed, 'TMP': self.allowed,
               bridge.CONSOLE_LOG_DIR_ENV: ''}
        env.update(overrides)
        stack = contextlib.ExitStack()
        stack.enter_context(mock.patch.dict(os.environ, env))
        # Isolate the default roots from this host: the repository root and the
        # directory tempfile actually uses are both redirected into the test.
        stack.enter_context(mock.patch.object(bridge, 'REPO_DIR', self.root))
        stack.enter_context(mock.patch.object(tempfile, 'tempdir', self.allowed))
        return stack

    def test_repository_workspace_reports_are_allowed_by_default(self):
        path = bridge.validate_log_path(bridge.DEFAULT_LOG_PATH)
        self.assertEqual(os.path.normcase(path),
                         os.path.normcase(bridge.DEFAULT_LOG_PATH))
        missing = os.path.join(REPO_DIR, 'workspace', 'reports',
                               'never-written-by-a-test.jsonl')
        result = bridge.read_log(missing)
        self.assertIs(result['ok'], False)
        self.assertNotIn('error', result)          # a policy error would set it
        self.assertIn('start_console_tailer.cmd', result['hint'])

    def test_temp_root_is_allowed_by_default(self):
        with self._env():
            self.assertEqual(os.path.normcase(bridge.validate_log_path(self.log_path)),
                             os.path.normcase(self.log_path))
            write_records(self.log_path, [command_record('disp_on')])
            result = bridge.read_log(self.log_path, limit=1)
        self.assertTrue(result['ok'])
        self.assertEqual(result['count'], 1)

    def test_extra_root_from_the_environment_is_allowed(self):
        empty = os.path.join(self.root, 'empty-temp')
        os.makedirs(empty)
        with self._env(TEMP=empty, TMP=empty,
                       **{bridge.CONSOLE_LOG_DIR_ENV: self.allowed}):
            self.assertEqual(os.path.normcase(bridge.validate_log_path(self.log_path)),
                             os.path.normcase(self.log_path))
            write_records(self.log_path, [command_record('disp_on')])
            result = bridge.read_log(self.log_path, limit=1)
        self.assertTrue(result['ok'])
        self.assertEqual(result['count'], 1)

    def test_environment_root_list_accepts_both_separators(self):
        empty = os.path.join(self.root, 'empty-temp')
        os.makedirs(empty)
        second = os.path.join(self.root, 'second-root')
        os.makedirs(second)
        listed = '%s;%s' % (second, self.allowed)
        with self._env(TEMP=empty, TMP=empty,
                       **{bridge.CONSOLE_LOG_DIR_ENV: listed}):
            bridge.validate_log_path(self.log_path)
            bridge.validate_log_path(os.path.join(second, 'other.log'))

    def test_dotdot_traversal_escape_is_rejected(self):
        os.makedirs(os.path.join(self.allowed, 'sub'))
        escapes = [
            os.path.join(self.allowed, '..', 'outside', 'genesis-console.jsonl'),
            os.path.join(self.allowed, 'sub', '..', '..', 'outside',
                         'genesis-console.jsonl'),
        ]
        for traversal in escapes:
            with self.subTest(path=traversal):
                self.assertTrue(os.path.realpath(traversal).startswith(
                    os.path.realpath(self.outside)))
                with self._env(), self.assertRaisesRegex(
                        ValueError, 'GENESIS_MCP_CONSOLE_LOG_DIR'):
                    bridge.validate_log_path(traversal)
                with self._env():
                    read = bridge.read_log(traversal)
                    probe = bridge.probe_log(traversal)
                for payload in (read, probe):
                    self.assertIs(payload['ok'], False)
                    self.assertIs(payload['exists'], False)
                    self.assertIn('outside the allowed', payload['error'])
                    self.assertIn('GENESIS_MCP_CONSOLE_LOG_DIR', payload['hint'])

    def test_absolute_path_outside_every_root_is_rejected(self):
        target = os.path.join(self.root, 'not-a-bridge-log.jsonl')
        with self._env(), self.assertRaisesRegex(ValueError,
                                                 'GENESIS_MCP_CONSOLE_LOG_DIR'):
            bridge.validate_log_path(target)
        with self._env():
            result = bridge.read_log(target)
        self.assertIs(result['ok'], False)
        self.assertIn('GENESIS_MCP_CONSOLE_LOG_DIR', result['hint'])

    def test_wrong_suffix_is_rejected(self):
        for name in ('notes.txt', 'genesis-console.jsonl.bak', 'genesis-console'):
            with self.subTest(name=name):
                path = os.path.join(self.allowed, name)
                with self._env(), self.assertRaisesRegex(ValueError, r'\.jsonl'):
                    bridge.validate_log_path(path)
        with self._env():
            result = bridge.read_log(os.path.join(self.allowed, 'notes.txt'))
            probe = bridge.probe_log(os.path.join(self.allowed, 'notes.txt'))
        for payload in (result, probe):
            self.assertIs(payload['ok'], False)
            self.assertIn('.jsonl', payload['error'])

    def _escape_link(self):
        """A path whose real location escapes ``self.allowed`` (symlink/junction)."""
        target_file = os.path.join(self.outside, 'genesis-console.jsonl')
        with open(target_file, 'w', encoding='utf-8') as handle:
            handle.write('')
        link = os.path.join(self.allowed, 'link.jsonl')
        try:
            os.symlink(target_file, link)
            return link
        except (OSError, NotImplementedError):
            pass
        junction = os.path.join(self.allowed, 'link-dir')
        try:
            completed = subprocess.run(
                ['cmd', '/c', 'mklink', '/J', junction, self.outside],
                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                stderr=subprocess.PIPE, timeout=30)
        except (OSError, subprocess.SubprocessError):
            return None
        if completed.returncode != 0 or not os.path.isdir(junction):
            return None
        return os.path.join(junction, 'genesis-console.jsonl')

    def test_symlink_escaping_the_allowed_root_is_rejected(self):
        escaped = self._escape_link()
        if escaped is None:
            self.skipTest('neither symlinks nor junctions are available')
        self.assertFalse(os.path.realpath(escaped).startswith(
            os.path.realpath(self.allowed)))
        with self._env(), self.assertRaisesRegex(ValueError,
                                                 'GENESIS_MCP_CONSOLE_LOG_DIR'):
            bridge.validate_log_path(escaped)
        with self._env():
            result = bridge.read_log(escaped)
        self.assertIs(result['ok'], False)
        self.assertIn('outside the allowed', result['error'])

    def test_dotdot_that_stays_inside_a_root_is_accepted(self):
        os.makedirs(os.path.join(self.allowed, 'sub'))
        inside = os.path.join(self.allowed, 'sub', '..', 'genesis-console.jsonl')
        with self._env():
            self.assertEqual(
                os.path.normcase(bridge.validate_log_path(inside)),
                os.path.normcase(os.path.join(self.allowed, 'genesis-console.jsonl')))

    def test_validate_log_path_still_rejects_argument_types(self):
        for value in (None, 42, ''):
            with self.subTest(value=repr(value)):
                with self.assertRaises(ValueError):
                    bridge.validate_log_path(value)

    def test_validate_log_path_rejects_a_directory(self):
        directory = os.path.join(self.allowed, 'genesis-console.jsonl')
        os.makedirs(directory)
        with self._env(), self.assertRaisesRegex(ValueError, 'directory'):
            bridge.validate_log_path(directory)


class UnreadableLogPathTest(unittest.TestCase):
    """F4: a NUL/empty/directory path returns a dict instead of raising."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)

    def _assert_structured(self, result):
        self.assertIsInstance(result, dict)
        self.assertIs(result['ok'], False)
        self.assertTrue(result['error'])
        self.assertIn('GENESIS_MCP_CONSOLE_LOG_DIR', result['hint'])
        if 'records' in result:
            self.assertEqual(result['records'], [])

    def test_nul_path_never_raises(self):
        for function in (bridge.read_log, bridge.probe_log):
            with self.subTest(function=function.__name__):
                self._assert_structured(
                    function('C:\\logs\\genesis\x00-console.jsonl'))

    def test_empty_path_never_raises(self):
        for function in (bridge.read_log, bridge.probe_log):
            with self.subTest(function=function.__name__):
                result = function('')
                self._assert_structured(result)
                self.assertIn('non-empty', result['error'])

    def test_directory_path_never_raises(self):
        directory = os.path.join(self._tmp.name, 'genesis-console.jsonl')
        os.makedirs(directory)
        for function in (bridge.read_log, bridge.probe_log):
            with self.subTest(function=function.__name__):
                result = function(directory)
                self._assert_structured(result)
                self.assertIn('directory', result['error'])


# ---------------------------------------------------------------------------
# attach_or_bridge()
# ---------------------------------------------------------------------------
class AttachOrBridgeTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.log_path = os.path.join(self._tmp.name, 'genesis-console.jsonl')

    def test_direct_success_reports_mode_direct(self):
        snapshot = {'ok': True, 'source': 'snapshot', 'rows_read': 2,
                    'records': [command_record('disp_on')], 'record_count': 1,
                    'target': {'pid': 15852, 'process': 'get.exe', 'title': 'Genesis'},
                    'warnings': [], 'truncated': False}
        with mock.patch.object(gc, 'snapshot', return_value=snapshot) as reader:
            result = bridge.attach_or_bridge(pid=15852, log_path=self.log_path,
                                             tail_lines=40)
        reader.assert_called_once_with(pid=15852, title='', tail_lines=40)
        self.assertEqual(result['mode'], 'direct')
        self.assertIsNone(result['direct_error'])
        self.assertTrue(result['ok'])
        self.assertEqual(result['count'], 1)
        self.assertEqual(result['records'][0]['command'], 'disp_on')
        self.assertFalse(result['bridge_log_exists'])
        self.assertIs(result['bridge_log']['exists'], False)

    def test_direct_success_reports_an_existing_bridge_log(self):
        write_records(self.log_path, [command_record('disp_on')])
        snapshot = {'ok': True, 'records': [], 'record_count': 0,
                    'target': {'pid': 1, 'process': 'get.exe', 'title': 'x'},
                    'warnings': []}
        with mock.patch.object(gc, 'snapshot', return_value=snapshot):
            result = bridge.attach_or_bridge(pid=15852, log_path=self.log_path)
        self.assertEqual(result['mode'], 'direct')
        self.assertTrue(result['bridge_log_exists'])
        self.assertTrue(result['bridge_log']['exists'])
        self.assertIn('bridge_note', result)

    def test_winerror5_falls_back_to_the_bridge_log(self):
        write_records(self.log_path, [command_record('disp_on')])
        denied = {'ok': False,
                  'error': 'AttachConsole(15852) failed (WinError 5)',
                  'hint': 'AttachConsole can fail when the console is elevated.'}
        with mock.patch.object(gc, 'snapshot', return_value=denied):
            result = bridge.attach_or_bridge(pid=15852, log_path=self.log_path)
        self.assertEqual(result['mode'], 'bridge')
        self.assertIn('WinError 5', result['direct_error'])
        self.assertTrue(result['ok'])
        self.assertEqual(result['count'], 1)
        self.assertEqual(result['records'][0]['command'], 'disp_on')
        self.assertEqual(result['last_seq'], 1)
        self.assertTrue(result['bridge_log_exists'])
        self.assertIn('start_console_tailer.cmd', result['next_step'])
        self.assertIn('--serve', result['hint'])

    def test_access_denied_variants_fall_back(self):
        for error in ('CreateFileW("CONOUT$") failed (WinError 5)',
                      'AttachConsole failed: ERROR_ACCESS_DENIED',
                      'Access is denied.'):
            write_records(self.log_path, [command_record('disp_on')])
            with mock.patch.object(gc, 'snapshot',
                                   return_value={'ok': False, 'error': error,
                                                 'hint': 'elevate'}):
                result = bridge.attach_or_bridge(pid=15852, log_path=self.log_path)
            self.assertEqual(result['mode'], 'bridge', error)
            self.assertEqual(result['direct_error'], error)
            self.assertTrue(result['ok'], error)

    def test_bridge_fallback_without_a_log_is_actionable(self):
        denied = {'ok': False, 'error': 'AttachConsole(9) failed (WinError 5)',
                  'hint': 'elevate'}
        with mock.patch.object(gc, 'snapshot', return_value=denied):
            result = bridge.attach_or_bridge(pid=9, log_path=self.log_path)
        self.assertEqual(result['mode'], 'bridge')
        self.assertFalse(result['ok'])
        self.assertEqual(result['count'], 0)
        self.assertFalse(result['bridge_log_exists'])
        self.assertIn('start_console_tailer.cmd', result['hint'])
        self.assertIn('--serve', result['hint'])
        self.assertIn('--log', result['hint'])

    def test_non_access_failure_does_not_fall_back(self):
        write_records(self.log_path, [command_record('disp_on')])
        failure = {'ok': False, 'error': 'no running process with pid 999',
                   'hint': 'pass a live pid'}
        with mock.patch.object(gc, 'snapshot', return_value=failure):
            result = bridge.attach_or_bridge(pid=999, log_path=self.log_path)
        self.assertEqual(result['mode'], 'direct')
        self.assertFalse(result['ok'])
        self.assertEqual(result['direct_error'], 'no running process with pid 999')
        self.assertEqual(result['records'], [])
        self.assertIn('integrity', result['next_step'])
        self.assertTrue(result['bridge_log_exists'])

    def test_snapshot_exception_becomes_a_dict(self):
        with mock.patch.object(gc, 'snapshot', side_effect=OSError('boom')):
            result = bridge.attach_or_bridge(pid=15852, log_path=self.log_path)
        self.assertEqual(result['mode'], 'direct')
        self.assertFalse(result['ok'])
        self.assertIn('OSError', result['direct_error'])
        self.assertIn('boom', result['direct_error'])

    def test_invalid_arguments_never_raise(self):
        failure = {'ok': False, 'error': 'no console', 'hint': 'start Genesis'}
        with mock.patch.object(gc, 'snapshot', return_value=failure):
            for kwargs in ({'pid': 0}, {'pid': True}, {'title': 'a\nb'}):
                result = bridge.attach_or_bridge(log_path=self.log_path, **kwargs)
                self.assertIsInstance(result, dict, repr(kwargs))
                self.assertFalse(result['ok'], repr(kwargs))
                self.assertEqual(result['mode'], 'direct', repr(kwargs))

    def test_invalid_log_path_raises_value_error(self):
        for log_path in ('', None, 42):
            with self.assertRaises(ValueError, msg=repr(log_path)):
                bridge.attach_or_bridge(log_path=log_path)

    def test_bridge_mode_includes_the_log_probe(self):
        write_records(self.log_path, [command_record('disp_on'),
                                      error_record('open_entity,job=j')])
        denied = {'ok': False, 'error': 'AttachConsole(15852) failed (WinError 5)'}
        with mock.patch.object(gc, 'snapshot', return_value=denied):
            result = bridge.attach_or_bridge(pid=15852, log_path=self.log_path)
        self.assertEqual(result['bridge_log']['last_seq'], 2)
        self.assertEqual(result['mode'], 'bridge')
        self.assertIsNone(result['age_note'])
        self.assertIn(result['records'][0]['command'], ('disp_on', 'open_entity,job=j'))

    def test_fallback_does_not_read_a_log_outside_the_allowed_roots(self):
        outside = os.path.abspath(os.path.join(os.sep, 'no-such-dir',
                                               'desktop-next-1.jsonl'))
        denied = {'ok': False, 'error': 'AttachConsole(15852) failed (WinError 5)'}
        with mock.patch.object(gc, 'snapshot', return_value=denied):
            result = bridge.attach_or_bridge(pid=15852, log_path=outside)
        self.assertEqual(result['mode'], 'bridge')
        self.assertIs(result['ok'], False)
        self.assertIn('GENESIS_MCP_CONSOLE_LOG_DIR', result['hint'])
        self.assertEqual(result['records'], [])


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------
class CliTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.log_path = os.path.join(self._tmp.name, 'genesis-console.jsonl')

    def _run(self, argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = bridge.main(argv)
        return code, out.getvalue(), err.getvalue()

    def test_help_exits_zero(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            with self.assertRaises(SystemExit) as raised:
                bridge.main(['--help'])
        self.assertEqual(raised.exception.code, 0)
        text = out.getvalue()
        for option in ('--serve', '--read', '--probe', '--auto', '--pid',
                       '--log', '--poll-ms', '--tail-rows'):
            self.assertIn(option, text)

    def test_unknown_argument_exits_two(self):
        with contextlib.redirect_stdout(io.StringIO()), \
                contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit) as raised:
                bridge.main(['--not-an-option'])
        self.assertEqual(raised.exception.code, 2)

    def test_no_mode_prints_help_and_returns_two(self):
        code, out, _err = self._run([])
        self.assertEqual(code, 2)
        self.assertIn('--serve', out)

    def test_serve_validation_fails_before_any_attach(self):
        code, _out, err = self._run(['--serve', '--max-seconds', '-1',
                                     '--log', self.log_path])
        self.assertEqual(code, 2)
        self.assertIn('max_seconds', err)
        self.assertFalse(os.path.exists(self.log_path))

    def test_probe_cli(self):
        code, out, _err = self._run(['--probe', '--log', self.log_path])
        self.assertEqual(code, 1)
        self.assertFalse(json.loads(out)['exists'])
        write_records(self.log_path, [command_record('disp_on')])
        code, out, _err = self._run(['--probe', '--log', self.log_path])
        self.assertEqual(code, 0)
        payload = json.loads(out)
        self.assertTrue(payload['exists'])
        self.assertEqual(payload['last_seq'], 1)

    def test_read_cli_filters_and_raw(self):
        write_records(self.log_path, [command_record('disp_on'),
                                      error_record('open_entity,job=j')])
        code, out, _err = self._run(['--read', '--log', self.log_path,
                                     '--limit', '1'])
        self.assertEqual(code, 0)
        payload = json.loads(out)
        self.assertEqual(payload['count'], 1)
        self.assertEqual(payload['records'][0]['command'], 'open_entity,job=j')
        self.assertNotIn('raw', payload['records'][0])
        code, out, _err = self._run(['--read', '--log', self.log_path,
                                     '--only-failures', '--include-raw'])
        self.assertEqual(code, 0)
        payload = json.loads(out)
        self.assertEqual(payload['count'], 1)
        self.assertIn('raw', payload['records'][0])
        code, out, _err = self._run(['--read', '--log', self.log_path,
                                     '--limit', '0'])
        self.assertEqual(code, 2)
        self.assertIn('limit', _err)

    def test_read_cli_missing_log_returns_one(self):
        code, out, _err = self._run(['--read', '--log', self.log_path])
        self.assertEqual(code, 1)
        payload = json.loads(out)
        self.assertFalse(payload['ok'])
        self.assertIn('hint', payload)

    def test_auto_cli_uses_the_bridge_on_winerror5(self):
        write_records(self.log_path, [command_record('disp_on')])
        denied = {'ok': False, 'error': 'AttachConsole(15852) failed (WinError 5)'}
        with mock.patch.object(gc, 'snapshot', return_value=denied):
            code, out, _err = self._run(['--auto', '--pid', '15852',
                                         '--log', self.log_path])
        self.assertEqual(code, 0)
        payload = json.loads(out)
        self.assertEqual(payload['mode'], 'bridge')
        self.assertEqual(payload['count'], 1)


# ---------------------------------------------------------------------------
# Import safety / standard-library only
# ---------------------------------------------------------------------------
class ImportSafetyTest(unittest.TestCase):
    def test_import_is_inert_in_this_process(self):
        # Parsing/reading never attaches in this process: genesis_console only
        # ever attaches in a child, and this module never attaches at import.
        self.assertEqual(gc._ATTACH_CALLS, 0)
        self.assertFalse(hasattr(bridge, 'server'))
        self.assertNotIn('psutil', dir(bridge))
        self.assertTrue(callable(bridge.serve))
        self.assertTrue(bridge.DEFAULT_LOG_PATH.endswith('genesis-console.jsonl'))
        self.assertTrue(bridge.DEFAULT_LOG_PATH.startswith(bridge.REPO_DIR))

    def test_fresh_interpreter_import_is_inert(self):
        code = ('import sys, genesis_console, genesis_console_bridge as b; '
                'print(b.DEFAULT_LOG_PATH.endswith(".jsonl"), '
                '"psutil" in sys.modules, "server" in sys.modules, '
                'genesis_console._ATTACH_CALLS, genesis_console._CHILD_SPAWNS, '
                'b.start_command().startswith("Run"))')
        completed = subprocess.run([sys.executable, '-B', '-c', code],
                                   cwd=REPO_DIR, stdin=subprocess.DEVNULL,
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                   timeout=120)
        stdout = completed.stdout.decode('utf-8', 'replace').strip()
        stderr = completed.stderr.decode('utf-8', 'replace').strip()
        self.assertEqual(completed.returncode, 0, stderr)
        self.assertEqual(stdout, 'True False False 0 0 True')
        self.assertEqual(stderr, '')

    def test_stop_path_and_start_command_are_consistent(self):
        log_path = os.path.join(REPO_DIR, 'workspace', 'reports',
                                'genesis-console.jsonl')
        self.assertEqual(bridge.stop_path_for(log_path), log_path + '.stop')
        command = bridge.start_command(log_path, pid=15852)
        self.assertIn('start_console_tailer.cmd', command)
        self.assertIn('--serve', command)
        self.assertIn('--pid 15852', command)
        self.assertIn('python.exe', command)
        self.assertIn(log_path, command)
        self.assertNotIn('  ', command)


if __name__ == '__main__':
    unittest.main(verbosity=2)
