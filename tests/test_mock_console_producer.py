#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Unit tests for ``tests/mock_genesis_console.py`` (pure formatting only).

Run from the repository root::

    python -m unittest discover -s tests -p "test_mock*.py"

These tests never allocate a real console window: they exercise only the pure
formatting/record-generation functions and the in-memory ``--self-test``
writer.  The single real-console test is skipped unless
``GENESIS_MOCK_CONSOLE=1`` is set.
"""

import contextlib
import datetime
import io
import os
import subprocess
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import mock_genesis_console as mock  # noqa: E402

FIXED_WHEN = datetime.datetime(2026, 12, 5, 10, 52, 3, 987000)
FIXED_TIMESTAMP = '05Dec2026.105203.987'


class TimestampAndHeaderTests(unittest.TestCase):
    def test_timestamp_uses_genesis_layout(self):
        self.assertEqual(mock.format_timestamp(FIXED_WHEN), FIXED_TIMESTAMP)
        self.assertEqual(mock.format_timestamp(
            datetime.datetime(2027, 1, 1, 0, 0, 0, 0)), '01Jan2027.000000.000')

    def test_header_is_padded_to_fixed_command_column(self):
        for pid in (7, 999, 42424):
            header = mock.format_header(pid, FIXED_WHEN)
            self.assertEqual(len(header), mock.COMMAND_COLUMN, header)
            self.assertTrue(header.rstrip(' ').endswith('Windows'), repr(header[-14:]))
            self.assertTrue(header.startswith(mock.COMMAND_PREFIX + '    '))
            self.assertIn('%d' % pid, header)

    def test_wide_pid_pushes_command_column_right(self):
        header = mock.format_header(1234567, FIXED_WHEN)
        self.assertEqual(len(header), 72 + len('1234567'))
        self.assertTrue(header.endswith('Windows '))

    def test_command_text_starts_at_fixed_column(self):
        record = mock.format_command_record('disp_on', 0, 42424, FIXED_WHEN)
        self.assertRegex(record, mock._SELF_TEST_RE)
        self.assertEqual(record.index('disp_on'), mock.COMMAND_COLUMN)
        self.assertTrue(record.endswith('(0)'))

    def test_status_rendering(self):
        self.assertEqual(mock.format_status(0), '(0)')
        self.assertEqual(mock.format_status(-1), '(-1)')
        self.assertEqual(mock.format_status(112111), '(112111)')
        for status in (0, -1, 3, 112111):
            record = mock.format_command_record('noop', status, 42424, FIXED_WHEN)
            self.assertTrue(record.endswith('(%d)' % status), record[-12:])

    def test_record_has_genesis_field_order(self):
        record = mock.format_command_record('query -layer TOP', 0, 15852,
                                           FIXED_WHEN)
        self.assertRegex(
            record,
            r'^\*{7}COMMAND {4}05Dec2026\.105203\.987 GFX 15852 1 '
            r'03\.05\(187654\)\(05\) Windows +query -layer TOP \(0\)$')


class RecordPlanTests(unittest.TestCase):
    def test_plan_count_and_shape(self):
        plan = mock.build_record_plan(records=7)
        self.assertEqual(len(plan), 7)
        for record in plan:
            self.assertEqual(
                set(record), {'command', 'status', 'outputs', 'pre_raw'})
            self.assertIsInstance(record['command'], str)
            self.assertIsInstance(record['status'], int)
            self.assertIsInstance(record['outputs'], list)

    def test_zero_records(self):
        self.assertEqual(mock.build_record_plan(records=0), [])

    def test_default_status_coverage(self):
        plan = mock.build_record_plan(records=6)
        statuses = [record['status'] for record in plan]
        self.assertIn(0, statuses)
        self.assertTrue(any(value < 0 for value in statuses), statuses)
        self.assertTrue(any(value > 0 for value in statuses), statuses)

    def test_custom_statuses_are_respected(self):
        plan = mock.build_record_plan(records=4, statuses=[7, 9])
        self.assertEqual([record['status'] for record in plan], [7, 9, 7, 9])

    def test_long_command_is_multihundred_and_single_line(self):
        self.assertGreater(len(mock.LONG_COMMAND), 200)
        self.assertNotIn('\r', mock.LONG_COMMAND)
        self.assertNotIn('\n', mock.LONG_COMMAND)
        plan = mock.build_record_plan(records=5)
        self.assertIn(mock.LONG_COMMAND, [record['command'] for record in plan])

    def test_long_command_can_be_disabled(self):
        plan = mock.build_record_plan(records=5, long_command=False)
        self.assertNotIn(mock.LONG_COMMAND, [record['command'] for record in plan])

    def test_bare_output_lines_between_records(self):
        plan = mock.build_record_plan(records=9)
        outputs = [value for record in plan for value in record['outputs']]
        self.assertTrue(outputs)
        self.assertTrue(all(value in mock.RETURN_VALUES for value in outputs))
        text = mock.render_plan(plan, pid=42424, when=FIXED_WHEN)
        lines = text.split('\r\n')
        for value in outputs:
            self.assertIn(value, lines)
        self.assertFalse(any(mock.COMMAND_PREFIX in value for value in outputs))

    def test_split_command_filler_geometry(self):
        for width in (40, 80, 110):
            plan = mock.build_record_plan(records=3, split_command=True,
                                          width=width)
            filler = plan[-1]['pre_raw']
            self.assertEqual(len(filler), width - mock.SPLIT_KEEP)
            start_column = len(filler) % width
            self.assertGreaterEqual(start_column, 1)
            self.assertGreater(start_column + len(mock.COMMAND_PREFIX), width)
            self.assertEqual(plan[0]['pre_raw'], '')

    def test_no_split_by_default(self):
        plan = mock.build_record_plan(records=3)
        self.assertEqual([record['pre_raw'] for record in plan], ['', '', ''])

    def test_split_filler_degenerate_widths(self):
        self.assertEqual(len(mock.split_filler(5, 9)), 1)
        self.assertEqual(mock.split_filler(1, 3), 'L')


class RenderAndWrapTests(unittest.TestCase):
    def test_render_emits_one_command_line_per_record(self):
        plan = mock.build_record_plan(records=6)
        text = mock.render_plan(plan, pid=42424, when=FIXED_WHEN)
        lines = [line for line in text.split('\r\n') if line]
        self.assertEqual(
            len([line for line in lines if mock.COMMAND_PREFIX in line]), 6)
        self.assertEqual(text.count('\r\n'), len(lines))
        self.assertNotIn('\x00', text)

    def test_simulated_wrap_breaks_at_width(self):
        rows = mock.simulate_console_wrap('abcdefghijKLMN\r\nx', 10)
        self.assertEqual(rows, ['abcdefghij', 'KLMN', 'x'])

    def test_long_record_soft_wraps_into_full_width_rows(self):
        width = 110
        plan = mock.build_record_plan(records=4)
        text = mock.render_plan(plan, pid=42424, when=FIXED_WHEN)
        rows = mock.simulate_console_wrap(text, width)
        self.assertTrue(all(len(row) <= width for row in rows))
        start = next(index for index, row in enumerate(rows)
                     if mock.LONG_COMMAND[:16] in row)
        window = rows[start:start + 12]
        self.assertGreaterEqual(len([row for row in window if len(row) == width]), 2)
        self.assertIn(mock.LONG_COMMAND, ''.join(window))

    def test_split_token_straddles_wrap_boundary(self):
        width = 110
        plan = mock.build_record_plan(records=5, split_command=True, width=width)
        text = mock.render_plan(plan, pid=42424, when=FIXED_WHEN)
        rows = mock.simulate_console_wrap(text, width)
        self.assertTrue(
            any(rows[index].endswith('***')
                and rows[index + 1].startswith('****COMMAND')
                for index in range(len(rows) - 1)),
            'no split boundary found')
        # Without the filler the same record would start on a fresh row.
        plain = mock.render_plan(
            mock.build_record_plan(records=5, split_command=False, width=width),
            pid=42424, when=FIXED_WHEN)
        plain_rows = mock.simulate_console_wrap(plain, width)
        self.assertFalse(
            any(plain_rows[index].endswith('***')
                and plain_rows[index + 1].startswith('****COMMAND')
                for index in range(len(plain_rows) - 1)))

    def test_column_check_with_split_filler(self):
        width = 100
        plan = mock.build_record_plan(records=3, split_command=True, width=width)
        text = mock.render_plan(plan, pid=42424, when=FIXED_WHEN)
        line = [item for item in text.split('\r\n')
                if mock.COMMAND_PREFIX in item][-1]
        self.assertEqual(line.find(plan[-1]['command']),
                         len(plan[-1]['pre_raw']) + mock.COMMAND_COLUMN)


class SelfTestTests(unittest.TestCase):
    def test_self_test_helper_passes_without_console(self):
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            passed = mock.run_self_test(width=110, records=6)
        self.assertTrue(passed, output.getvalue())
        self.assertRegex(output.getvalue(), r'self-test: \d+ checks, 0 failed')
        self.assertNotIn('FAIL', output.getvalue())

    def test_self_test_detects_broken_format(self):
        old_format_header = mock.format_header
        try:
            mock.format_header = lambda *args, **kwargs: 'not-a-genesis-header'
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                passed = mock.run_self_test(width=110, records=4)
        finally:
            mock.format_header = old_format_header
        self.assertFalse(passed)
        self.assertIn('FAIL', output.getvalue())

    def test_cli_self_test_exits_zero(self):
        proc = subprocess.run(
            [sys.executable, mock.__file__, '--self-test',
             '--width', '90', '--records', '5'],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=120)
        output = proc.stdout.decode('utf-8', 'replace')
        self.assertEqual(proc.returncode, 0, output)
        self.assertIn('self-test: ', output)
        self.assertNotIn('FAIL', output)

    def test_parser_defaults_and_options(self):
        args = mock.build_parser().parse_args([])
        self.assertEqual(args.width, mock.DEFAULT_WIDTH)
        self.assertEqual(args.records, mock.DEFAULT_RECORDS)
        self.assertEqual(args.interval, mock.DEFAULT_INTERVAL_MS)
        self.assertEqual(args.duration, mock.DEFAULT_DURATION)
        self.assertEqual(args.title, mock.DEFAULT_TITLE)
        self.assertEqual(args.pid, mock.DEFAULT_FAKE_PID)
        self.assertFalse(args.quiet)
        self.assertFalse(args.self_test)
        self.assertFalse(args.split_command)
        padded = mock.build_parser().parse_args(
            ['--width', '80', '--records', '3', '--status', '5',
             '--status', '-2', '--split-command', '--title', '*X*'])
        self.assertEqual(padded.statuses, [5, -2])
        self.assertEqual(padded.title, '*X*')
        self.assertTrue(padded.split_command)


@unittest.skipUnless(os.environ.get('GENESIS_MOCK_CONSOLE') == '1',
                     'set GENESIS_MOCK_CONSOLE=1 to allocate a real console window')
class RealConsoleTests(unittest.TestCase):
    def test_mock_allocates_console_and_exits_zero(self):
        cmd = [sys.executable, mock.__file__,
               '--records', '2', '--interval', '10', '--duration', '0.5',
               '--width', '70', '--title', '*MOCK-PRODUCER-UNITTEST*',
               '--quiet']
        proc = subprocess.run(cmd, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, timeout=120)
        self.assertEqual(proc.returncode, 0,
                         proc.stderr.decode('utf-8', 'replace'))


if __name__ == '__main__':
    unittest.main()
