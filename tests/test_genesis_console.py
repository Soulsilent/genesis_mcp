# -*- coding: utf-8 -*-
r"""Offline, deterministic tests for ``genesis_console``.

Run with either interpreter (pytest is not installed in this venv)::

    .\.venv\Scripts\python.exe -B -m unittest tests.test_genesis_console -v
    .\.venv\Scripts\python.exe -B -m unittest discover -s tests -v

No Win32 call is made and no console is attached: the console layer is
monkeypatched, and the live test at the bottom is skipped unless a Genesis
``get.exe`` console is actually reachable.
"""
from __future__ import annotations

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

import genesis_console as gc  # noqa: E402  (import after sys.path fix)

WIDTH = 120
STAMP = '05Dec2026.104434.316'


# ---------------------------------------------------------------------------
# Synthetic console helpers (they mimic the measured layout, not a real console)
# ---------------------------------------------------------------------------
def banner(marker='COMMAND', stamp=STAMP):
    """Build an 80-character record banner exactly like Genesis prints it."""
    rest = stamp + ' GFX 15852 1 03.05(187654)(05) Windows'
    head = '*' * 11 + marker
    text = head + ' ' * (80 - len(head) - len(rest)) + rest
    assert len(text) == 80, len(text)
    return text


def console_rows(lines, width=WIDTH):
    """Turn logical lines into physical-row payloads like the sampler emits.

    Each row is padded with spaces to *width* cells and then passed through the
    module's own ``_row_payload`` (which rstrips and marks wrapped rows), so the
    tests exercise the production path.
    """
    rows = []
    for line in lines:
        if len(line) <= width:
            rows.append(gc._row_payload(line.ljust(width), width))
            continue
        for start in range(0, len(line), width):
            chunk = line[start:start + width]
            rows.append(gc._row_payload(chunk.ljust(width), width))
    return rows


def records_from(*lines, **kwargs):
    width = kwargs.get('width', WIDTH)
    return gc.parse_records(gc.assemble_lines(console_rows(list(lines), width)))


# ---------------------------------------------------------------------------
# Layout / reassembly
# ---------------------------------------------------------------------------
class LayoutTest(unittest.TestCase):
    def test_banner_is_eighty_chars(self):
        for marker in ('COMMAND', 'WARNING', 'ERROR', 'INTERNAL'):
            self.assertEqual(len(banner(marker)), 80)

    def test_row_payload_keeps_padding_and_marks_wrap(self):
        row = gc._row_payload(banner() + ' ' * 40, WIDTH)
        self.assertEqual(row['s'], banner() + ' ' * 40)   # verbatim cells
        self.assertEqual(row['s'].rstrip(), banner())
        self.assertFalse(row['f'])
        self.assertFalse(row['a'])

    def test_wrapped_row_is_full(self):
        text = 'x' * WIDTH
        self.assertTrue(gc.row_is_full(text, WIDTH))
        self.assertTrue(gc.row_is_full(text + '   ', WIDTH))
        self.assertFalse(gc.row_is_full('x' * (WIDTH - 1), WIDTH))

    def test_wide_characters_occupy_two_cells(self):
        # 60 full-width characters fill a 120-cell row but are only 60 chars.
        self.assertEqual(gc._cells('中' * 60), WIDTH)
        self.assertTrue(gc.row_is_full('中' * 60, WIDTH))
        self.assertFalse(gc.row_is_full('中' * 59, WIDTH))
        self.assertTrue(gc.row_is_full('a' * 100 + '中' * 10, WIDTH))

    def test_command_split_across_rows_is_reassembled(self):
        # At 16 cells the banner really does split as "***********COMMA" /
        # "ND    05Dec2026." - the module must join the rows and still parse it.
        narrow = 16
        header = banner()
        self.assertEqual(header[:narrow], '***********COMMA')
        self.assertEqual(header[narrow:2 * narrow], 'ND    05Dec2026.')
        rows = console_rows([header, 'disp_on (-1)'], width=narrow)
        lines = gc.assemble_lines(rows)
        self.assertEqual(lines, [header + 'disp_on (-1)'])
        records = gc.parse_records(lines)
        self.assertEqual(records[0]['kind'], 'command')
        self.assertEqual(records[0]['command'], 'disp_on')
        self.assertEqual(records[0]['status'], -1)

    def test_wrapped_banner_is_reassembled_at_a_narrow_width(self):
        # 18-cell console: the 80-character banner wraps into 5 rows and every
        # chunk ends on a non-space cell, so the rows join back exactly.
        narrow = 18
        header = banner()
        rows = console_rows([header], width=narrow)
        self.assertEqual(len(rows), 5)
        self.assertTrue(all(row['f'] for row in rows[:-1]))
        self.assertFalse(rows[-1]['f'])
        self.assertEqual(gc.assemble_lines(rows), [header])

    def test_padded_banner_does_not_join_the_command_row(self):
        rows = console_rows([banner(), 'work_layer,name=gbl (22)'])
        self.assertFalse(rows[0]['f'])
        self.assertEqual(len(gc.assemble_lines(rows)), 2)

    def test_long_command_wraps_and_joins(self):
        command = ('script_run,name=C:/Python/Python38/python.exe,dirmode=global,'
                   'params=C:/genesis/tmp/gw_probe_shebang_scripts/long_name.py,'
                   'env1=job=r1t12939v1,env2=step=edit,env3=runmode=T')
        self.assertGreater(len(command), WIDTH)
        records = records_from(banner(), command + ' (-1)')
        self.assertEqual(records[0]['command'], command)
        self.assertEqual(records[0]['status'], -1)

    def test_status_that_landed_alone_on_the_next_row_is_repaired(self):
        # A wrapped row whose 120th cell was a space: rstrip hides the wrap, so
        # the command row looks one cell short of the buffer width.
        payload = 'sel_copy_other,dest=layer_name,target_layer=ss1,invert=no,dx=0,dy=0,size=0,' \
                  'x_anchor=0,y_anchor=0,rotation=0,mirror=none'
        self.assertEqual(len(payload), 119)
        rows = console_rows([banner(), payload + ' ', '(31)'])
        self.assertFalse(rows[1]['f'])
        self.assertTrue(rows[1]['a'])
        records = gc.parse_records(gc.assemble_lines(rows))
        self.assertEqual(records[0]['status'], 31)
        self.assertEqual(records[0]['command'], payload)

    def test_wrapped_row_ending_in_a_space_is_joined(self):
        # Same ambiguity in the middle of a command: it must continue.
        command = 'a' * 119 + ' ' + 'b' * 20
        rows = console_rows([banner(), command + ' (22)'])
        self.assertFalse(rows[1]['f'])
        self.assertTrue(rows[1]['a'])
        records = gc.parse_records(gc.assemble_lines(rows))
        self.assertEqual(records[0]['command'], command)
        self.assertEqual(records[0]['status'], 22)

    def test_empty_row_closes_a_line(self):
        rows = [{'s': banner(), 'f': False}, {'s': '', 'f': False},
                {'s': 'disp_on (-1)', 'f': False}]
        self.assertEqual(gc.assemble_lines(rows), [banner(), 'disp_on (-1)'])

    def test_embedded_banner_is_split_out(self):
        # Pathological: a payload of exactly 120 cells joins the next banner.
        records = records_from(banner(), 'disp_on (-1)', 'x' * WIDTH,
                               banner(stamp='05Dec2026.104435.000'), 'origin_on (-1)')
        kinds = [record['kind'] for record in records]
        self.assertEqual(kinds, ['command', 'output', 'command'])
        self.assertEqual(records[2]['command'], 'origin_on')
        self.assertEqual(records[2]['status'], -1)


    def test_cjk_payload_is_parsed(self):
        # Wide characters are one WCHAR but two cells; the normalizer must keep
        # the text intact (the console read itself is one row per API call).
        command = 'set_group,group=测试组'
        records = records_from(banner(), command + ' (22)')
        self.assertEqual(records[0]['command'], command)
        self.assertEqual(records[0]['status'], 22)

    def test_cjk_payload_that_fills_the_row_is_joined(self):
        # 40 CJK characters (80 cells) + 20 ASCII = 100 cells, then wrap.
        command = 'info,args=' + '测' * 40 + 'tail'
        records = records_from(banner(), command + ' (-1)')
        self.assertEqual(records[0]['command'], command)
        self.assertEqual(records[0]['status'], -1)


# ---------------------------------------------------------------------------
# Record parsing
# ---------------------------------------------------------------------------
class ParseTest(unittest.TestCase):
    def test_command_record_fields(self):
        records = records_from(banner(), 'disp_on (-1)')
        self.assertEqual(len(records), 1)
        record = records[0]
        self.assertEqual(record['kind'], 'command')
        self.assertEqual(record['seq'], 0)
        self.assertEqual(record['timestamp'], STAMP)
        self.assertEqual(record['pid'], 15852)
        self.assertEqual(record['version'], '03.05(187654)(05)')
        self.assertEqual(record['command'], 'disp_on')
        self.assertEqual(record['status'], -1)
        self.assertIsNone(record['ok'])
        self.assertFalse(record['has_error'])
        self.assertEqual(record['error_lines'], [])
        self.assertEqual(record['source'], 'parse')
        self.assertIn('not a Genesis return code', record['error_description'])
        self.assertIn(banner(), record['raw'])
        self.assertIn('disp_on (-1)', record['raw'])

    def test_multi_digit_statuses(self):
        for value in ('22', '25', '10004', '31', '0', '-1'):
            records = records_from(banner(), 'get_units (%s)' % value)
            self.assertEqual(records[0]['status'], int(value), value)
            self.assertIsNone(records[0]['ok'], value)

    def test_leading_space_is_stripped(self):
        records = records_from(banner(), ' script_run,name=C:/x.py (-1)')
        self.assertEqual(records[0]['command'], 'script_run,name=C:/x.py')

    def test_command_without_status(self):
        records = records_from(banner(), 'get_units')
        self.assertEqual(records[0]['command'], 'get_units')
        self.assertIsNone(records[0]['status'])
        self.assertIsNone(records[0]['ok'])

    def test_status_in_the_middle_uses_the_last_paren(self):
        records = records_from(banner(), 'info,t=-t layer -d X (2) (-1)')
        self.assertEqual(records[0]['status'], -1)
        self.assertEqual(records[0]['command'], 'info,t=-t layer -d X (2)')

    def test_bare_value_lines_become_output_records(self):
        records = records_from('42', 'UNITS', banner(), 'get_units (22)')
        self.assertEqual(records[0]['kind'], 'output')
        self.assertEqual(records[0]['bare_lines'], ['42'])
        self.assertEqual(records[0]['raw'], '42')
        self.assertIsNone(records[0]['command'])
        self.assertIsNone(records[0]['ok'])
        self.assertEqual(records[1]['kind'], 'output')
        self.assertEqual(records[2]['kind'], 'command')

    def test_output_never_becomes_a_command(self):
        records = records_from('some random text (not a record)', 'another line')
        self.assertEqual([record['kind'] for record in records], ['output', 'output'])

    def test_error_banner_and_status_raised_attach_to_the_command(self):
        records = records_from(
            banner(), 'open_entity,job=j1,type=step,name=,iconic = no (-1)',
            banner('ERROR', '05Dec2026.080857.972'),
            "step '' has an access/naming problem",
            'Status raised : module - dml_data.c, line - 1787',
            'Status raised : module - gen_line.c, line - 508')
        self.assertEqual(len(records), 1)
        record = records[0]
        self.assertTrue(record['has_error'])
        self.assertEqual(len(record['error_lines']), 4)
        self.assertIn("step '' has an access/naming problem", record['error_lines'])
        self.assertIn('Status raised : module - dml_data.c, line - 1787', record['error_lines'])
        self.assertEqual(record['status'], -1)
        self.assertIsNone(record['ok'])

    def test_internal_banner_message_is_kept_with_its_banner(self):
        records = records_from(
            banner(), 'info,args=-t layer -d LAYER_LIST (22)',
            banner('INTERNAL', '05Dec2026.103342.761'),
            'file/dir causing error :',
            banner('INTERNAL', '05Dec2026.103342.762'),
            'WINDOWS fopen call error : 系统找不到指定的路径。',
            ' at gen_fs.c 3576')
        record = records[0]
        self.assertTrue(record['has_error'])
        self.assertIn('file/dir causing error :', record['error_lines'])
        self.assertIn('WINDOWS fopen call error : 系统找不到指定的路径。', record['error_lines'])
        self.assertIn(' at gen_fs.c 3576', record['error_lines'])

    def test_shell_error_lines_attach(self):
        records = records_from(
            banner(), 'script_run,name=C:/x.py (-1)',
            '锘? Command not found.',
            'import: Command not found.',
            "Badly placed ()'s.")
        self.assertTrue(records[0]['has_error'])
        self.assertEqual(len(records[0]['error_lines']), 3)

    def test_warning_record_does_not_set_has_error(self):
        records = records_from(banner('WARNING', '05Dec2026.081030.002'),
                               'Layer gto - text feature "D1" was broken')
        self.assertEqual(records[0]['kind'], 'warning')
        self.assertFalse(records[0]['has_error'])
        self.assertEqual(records[0]['warning_lines'][1],
                         'Layer gto - text feature "D1" was broken')

    def test_standalone_error_at_window_start(self):
        records = records_from(banner('ERROR', '05Dec2026.080857.972'),
                               'unable to open the output file -')
        self.assertEqual(records[0]['kind'], 'error')
        self.assertTrue(records[0]['has_error'])
        self.assertIn('unable to open the output file -', records[0]['error_lines'])

    def test_banner_with_no_payload(self):
        records = records_from(banner())
        self.assertEqual(records[0]['kind'], 'command')
        self.assertIsNone(records[0]['command'])
        self.assertIsNone(records[0]['status'])

    def test_seq_is_document_order(self):
        records = records_from('a', banner(), 'disp_on (-1)', 'b',
                               banner(stamp='05Dec2026.104435.000'), 'origin_on (-1)')
        self.assertEqual([record['kind'] for record in records],
                         ['output', 'command', 'output', 'command'])
        self.assertEqual([record['seq'] for record in records], [0, 1, 2, 3])

    def test_parse_records_empty(self):
        self.assertEqual(gc.parse_records([]), [])
        self.assertEqual(gc.parse_records(None), [])

    def test_every_line_is_accounted_for(self):
        lines = [banner(), 'disp_on (-1)', '42', banner('WARNING'), 'w',
                 banner('ERROR'), 'e', 'Status raised : module - x.c, line - 1']
        records = gc.parse_records(lines)
        seen = []
        for record in records:
            seen.extend(record['raw'].split('\n'))
            seen.extend(record['error_lines'])
            seen.extend(record['warning_lines'])
            seen.extend(record['bare_lines'])
        for line in lines:
            self.assertIn(line, seen, line)


# ---------------------------------------------------------------------------
# Catalog and status text
# ---------------------------------------------------------------------------
CATALOG_TEXT = (
    '$acp $1012000 Internal Error\n'
    '$cam $1003003 \n'
    '#321004 Stackup element not found\n'
    'Contact your service representative for\n'
    'instructions\n'
    '$dup $5001 First wins\n'
    '$dup $5001 Second loses\n'
    '$gen $7 Caf\xe9\n'
)


class CatalogTest(unittest.TestCase):
    def _write_catalog(self, tmp):
        errs = os.path.join(tmp, 'all', 'errs')
        os.makedirs(errs)
        path = os.path.join(errs, 'ALL_ERRS')
        with open(path, 'wb') as handle:
            handle.write(CATALOG_TEXT.encode('latin-1'))
        return path

    def test_load_from_installation_root(self):
        with tempfile.TemporaryDirectory() as tmp:
            self._write_catalog(tmp)
            catalog = gc.load_error_catalog(tmp)
        self.assertEqual(catalog[1012000], 'Internal Error')
        self.assertEqual(catalog[321004], 'Stackup element not found')
        self.assertEqual(catalog[5001], 'First wins')
        self.assertEqual(catalog[7], 'Café')

    def test_empty_description_is_kept(self):
        with tempfile.TemporaryDirectory() as tmp:
            self._write_catalog(tmp)
            catalog = gc.load_error_catalog(tmp)
        self.assertIn(1003003, catalog)
        self.assertEqual(catalog[1003003], '')

    def test_continuation_lines_are_not_records(self):
        with tempfile.TemporaryDirectory() as tmp:
            self._write_catalog(tmp)
            catalog = gc.load_error_catalog(tmp)
        self.assertNotIn(0, catalog)
        self.assertEqual(len(catalog), 5)

    def test_accepts_the_file_path_and_the_errs_directory(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = self._write_catalog(tmp)
            for target in (path, os.path.dirname(path)):
                self.assertEqual(gc.load_error_catalog(target)[1012000], 'Internal Error')

    def test_missing_or_invalid_path_returns_empty(self):
        self.assertEqual(gc.load_error_catalog('C:/no/such/place/ALL_ERRS'), {})
        self.assertEqual(gc.load_error_catalog(None), {})
        self.assertEqual(gc.load_error_catalog(42), {})

    def test_cache_returns_an_independent_copy(self):
        with tempfile.TemporaryDirectory() as tmp:
            self._write_catalog(tmp)
            first = gc.load_error_catalog(tmp)
            first[999999] = 'mutated'
            second = gc.load_error_catalog(tmp)
        self.assertNotIn(999999, second)

    def test_describe_status_transport_domain(self):
        catalog = {1012000: 'Internal Error', 10004: 'Script exited'}
        self.assertEqual(gc.describe_status(catalog, 0), 'status 0 (success)')
        self.assertEqual(gc.describe_status(catalog, 10004), 'Script exited')
        self.assertIn('sentinel', gc.describe_status(catalog, -1))
        self.assertIn('not found', gc.describe_status(catalog, 999999))
        self.assertIn('could not be loaded', gc.describe_status({}, 42))
        self.assertIn('not an integer', gc.describe_status(catalog, 'nope'))
        self.assertIn('no Genesis status', gc.describe_status(catalog, None))

    def test_describe_status_console_domain(self):
        text = gc.describe_status(None, 22, domain='console')
        self.assertIn('not a Genesis return code', text)
        self.assertIn('meaning unknown', text)
        self.assertIn('not a Genesis return code', gc.describe_console_value(-1))
        self.assertIn('no parenthesised echo value', gc.describe_console_value(None))

    def test_console_values_are_never_looked_up_in_the_catalog(self):
        # 22 is not an ALL_ERRS code; even if a catalog contains it, the console
        # description must not use it.
        text = gc.describe_status({22: 'should not be used'}, 22, domain='console')
        self.assertNotIn('should not be used', text)


# ---------------------------------------------------------------------------
# Analysis
# ---------------------------------------------------------------------------
class AnalyzeTest(unittest.TestCase):
    def test_counts_and_errors(self):
        records = records_from(
            '42',
            banner(), 'disp_on (-1)',
            banner(stamp='05Dec2026.104435.000'), 'open_entity,job=j (-1)',
            banner('ERROR', '05Dec2026.104436.000'), 'cannot open step',
            'Status raised : module - a.c, line - 1')
        analysis = gc.analyze_records(records)
        self.assertTrue(analysis['ok'])
        self.assertEqual(analysis['record_count'], 3)
        self.assertEqual(analysis['command_count'], 2)
        self.assertEqual(analysis['output_count'], 1)
        self.assertEqual(analysis['has_error_count'], 1)
        self.assertEqual(analysis['failure_count'], 1)
        self.assertEqual(analysis['status_counts'], {'-1': 2})
        self.assertEqual(analysis['commands'], {'disp_on': 1, 'open_entity': 1})
        self.assertEqual(analysis['pids'], [15852])
        self.assertEqual(len(analysis['errors']), 1)
        self.assertEqual(analysis['errors'][0]['command'], 'open_entity,job=j')
        self.assertIn('not a genesis return code', analysis['console_status_note'].lower())
        self.assertIn('not proof of data effects', analysis['warning'])
        self.assertIs(analysis['failures'], analysis['errors'])
        self.assertEqual(analysis['catalog_size'], 0)

    def test_analysis_never_raises_on_junk(self):
        analysis = gc.analyze_records([None, {}, {'kind': 'output'}, {'status': 'x'}])
        self.assertTrue(analysis['ok'])
        self.assertEqual(analysis['record_count'], 4)


# ---------------------------------------------------------------------------
# Snapshot (no child process, no console)
# ---------------------------------------------------------------------------
class SnapshotTest(unittest.TestCase):
    def _payload(self, lines):
        return {'ok': True, 'pid': 15852, 'process': 'get.exe', 'title': 'Genesis',
                'width': WIDTH, 'height': 9001, 'cursor': 5000,
                'rows': console_rows(lines)}

    def test_success(self):
        payload = self._payload([banner(), 'disp_on (-1)'])
        with mock.patch.object(gc, '_run_child', return_value=(payload, '')) as runner:
            result = gc.snapshot(pid=15852, tail_lines=2)
        runner.assert_called_once()
        self.assertTrue(result['ok'])
        self.assertEqual(result['source'], 'snapshot')
        self.assertEqual(result['rows_read'], 2)
        self.assertEqual(result['record_count'], 1)
        self.assertEqual(result['records'][0]['source'], 'snapshot')
        self.assertEqual(result['target'],
                         {'pid': 15852, 'process': 'get.exe', 'title': 'Genesis'})
        self.assertIsNone(result['records'][0]['ok'])
        self.assertEqual(result['error_count'], 0)
        self.assertIn('warning', result)

    def test_window_starting_mid_record_is_truncated(self):
        payload = self._payload(['disp_on (-1)'])
        with mock.patch.object(gc, '_run_child', return_value=(payload, '')):
            result = gc.snapshot(pid=15852, tail_lines=1)
        self.assertTrue(result['ok'])
        self.assertTrue(result['truncated'])
        self.assertEqual(result['records'][0]['kind'], 'output')
        self.assertTrue(any('starts inside a record' in item for item in result['warnings']))

    def test_child_timeout_is_a_dict_not_an_exception(self):
        with mock.patch.object(gc, '_run_child',
                               return_value=(None, 'console read timed out after 1.0 s')):
            result = gc.snapshot(pid=15852, timeout=1.0)
        self.assertFalse(result['ok'])
        self.assertIn('timed out', result['error'])
        self.assertTrue(result['hint'])
        self.assertEqual(result['records'], [])
        self.assertEqual(result['target']['pid'], None)

    def test_attach_denied_is_a_dict(self):
        payload = {'ok': False, 'error': 'AttachConsole(9) failed (WinError 5)',
                   'hint': 'elevation', 'target': {'pid': 9, 'process': 'get.exe',
                                                   'title': ''}}
        with mock.patch.object(gc, '_run_child', return_value=(payload, '')):
            result = gc.snapshot(pid=9)
        self.assertFalse(result['ok'])
        self.assertIn('AttachConsole', result['error'])
        self.assertEqual(result['hint'], 'elevation')
        self.assertEqual(result['target']['pid'], 9)

    def test_no_target_found_is_a_dict(self):
        payload = {'ok': False, 'error': 'no console window looks like Genesis',
                   'hint': 'Pass pid=...', 'target': {'pid': None, 'process': None,
                                                     'title': None}}
        with mock.patch.object(gc, '_run_child', return_value=(payload, '')):
            result = gc.snapshot()
        self.assertFalse(result['ok'])
        self.assertIn('no console window', result['error'])

    def test_invalid_arguments_raise(self):
        for kwargs in ({'tail_lines': 0}, {'tail_lines': True}, {'pid': 0},
                       {'pid': True}, {'timeout': 0}, {'title': 'a\nb'},
                       {'title': 'x' * 300}):
            with self.assertRaises(ValueError, msg=repr(kwargs)):
                gc.snapshot(**kwargs)

    def test_no_child_is_spawned_when_run_child_is_patched(self):
        payload = self._payload([banner(), 'disp_on (-1)'])
        before = gc._CHILD_SPAWNS
        with mock.patch.object(gc, '_run_child', return_value=(payload, '')) as runner:
            gc.snapshot(pid=15852, tail_lines=2)
        self.assertEqual(gc._CHILD_SPAWNS, before)
        # The patch only proves something if the production code really goes
        # through this seam, with the child argv snapshot would spawn.
        runner.assert_called_once_with(['--snapshot', '--tail', '2', '--pid', '15852'],
                                       15.0)


# ---------------------------------------------------------------------------
# Console enumeration
# ---------------------------------------------------------------------------
class ListConsolesTest(unittest.TestCase):
    def test_is_genesis_is_derived_from_the_process_name(self):
        windows = [{'pid': 1, 'title': 'cmd'}, {'pid': 2, 'title': 'other'}]
        names = {1: 'get.exe', 2: 'notepad.exe'}
        with mock.patch.object(gc, '_enum_console_windows', return_value=windows), \
                mock.patch.object(gc, '_process_name', side_effect=lambda pid: names[pid]):
            consoles = gc.list_consoles()
        self.assertEqual(consoles, [
            {'pid': 1, 'process': 'get.exe', 'title': 'cmd', 'is_genesis': True},
            {'pid': 2, 'process': 'notepad.exe', 'title': 'other', 'is_genesis': False},
        ])

    def test_no_windows_is_an_empty_list(self):
        with mock.patch.object(gc, '_enum_console_windows', return_value=[]):
            self.assertEqual(gc.list_consoles(), [])


# ---------------------------------------------------------------------------
# Monitor: assembly, seq, ring buffer, dedupe, filters
# ---------------------------------------------------------------------------
class MonitorTest(unittest.TestCase):
    def _monitor(self):
        return gc._Monitor(pid=15852, title='', poll_ms=300, tail_lines=40)

    def test_ingest_builds_records_with_monitor_seq(self):
        monitor = self._monitor()
        monitor._ingest(console_rows([banner(), 'disp_on (-1)']))
        self.assertEqual(len(monitor.records), 1)
        self.assertEqual(monitor.seq, 1)
        record = monitor.records[0]
        self.assertEqual(record['seq'], 1)
        self.assertEqual(record['source'], 'monitor')
        self.assertEqual(record['command'], 'disp_on')

    def test_rows_split_across_batches_are_joined(self):
        monitor = self._monitor()
        rows = console_rows([banner(), 'script_run,name=C:/x.py,env3=runmode=T (-1)'])
        monitor._ingest(rows[:1])                   # banner only: must be held back
        self.assertEqual(len(monitor.records), 0)
        self.assertEqual(monitor._carry, banner())
        monitor._ingest(rows[1:])
        self.assertEqual(len(monitor.records), 1)
        self.assertEqual(monitor.records[0]['command'],
                         'script_run,name=C:/x.py,env3=runmode=T')

    def test_payload_split_mid_row_across_batches(self):
        monitor = self._monitor()
        long_command = ('script_run,name=C:/Python/Python38/python.exe,dirmode=global,'
                        'params=C:/genesis/tmp/very_long_script_name.py,env3=runmode=T')
        rows = console_rows([banner(), long_command + ' (-1)'])
        monitor._ingest(rows[:2])                   # banner + first (full) payload row
        self.assertEqual(len(monitor.records), 0)
        monitor._ingest(rows[2:])
        self.assertEqual(monitor.records[0]['command'], long_command)
        self.assertEqual(monitor.records[0]['status'], -1)

    def test_wrapped_payload_is_joined(self):
        monitor = self._monitor()
        long_command = ('script_run,name=C:/Python/Python38/python.exe,dirmode=global,'
                        'params=C:/genesis/tmp/very_long_script_name.py,env3=runmode=T')
        rows = console_rows([banner(), long_command + ' (-1)'])
        self.assertGreater(len(rows), 2)
        monitor._ingest(rows)
        self.assertEqual(monitor.records[0]['command'], long_command)
        self.assertEqual(monitor.records[0]['status'], -1)

    def test_seq_is_monotonic_and_the_buffer_is_bounded(self):
        monitor = self._monitor()
        for index in range(gc.MAX_RECORDS + 5):
            record = gc.parse_records(
                [banner(stamp='05Dec2026.1044%02d.%03d' % (index % 60, index % 1000)),
                 'cmd%d (22)' % index])[0]
            monitor._append_locked(record)
        self.assertEqual(monitor.seq, gc.MAX_RECORDS + 5)
        self.assertEqual(len(monitor.records), gc.MAX_RECORDS)
        self.assertEqual([record['seq'] for record in monitor.records],
                         list(range(6, gc.MAX_RECORDS + 6)))
        self.assertEqual(monitor.records[-1]['command'], 'cmd%d' % (gc.MAX_RECORDS + 4))

    def test_duplicate_command_records_are_deduped(self):
        monitor = self._monitor()
        first = gc.parse_records([banner(), 'disp_on (-1)'])[0]
        monitor._append_locked(first)
        monitor._append_locked(gc.parse_records([banner(), 'disp_on (-1)'])[0])
        self.assertEqual(len(monitor.records), 1)
        self.assertEqual(monitor.seq, 1)
        # A different timestamp is a new command, even with the same text.
        monitor._append_locked(
            gc.parse_records([banner(stamp='05Dec2026.104435.000'), 'disp_on (-1)'])[0])
        self.assertEqual(len(monitor.records), 2)

    def test_restart_replay_is_dropped(self):
        monitor = self._monitor()
        monitor._ingest(console_rows([banner(), 'disp_on (-1)']))
        monitor._resync = list(monitor._recent_lines)
        monitor._ingest(console_rows([banner(), 'disp_on (-1)']))
        self.assertEqual(len(monitor.records), 1)
        self.assertEqual(monitor.seq, 1)

    def test_new_lines_after_a_replay_are_kept(self):
        monitor = self._monitor()
        monitor._ingest(console_rows([banner(), 'disp_on (-1)']))
        monitor._resync = list(monitor._recent_lines)
        monitor._ingest(console_rows([banner(), 'disp_on (-1)',
                                      banner(stamp='05Dec2026.104436.000'),
                                      'origin_on (22)']))
        self.assertEqual(len(monitor.records), 2)
        self.assertEqual(monitor.records[-1]['command'], 'origin_on')

    def test_events_filters(self):
        monitor = self._monitor()
        monitor._ingest(console_rows([
            banner(), 'disp_on (-1)',
            banner(stamp='05Dec2026.104435.000'), 'origin_on (-1)',
            banner('ERROR', '05Dec2026.104436.000'), 'boom',
            banner(stamp='05Dec2026.104437.000'), 'zoom_in (22)']))
        everything = monitor.events(limit=50, since_seq=None, only_failures=False)
        self.assertEqual(everything['count'], 3)
        self.assertEqual(everything['last_seq'], 3)
        failures = monitor.events(limit=50, since_seq=None, only_failures=True)
        self.assertEqual(failures['count'], 1)
        self.assertEqual(failures['records'][0]['command'], 'origin_on')
        self.assertTrue(failures['records'][0]['has_error'])
        self.assertIn('has_error', failures['only_failures_means'])
        tail = monitor.events(limit=1, since_seq=2, only_failures=False)
        self.assertEqual([record['seq'] for record in tail['records']], [3])
        self.assertEqual(tail['records'][0]['command'], 'zoom_in')

    def test_events_copies_records(self):
        monitor = self._monitor()
        monitor._ingest(console_rows([banner(), 'disp_on (-1)']))
        result = monitor.events(limit=5, since_seq=None, only_failures=False)
        result['records'][0]['command'] = 'mutated'
        self.assertEqual(monitor.records[0]['command'], 'disp_on')

    def test_status_when_not_running(self):
        status = self._monitor().status()
        self.assertFalse(status['running'])
        self.assertIn('start_monitor', status['next_step'])
        self.assertIn('not proof of data effects', status['warning'])

    def test_flush_pending_emits_the_last_record(self):
        monitor = self._monitor()
        monitor._pending = 'disp_on (-1)'
        monitor._flush_pending()
        self.assertEqual(len(monitor.records), 1)
        self.assertEqual(monitor.records[0]['kind'], 'output')


class ModuleEventsTest(unittest.TestCase):
    def tearDown(self):
        gc._MONITOR = None

    def test_no_monitor(self):
        gc._MONITOR = None
        status = gc.monitor_status()
        self.assertFalse(status['running'])
        self.assertEqual(status['records'], 0)
        result = gc.events()
        self.assertEqual(result['count'], 0)
        self.assertEqual(result['records'], [])
        stopped = gc.stop_monitor()
        self.assertTrue(stopped['ok'])
        self.assertFalse(stopped['stopped'])

    def test_events_uses_the_running_monitor(self):
        monitor = gc._Monitor(pid=15852, title='', poll_ms=300, tail_lines=40)
        monitor._ingest(console_rows([banner(), 'disp_on (-1)']))
        gc._MONITOR = monitor
        result = gc.events(limit=10)
        self.assertEqual(result['count'], 1)
        self.assertEqual(result['last_seq'], 1)
        self.assertFalse(result['monitor']['running'])

    def test_events_validation(self):
        for kwargs in ({'limit': 0}, {'limit': 201}, {'limit': True},
                       {'since_seq': -1}, {'since_seq': True},
                       {'only_failures': 'yes'}):
            with self.assertRaises(ValueError, msg=repr(kwargs)):
                gc.events(**kwargs)


class _StubMonitor(object):
    """Stand-in for ``_Monitor``: counts construction/start, never spawns a child.

    ``status()`` reports ``running=True`` only after ``start()`` returned, which
    is what the real class does through ``thread.is_alive()``; ``start()`` can
    block on *start_gate* to hold the race window open.
    """

    instances = []
    fail_next = False

    def __init__(self, pid, title, poll_ms, tail_lines):
        self.pid = pid
        self.title = title
        self.poll_ms = poll_ms
        self.tail_lines = tail_lines
        self._starting = False
        self.started = 0
        self.stopped = 0
        self.running = False
        self.start_gate = None
        _StubMonitor.instances.append(self)

    @property
    def starting(self):
        return self._starting

    def start(self):
        self.started += 1
        gate = self.start_gate
        if gate is not None:
            gate.wait(5.0)
        if _StubMonitor.fail_next:
            _StubMonitor.fail_next = False
            self.stopped += 1
            return {'ok': False, 'error': 'stub sampler refused to start',
                    'hint': 'stub', 'running': False}
        self.running = True
        return {'ok': True, 'running': True,
                'target': {'pid': self.pid, 'process': 'get.exe', 'title': 'stub'}}

    def status(self):
        return {'ok': True, 'running': self.running, 'pid': self.pid,
                'records': 0, 'last_seq': 0}

    def stop(self):
        self.stopped += 1
        self.running = False
        return {'ok': True, 'running': False, 'stopped': True}


class MonitorStartTest(unittest.TestCase):
    """start_monitor() must publish exactly one monitor, even under a race."""

    STARTERS = 8

    def setUp(self):
        self._saved_monitor = gc._MONITOR
        self._saved_atexit = gc._ATEXIT_REGISTERED
        gc._MONITOR = None
        gc._ATEXIT_REGISTERED = True       # no real atexit hook from these stubs
        _StubMonitor.instances = []
        _StubMonitor.fail_next = False

    def tearDown(self):
        gc._MONITOR = self._saved_monitor
        gc._ATEXIT_REGISTERED = self._saved_atexit
        _StubMonitor.instances = []
        _StubMonitor.fail_next = False

    def test_concurrent_starts_create_exactly_one_monitor(self):
        gate = threading.Barrier(self.STARTERS)
        hold = threading.Event()
        results = []
        errors = []
        spawns_before = gc._CHILD_SPAWNS

        def starter():
            try:
                gate.wait(timeout=10.0)
                results.append(gc.start_monitor(pid=15852, poll_ms=300, tail_lines=20))
            except BaseException as exc:            # noqa: BLE001 - reported below
                errors.append(exc)

        workers = [threading.Thread(target=starter, daemon=True)
                   for _ in range(self.STARTERS)]
        with mock.patch.object(gc, '_Monitor', _StubMonitor):
            # Only the winner reaches start(); it is held there until every
            # other caller has passed the (patched) check.
            original_start = _StubMonitor.start

            def held_start(monitor):
                monitor.start_gate = hold
                return original_start(monitor)

            with mock.patch.object(_StubMonitor, 'start', held_start):
                for worker in workers:
                    worker.start()
                deadline = time.monotonic() + 5.0
                while time.monotonic() < deadline and \
                        len(results) < self.STARTERS - 1:
                    time.sleep(0.005)
                instances_while_starting = len(_StubMonitor.instances)
                hold.set()
                for worker in workers:
                    worker.join(10.0)
        self.assertEqual(errors, [])
        self.assertEqual(instances_while_starting, 1)
        self.assertEqual(len(_StubMonitor.instances), 1)
        self.assertEqual(_StubMonitor.instances[0].started, 1)
        self.assertIs(gc._MONITOR, _StubMonitor.instances[0])
        self.assertEqual(gc._CHILD_SPAWNS, spawns_before)
        self.assertEqual(len(results), self.STARTERS)
        winners = [result for result in results if result.get('ok')]
        losers = [result for result in results if not result.get('ok')]
        self.assertEqual(len(winners), 1)
        self.assertEqual(len(losers), self.STARTERS - 1)
        for result in losers:
            self.assertIs(result['running'], True)
            self.assertIn('already running', result['error'])

    def test_failed_start_clears_the_slot_and_allows_a_retry(self):
        _StubMonitor.fail_next = True
        with mock.patch.object(gc, '_Monitor', _StubMonitor):
            failed = gc.start_monitor(pid=15852)
            self.assertIs(failed['ok'], False)
            self.assertIn('stub sampler refused', failed['error'])
            self.assertIsNone(gc._MONITOR)
            retried = gc.start_monitor(pid=15852)
        self.assertIs(retried['ok'], True)
        self.assertEqual([monitor.started for monitor in _StubMonitor.instances],
                         [1, 1])
        self.assertEqual(len(_StubMonitor.instances), 2)
        self.assertIs(gc._MONITOR, _StubMonitor.instances[-1])


# ---------------------------------------------------------------------------
# Import safety (the MCP server imports this module in-process)
# ---------------------------------------------------------------------------
class ImportSafetyTest(unittest.TestCase):
    def test_import_does_not_touch_a_console_or_spawn_anything(self):
        self.assertEqual(gc._ATTACH_CALLS, 0)
        self.assertEqual(gc._CHILD_SPAWNS, 0)
        self.assertIsNone(gc._MONITOR)
        self.assertFalse(gc._ATEXIT_REGISTERED)
        # The Win32 layer is loaded lazily; parsing must not need it at all.
        self.assertEqual(gc.parse_records([banner(), 'disp_on (-1)'])[0]['status'], -1)

    def test_fresh_interpreter_import_is_inert(self):
        code = ('import genesis_console as module; '
                'print(module._ATTACH_CALLS, module._CHILD_SPAWNS, '
                'module._MONITOR is None, module._ATEXIT_REGISTERED)')
        completed = subprocess.run([sys.executable, '-B', '-c', code],
                                   cwd=REPO_DIR, stdin=subprocess.DEVNULL,
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                   timeout=120)
        stdout = completed.stdout.decode('utf-8', 'replace').strip()
        stderr = completed.stderr.decode('utf-8', 'replace').strip()
        self.assertEqual(completed.returncode, 0, stderr)
        self.assertEqual(stdout, '0 0 True False')
        self.assertEqual(stderr, '')

    def test_import_does_not_import_psutil_or_server(self):
        code = ('import sys, genesis_console; '
                'print("psutil" in sys.modules, "server" in sys.modules)')
        completed = subprocess.run([sys.executable, '-B', '-c', code],
                                   cwd=REPO_DIR, stdin=subprocess.DEVNULL,
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                   timeout=120)
        self.assertEqual(completed.returncode, 0,
                         completed.stderr.decode('utf-8', 'replace'))
        self.assertEqual(completed.stdout.decode('utf-8', 'replace').strip(),
                         'False False')


# ---------------------------------------------------------------------------
# End-to-end against the mock console producer (opt-in, needs a real window)
# ---------------------------------------------------------------------------
MOCK_SCRIPT = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                           'mock_genesis_console.py')
MOCK_ENABLED = os.environ.get('GENESIS_MOCK_CONSOLE') == '1' and os.path.isfile(MOCK_SCRIPT)


@unittest.skipUnless(MOCK_ENABLED,
                     'set GENESIS_MOCK_CONSOLE=1 to run the mock-console end-to-end test')
class MockConsoleTest(unittest.TestCase):
    """Full pipeline: mock producer -> child attach -> normalizer -> records."""

    def test_mock_records_roundtrip(self):
        marker = 'CONSOLE-E2E'
        title = '*%s*' % marker
        process = subprocess.Popen(
            [sys.executable, '-B', MOCK_SCRIPT, '--width', '110', '--records', '8',
             '--interval', '120', '--duration', '30', '--title', title,
             '--split-command', '--quiet'],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL, cwd=REPO_DIR)
        try:
            pid = None
            deadline = time.time() + 15
            while time.time() < deadline and pid is None:
                for item in gc.list_consoles():
                    if marker.lower() in (item['title'] or '').lower():
                        pid = item['pid']
                        break
                if pid is None:
                    time.sleep(0.2)
            self.assertIsNotNone(pid, 'the mock console window never appeared')
            time.sleep(1.5)
            result = gc.snapshot(pid=pid, tail_lines=150, timeout=30.0)
            if not result['ok'] and 'WinError 5' in (result.get('error') or ''):
                self.skipTest('attach denied by integrity level: %s' % result['error'])
            self.assertTrue(result['ok'], result.get('error'))
            commands = [record for record in result['records']
                        if record['kind'] == 'command']
            self.assertGreaterEqual(len(commands), 4, result['records'][:3])
            for record in commands:
                self.assertIsInstance(record['status'], int)
                self.assertIsNone(record['ok'])
            recovered = ' '.join(record['command'] or '' for record in commands)
            self.assertIn('disp_on', recovered)
            # The deliberately long command wraps over several 110-cell rows.
            self.assertIn('param_17', recovered)
        finally:
            if process.poll() is None:
                process.terminate()
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=10)


# ---------------------------------------------------------------------------
# Live (skipped unless a Genesis console is reachable)
# ---------------------------------------------------------------------------
def _live_pid():
    try:
        if 'psutil' in sys.modules:  # pragma: no cover - never in this suite
            return None
        for item in gc.list_consoles():
            if item.get('is_genesis'):
                return item['pid']
    except Exception:
        return None
    return None


LIVE_PID = _live_pid()


class LiveConsoleTest(unittest.TestCase):
    @unittest.skipUnless(LIVE_PID, 'no reachable Genesis (get.exe) console')
    def test_live_snapshot(self):
        result = gc.snapshot(pid=LIVE_PID, tail_lines=40, timeout=30.0)
        if not result['ok'] and 'WinError 5' in (result.get('error') or ''):
            # A Low-integrity interpreter (e.g. this project venv when started by
            # a sandbox) cannot attach to an elevated get.exe console.
            self.skipTest('attach denied by integrity level: %s' % result['error'])
        self.assertTrue(result['ok'], result.get('error'))
        self.assertGreater(result['rows_read'], 0)
        self.assertEqual(result['target']['pid'], LIVE_PID)
        for record in result['records']:
            for key in ('seq', 'kind', 'timestamp', 'pid', 'version', 'command',
                        'status', 'ok', 'error_description', 'has_error',
                        'error_lines', 'warning_lines', 'extra_lines',
                        'bare_lines', 'raw', 'source'):
                self.assertIn(key, record)
            self.assertIsNone(record['ok'])
            if record['kind'] == 'command':
                self.assertTrue(record['timestamp'])
                self.assertIsInstance(record['status'], (int, type(None)))

    @unittest.skipUnless(LIVE_PID, 'no reachable Genesis (get.exe) console')
    def test_live_monitor_start_and_stop(self):
        started = gc.start_monitor(pid=LIVE_PID, poll_ms=200, tail_lines=20)
        try:
            if not started['ok'] and 'WinError 5' in (started.get('error') or ''):
                self.skipTest('attach denied by integrity level: %s' % started['error'])
            self.assertTrue(started['ok'], started.get('error'))
            status = gc.monitor_status()
            self.assertTrue(status['running'])
            self.assertEqual(status['pid'], LIVE_PID)
            self.assertGreaterEqual(status['records'], 0)
            events_result = gc.events(limit=5)
            self.assertTrue(events_result['ok'])
            self.assertLessEqual(events_result['count'], 5)
        finally:
            stopped = gc.stop_monitor()
        self.assertTrue(stopped['ok'])
        self.assertFalse(gc.monitor_status()['running'])
        self.assertFalse(gc.stop_monitor()['stopped'])


if __name__ == '__main__':
    unittest.main(verbosity=2)
