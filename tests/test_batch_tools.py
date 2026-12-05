# -*- coding: utf-8 -*-
"""Offline tests for the batch tools: bulk write, layer dump and report reading.

Nothing here connects to Genesis, sends COM/AUX, runs a generated script or
starts a thread: every Genesis boundary (``_trigger_gateway_script``,
``_read_feature_histogram``, ``_get_root``) is monkeypatched, and workspace
writes go to a temporary ``ScriptWorkspace``.  The generated script text is
inspected/compiled, never executed.
"""
from __future__ import annotations

import ast
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

REPO_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO_DIR not in sys.path:
    sys.path.insert(0, REPO_DIR)

import batch_tools  # noqa: E402
import feature_write_plan  # noqa: E402
import server  # noqa: E402
from script_workspace import ScriptWorkspace  # noqa: E402

JOB = 'job1'
STEP = 'step1'
LAYER = 'top'
PYTHON = 'C:/Python/Python38/python.exe'

LINE_FEATURE = {'kind': 'line', 'start': [0, 0], 'end': [1, 1], 'symbol': 'r100'}
CIRCLE_FEATURE = {'kind': 'circle', 'position': [5, 5], 'diameter_mm': 0.2}
FEATURES = [LINE_FEATURE, CIRCLE_FEATURE]

FEATURES_TEXT = [
    '### Layer - top features data ###',
    '',
    '#1  #L 0 0 10 0 r3 P 0 ',
    '',
    '#2  #A 0 0 10 0 5 0 r3 P 0 N',
    '',
    '#3  #P 5 5 r100 P 0 0 N',
    '',
    "#4  #T 2 3 r3 P 0 N 1 1 1 'abc' 1",
    '',
    '#5  #S P 0',
    '',
    '#     #OB 1 1 I',
    '',
    '#     #OS 4 1',
    '',
    '#     #OS 4 4',
    '',
    '#     #OE',
]


def literal(script, name):
    """Return the JSON literal assigned to ``name`` in a generated script."""
    prefix = name + ' = '
    for line in script.splitlines():
        if line.startswith(prefix):
            return json.loads(line[len(prefix):])
    raise AssertionError('%s literal not found in generated script' % name)


def planned_commands(features, unit='mm'):
    commands = []
    for feature in features:
        commands.extend(feature_write_plan.plan_feature(feature, unit=unit))
    return commands


def bulk_report(total=2, statuses=(0, 0), ok=True):
    records = [{'index': index + 1, 'command': 'c%d' % (index + 1),
                'status': status, 'answer': ''}
               for index, status in enumerate(statuses)]
    failed = sum(1 for item in records if item['status'] != 0)
    return {
        'schema': 'genesis-bulk-write-report-v1',
        'job': JOB, 'step': STEP, 'layer': LAYER, 'unit': 'mm',
        'commands_total': total, 'commands_ok': len(records) - failed,
        'commands_failed': failed, 'commands_not_run': total - len(records),
        'setup_failed': False, 'first_failure': None, 'setup': [],
        'commands': records, 'error': None, 'ok': ok,
        'finished_at': '2026-12-05T11:00:00Z',
    }


class FakeGatewayRoot:
    """Minimal Gateway root: records the command and returns a fake status."""

    mode = SimpleNamespace(name='gateway')
    gateway_open = True
    STATUS = None
    READANS = ''
    COMANS = ''
    current_job = JOB
    current_step = STEP

    def __init__(self, status=0):
        self.status = status
        self.commands = []

    def COM(self, command):
        self.commands.append(command)
        self.STATUS = self.status
        self.COMANS = ''
        return self.status

    def getErrStr(self, status):
        return 'fake error %s' % status


class ScriptGenerationTests(unittest.TestCase):
    """The generated bulk script is the reviewed plan plus the verified setup."""

    def make_script(self, features=FEATURES, unit='mm'):
        plan = batch_tools.plan_bulk(features, unit=unit)
        script = batch_tools.build_bulk_script(
            JOB, STEP, LAYER, unit, plan['commands'],
            'F:/ws/reports/bulk_write_1.json', generated_at='2026-12-05T11:00:00Z')
        return plan, script

    def test_embedded_commands_match_plan_feature_exactly(self):
        plan, script = self.make_script()
        expected = planned_commands(FEATURES)
        self.assertEqual(plan['commands'], expected)
        self.assertEqual(literal(script, 'COMMANDS'), expected)
        self.assertEqual(len(literal(script, 'COMMANDS')), plan['commands_total'])

    def test_inch_features_are_normalised_before_embedding(self):
        plan, script = self.make_script([LINE_FEATURE], unit='inch')
        expected = planned_commands([LINE_FEATURE], unit='inch')
        self.assertEqual(literal(script, 'COMMANDS'), expected)
        self.assertIn('xe=25.4,ye=25.4', literal(script, 'COMMANDS')[0])
        self.assertEqual(literal(script, 'UNIT'), 'inch')

    def test_setup_order_is_display_work_affected(self):
        _plan, script = self.make_script()
        setup = literal(script, 'SETUP')
        self.assertEqual(setup, [
            'display_layer,name=top,display=yes,number=1',
            'work_layer,name=top',
            'affected_layer,mode=all,affected=no',
            'affected_layer,name=top,mode=single,affected=yes',
        ])
        self.assertLess(setup.index('display_layer,name=top,display=yes,number=1'),
                        setup.index('work_layer,name=top'))
        self.assertLess(setup.index('work_layer,name=top'),
                        setup.index('affected_layer,mode=all,affected=no'))
        self.assertFalse(any(command.startswith('open_job') for command in setup))

    def test_trigger_uses_name_python_and_params_script(self):
        command = batch_tools.script_run_command(
            PYTHON, Path('F:/ws/scripts/draft/_bulk_write_1.py'))
        self.assertEqual(
            command,
            'script_run,name=C:/Python/Python38/python.exe,'
            'params=F:/ws/scripts/draft/_bulk_write_1.py,dirmode=global')
        self.assertTrue(command.index('name=') < command.index('params='))

    def test_backslash_paths_are_normalised_in_the_trigger(self):
        command = batch_tools.script_run_command(
            'C:\\Python\\Python38\\python.exe', Path('F:\\ws\\_bulk_write_1.py'))
        self.assertEqual(
            command,
            'script_run,name=C:/Python/Python38/python.exe,params=F:/ws/_bulk_write_1.py,'
            'dirmode=global')

    def test_script_is_ascii_without_bom_and_compiles(self):
        _plan, script = self.make_script()
        data = script.encode('utf-8')
        self.assertFalse(data.startswith(b'\xef\xbb\xbf'))
        script.encode('ascii')
        ast.parse(script)
        compile(script, '<generated bulk script>', 'exec')
        self.assertTrue(script.endswith('\n'))

    def test_script_never_sends_save_close_or_rollback(self):
        plan, script = self.make_script()
        sent = literal(script, 'COMMANDS') + literal(script, 'SETUP')
        for verb in batch_tools.FORBIDDEN_VERBS:
            self.assertFalse(any(command.partition(',')[0] == verb for command in sent))
        with self.assertRaisesRegex(ValueError, 'must never send save_job'):
            batch_tools.build_bulk_script(JOB, STEP, LAYER, 'mm', ['save_job,job=%s' % JOB],
                                          'F:/ws/reports/x.json')
        self.assertEqual(plan['commands_total'], len(plan['commands']))

    def test_dump_script_embeds_the_exact_info_command(self):
        script = batch_tools.build_dump_script(
            JOB, STEP, LAYER, 'F:/ws/reports/_dump.info', 'F:/ws/reports/features.json',
            generated_at='2026-12-05T11:00:00Z')
        command = literal(script, 'INFO_COMMAND')
        self.assertEqual(
            command,
            'info,out_file=F:/ws/reports/_dump.info,units=mm,'
            'args=-t layer -e job1/step1/top -d FEATURES -o feat_index')
        self.assertTrue(command.startswith('info,out_file='))
        self.assertIn(',units=mm,args=-t layer', command)
        self.assertEqual(literal(script, 'OUTPUT_PATH'), 'F:/ws/reports/features.json')
        script.encode('ascii')
        compile(script, '<generated dump script>', 'exec')
        for helper in ('def write_json_report', 'def parse_features_text',
                       'def build_dump_payload'):
            self.assertIn(helper, script)

    def test_plan_bulk_rejects_the_first_invalid_feature(self):
        with self.assertRaisesRegex(ValueError, r'features\[1\] is invalid'):
            batch_tools.plan_bulk([LINE_FEATURE, {'kind': 'line', 'start': [0, 0]}])
        with self.assertRaisesRegex(ValueError, r'features\[0\] is invalid'):
            batch_tools.plan_bulk([{'kind': 'hexagon'}])
        with self.assertRaisesRegex(ValueError, 'unit must be'):
            batch_tools.plan_bulk([LINE_FEATURE], unit='mil')
        with self.assertRaisesRegex(ValueError, 'non-empty list'):
            batch_tools.plan_bulk([])


class FeaturesParsingTests(unittest.TestCase):
    """The dump parser keeps one implementation for the script and the tests."""

    def test_fixture_counts_and_bbox(self):
        parsed = batch_tools.parse_features_text(FEATURES_TEXT)
        self.assertEqual(parsed['feature_count'], 5)
        self.assertEqual(parsed['kinds'],
                         {'line': 1, 'arc': 1, 'pad': 1, 'surface': 1, 'text': 1})
        self.assertEqual(parsed['bbox'],
                         {'xmin': 0.0, 'ymin': 0.0, 'xmax': 10.0, 'ymax': 5.0})
        self.assertEqual(parsed['unknown_records'], 0)
        self.assertEqual(parsed['warning_count'], 0)
        surface = [record for record in parsed['records'] if record['kind'] == 'surface'][0]
        self.assertEqual(surface['vertices'], [[1.0, 1.0], [4.0, 1.0], [4.0, 4.0]])

    def test_arc_center_is_a_vertex_but_not_in_the_bbox(self):
        parsed = batch_tools.parse_features_text(['#1  #A 0 0 2 0 100 100 r3 P 0 N'])
        self.assertEqual(parsed['records'][0]['vertices'], [[0.0, 0.0], [2.0, 0.0],
                                                            [100.0, 100.0]])
        self.assertEqual(parsed['bbox'],
                         {'xmin': 0.0, 'ymin': 0.0, 'xmax': 2.0, 'ymax': 0.0})

    def test_unknown_records_are_counted_not_guessed(self):
        parsed = batch_tools.parse_features_text(['#1  #Z 1 2 3'])
        self.assertEqual(parsed['feature_count'], 0)
        self.assertEqual(parsed['unknown_records'], 1)
        self.assertTrue(parsed['warnings'])

    def test_dump_payload_writes_json_without_bom_and_summarises(self):
        tmp = tempfile.mkdtemp(prefix='genesis-batch-dump-')
        self.addCleanup(shutil.rmtree, tmp, True)
        path = os.path.join(tmp, 'features.json')
        payload = batch_tools.build_dump_payload(JOB, STEP, LAYER, FEATURES_TEXT,
                                                 info_command='info,...',
                                                 generated_at='2026-12-05T11:00:00Z')
        batch_tools.write_json_report(path, payload)
        with open(path, 'rb') as handle:
            data = handle.read()
        self.assertFalse(data.startswith(b'\xef\xbb\xbf'))
        self.assertEqual(json.loads(data.decode('utf-8'))['feature_count'], 5)
        summary = batch_tools.summarize_dump(json.loads(data.decode('utf-8')))
        self.assertTrue(summary['ok'])
        self.assertEqual(summary['feature_count'], 5)
        self.assertEqual(summary['bbox']['xmax'], 10.0)
        self.assertNotIn('records', summary)


class PathPolicyTests(unittest.TestCase):
    """The dump output path follows the console log_path policy, for writing."""

    REAL_WORKSPACE = Path(REPO_DIR) / 'workspace'

    def test_default_path_is_inside_workspace_reports(self):
        resolved = batch_tools.resolve_output_path(
            '', self.REAL_WORKSPACE, 'features_job1_step1_top.json')
        self.assertEqual(resolved.name, 'features_job1_step1_top.json')
        self.assertEqual(os.path.normcase(str(resolved.parent)),
                         os.path.normcase(os.path.realpath(
                             str(self.REAL_WORKSPACE / 'reports'))))

    def test_relative_path_resolves_against_the_workspace(self):
        resolved = batch_tools.resolve_output_path(
            'reports/custom.json', self.REAL_WORKSPACE, 'ignored.json')
        self.assertEqual(os.path.normcase(str(resolved)),
                         os.path.normcase(os.path.realpath(
                             str(self.REAL_WORKSPACE / 'reports' / 'custom.json'))))

    def test_temp_path_is_allowed(self):
        temp_root = os.environ.get('TEMP') or os.environ.get('TMP')
        if not temp_root:
            self.skipTest('TEMP/TMP is not set in this environment')
        resolved = batch_tools.resolve_output_path(
            os.path.join(temp_root, 'genesis-batch-tests', 'x.json'),
            self.REAL_WORKSPACE, 'ignored.json')
        self.assertTrue(str(resolved).endswith('x.json'))

    def test_path_outside_the_roots_is_refused(self):
        outside = os.path.join(os.path.sep + 'definitely-not-allowed', 'x.json')
        with self.assertRaisesRegex(ValueError, 'outside the allowed roots'):
            batch_tools.resolve_output_path(outside, self.REAL_WORKSPACE, 'ignored.json')

    def test_dotdot_escape_is_refused(self):
        escape = str(self.REAL_WORKSPACE / '..' / 'escape.json')
        with self.assertRaisesRegex(ValueError, 'outside the allowed roots'):
            batch_tools.resolve_output_path(escape, self.REAL_WORKSPACE, 'ignored.json')

    def test_suffix_control_characters_and_directories_are_refused(self):
        with self.assertRaisesRegex(ValueError, 'end with .json'):
            batch_tools.resolve_output_path('reports/x.txt', self.REAL_WORKSPACE, 'x.json')
        with self.assertRaisesRegex(ValueError, 'control characters'):
            batch_tools.resolve_output_path('reports/x\x00.json', self.REAL_WORKSPACE, 'x.json')
        tmp = tempfile.mkdtemp(prefix='genesis-batch-dir-')
        self.addCleanup(shutil.rmtree, tmp, True)
        directory = os.path.join(tmp, 'x.json')
        os.makedirs(directory)
        with self.assertRaisesRegex(ValueError, 'is a directory'):
            batch_tools.resolve_output_path(directory, self.REAL_WORKSPACE, 'ignored.json')
        with self.assertRaisesRegex(ValueError, 'must be a string'):
            batch_tools.resolve_output_path(None, self.REAL_WORKSPACE, 'ignored.json')


class PollingTests(unittest.TestCase):
    """A report that appears after two polls succeeds; a missing one times out."""

    def test_report_appearing_after_two_polls_succeeds(self):
        tmp = tempfile.mkdtemp(prefix='genesis-batch-poll-')
        self.addCleanup(shutil.rmtree, tmp, True)
        path = os.path.join(tmp, 'bulk.json')
        clock = {'now': 0.0}
        sleeps = {'count': 0}

        def monotonic():
            return clock['now']

        def sleep(seconds):
            sleeps['count'] += 1
            clock['now'] += seconds
            if sleeps['count'] == 2:
                batch_tools.write_json_report(path, bulk_report())

        polled = batch_tools.poll_report(path, 5, sleep=sleep, monotonic=monotonic)
        self.assertTrue(polled['ok'])
        self.assertFalse(polled['timed_out'])
        self.assertGreater(polled['waited_s'], 0)
        self.assertEqual(polled['report']['schema'], 'genesis-bulk-write-report-v1')
        self.assertEqual(polled['polls'], 3)

    def test_missing_report_times_out_without_raising(self):
        tmp = tempfile.mkdtemp(prefix='genesis-batch-poll-')
        self.addCleanup(shutil.rmtree, tmp, True)
        path = os.path.join(tmp, 'never.json')
        clock = {'now': 0.0}

        def monotonic():
            return clock['now']

        def sleep(seconds):
            clock['now'] += seconds

        polled = batch_tools.poll_report(path, 1, sleep=sleep, monotonic=monotonic)
        self.assertFalse(polled['ok'])
        self.assertTrue(polled['timed_out'])
        self.assertIsNone(polled['report'])
        self.assertIn('did not write its JSON report', polled['error'])
        self.assertIn(path, polled['error'])
        self.assertIn('get.exe', polled['error'])


class BulkWriteToolTests(unittest.TestCase):
    """Tool-level flow with every Genesis/script side effect mocked."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix='genesis-bulk-write-')
        self.workspace = ScriptWorkspace(os.path.join(self.tmp, 'workspace'))
        self.patches = [
            mock.patch.object(server, '_script_workspace', self.workspace),
            mock.patch.object(server, '_resolve_genesis_python', return_value=PYTHON),
        ]
        for patcher in self.patches:
            patcher.start()

    def tearDown(self):
        for patcher in reversed(self.patches):
            patcher.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def draft_files(self):
        return sorted(path.name for path in
                      (self.workspace.root / 'scripts' / 'draft').iterdir())

    def test_dry_run_builds_the_script_without_triggering(self):
        with mock.patch.object(server, '_trigger_gateway_script') as trigger:
            result = server.bulk_write_features(JOB, STEP, LAYER, FEATURES, dry_run=True)
        trigger.assert_not_called()
        self.assertTrue(result['ok'])
        self.assertTrue(result['dry_run'])
        self.assertFalse(result['executed'])
        self.assertEqual(result['commands_total'], len(planned_commands(FEATURES)))
        self.assertEqual([item['commands'] for item in result['plan']],
                         [['add_line,attributes=no,xs=0,ys=0,xe=1,ye=1,symbol=r100,polarity=positive'],
                          ['add_pad,attributes=no,x=5,y=5,symbol=r200,polarity=positive,angle=0,'
                           'mirror=no,nx=1,ny=1,dx=0,dy=0,xscale=1,yscale=1']])
        self.assertEqual(result['histogram'], {'status': 'not_read', 'reason': 'dry_run'})
        script_path = Path(result['script_path'])
        self.assertTrue(script_path.is_file())
        self.assertEqual(script_path.parent, self.workspace.root / 'scripts' / 'draft')
        self.assertFalse(Path(result['report_path']).exists())
        self.assertEqual(result['command'],
                         'script_run,name=%s,params=%s,dirmode=global'
                         % (PYTHON, result['script_path'].replace('\\', '/')))
        self.assertEqual(literal(script_path.read_text(encoding='utf-8'), 'COMMANDS'),
                         result['plan'][0]['commands'] + result['plan'][1]['commands'])

    def test_invalid_feature_unit_or_layer_rejects_before_any_write(self):
        cases = [
            (dict(features=[LINE_FEATURE, {'kind': 'line', 'start': [0, 0]}]), r'features\[1\] is invalid'),
            (dict(features=[LINE_FEATURE], unit='mil'), 'unit must be'),
            (dict(features=[LINE_FEATURE], layer_name='../evil'), 'path separator'),
            (dict(features=[LINE_FEATURE], layer_name='a/b'), 'path separator'),
            (dict(features=[LINE_FEATURE], layer_name='a\\b'), 'path separator'),
            (dict(features=[LINE_FEATURE], layer_name=''), 'non-empty'),
            (dict(features=[]), 'non-empty list'),
        ]
        with mock.patch.object(server, '_trigger_gateway_script') as trigger:
            for kwargs, message in cases:
                kwargs = dict({'job_name': JOB, 'step_name': STEP, 'layer_name': LAYER}, **kwargs)
                with self.subTest(kwargs=kwargs):
                    with self.assertRaisesRegex(ValueError, message):
                        server.bulk_write_features(**kwargs)
        trigger.assert_not_called()
        self.assertEqual(self.draft_files(), [])

    def test_report_is_polled_and_histogram_read_after_completion(self):
        real_poll = batch_tools.poll_report

        def fake_poll(path, timeout_s, **kwargs):
            batch_tools.write_json_report(path, bulk_report())
            return real_poll(path, timeout_s, **kwargs)

        with mock.patch.object(server, '_trigger_gateway_script',
                               return_value={'status': 0, 'success': True, 'error': None}) as trigger, \
                mock.patch.object(batch_tools, 'poll_report', side_effect=fake_poll), \
                mock.patch.object(server, '_read_feature_histogram',
                                  return_value={'status': 'read', 'line': 5, 'pad': 0,
                                                'surf': 0, 'arc': 0, 'text': 0, 'total': 5}) as hist:
            result = server.bulk_write_features(JOB, STEP, LAYER, FEATURES, timeout_s=5)
        trigger.assert_called_once()
        hist.assert_called_once_with(JOB, STEP, LAYER)
        self.assertTrue(result['ok'])
        self.assertFalse(result['timed_out'])
        self.assertEqual(result['commands_ok'], 2)
        self.assertEqual(result['commands_failed'], 0)
        self.assertIsNone(result['first_failure'])
        self.assertEqual(result['histogram']['line'], 5)
        self.assertTrue(Path(result['script_path']).is_file())
        self.assertTrue(Path(result['report_path']).is_file())

    def test_a_gateway_timeout_is_not_a_failure_when_the_report_appears(self):
        real_poll = batch_tools.poll_report

        def fake_poll(path, timeout_s, **kwargs):
            batch_tools.write_json_report(path, bulk_report())
            return real_poll(path, timeout_s, **kwargs)

        with mock.patch.object(server, '_trigger_gateway_script',
                               return_value={'status': None, 'success': False,
                                             'error': 'Gateway reply timed out',
                                             'transport_lost': True}), \
                mock.patch.object(batch_tools, 'poll_report', side_effect=fake_poll), \
                mock.patch.object(server, '_read_feature_histogram',
                                  return_value={'status': 'read', 'line': 0, 'pad': 0,
                                                'surf': 0, 'arc': 0, 'text': 0, 'total': 0}):
            result = server.bulk_write_features(JOB, STEP, LAYER, FEATURES)
        self.assertTrue(result['ok'])
        self.assertTrue(result['trigger']['transport_lost'])
        self.assertIn('not proof', result['note'])

    def test_missing_report_returns_timed_out_without_raising(self):
        timed_out = {'ok': False, 'report': None, 'waited_s': 60.0, 'timed_out': True,
                     'polls': 240,
                     'error': 'The generated script did not write its JSON report within '
                              '60 s (240 polls): <path>. A Gateway timeout is not proof '
                              'that the batch failed: the script may still be running '
                              'inside get.exe.'}
        with mock.patch.object(server, '_trigger_gateway_script',
                               return_value={'status': 0, 'success': True, 'error': None}), \
                mock.patch.object(batch_tools, 'poll_report', return_value=timed_out), \
                mock.patch.object(server, '_read_feature_histogram') as hist:
            result = server.bulk_write_features(JOB, STEP, LAYER, FEATURES, timeout_s=60)
        hist.assert_not_called()
        self.assertFalse(result['ok'])
        self.assertTrue(result['timed_out'])
        self.assertTrue(result['executed'])
        self.assertEqual(result['histogram'], {'status': 'not_read', 'reason': 'timed_out'})
        self.assertIn('get.exe', result['error'])
        self.assertIn('Do not repeat', result['warning'])

    def test_failed_command_is_reported_with_first_failure(self):
        real_poll = batch_tools.poll_report
        report = bulk_report(statuses=(0, 126011), ok=False)
        report['first_failure'] = {'phase': 'write', 'index': 2, 'command': 'c2',
                                   'status': 126011, 'answer': 'bad'}

        def fake_poll(path, timeout_s, **kwargs):
            batch_tools.write_json_report(path, report)
            return real_poll(path, timeout_s, **kwargs)

        with mock.patch.object(server, '_trigger_gateway_script',
                               return_value={'status': 0, 'success': True, 'error': None}), \
                mock.patch.object(batch_tools, 'poll_report', side_effect=fake_poll), \
                mock.patch.object(server, '_read_feature_histogram',
                                  return_value={'status': 'unavailable'}):
            result = server.bulk_write_features(JOB, STEP, LAYER, FEATURES)
        self.assertFalse(result['ok'])
        self.assertEqual(result['commands_ok'], 1)
        self.assertEqual(result['commands_failed'], 1)
        self.assertEqual(result['first_failure']['index'], 2)
        self.assertEqual(result['commands_not_run'], 0)


class DumpToolTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix='genesis-dump-tool-')
        self.workspace = ScriptWorkspace(os.path.join(self.tmp, 'workspace'))
        self.patches = [
            mock.patch.object(server, '_script_workspace', self.workspace),
            mock.patch.object(server, '_resolve_genesis_python', return_value=PYTHON),
        ]
        for patcher in self.patches:
            patcher.start()

    def tearDown(self):
        for patcher in reversed(self.patches):
            patcher.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def fake_poll_writing(self, payload):
        real_poll = batch_tools.poll_report

        def fake_poll(path, timeout_s, **kwargs):
            batch_tools.write_json_report(path, payload)
            return real_poll(path, timeout_s, **kwargs)
        return fake_poll

    def test_tool_returns_only_a_summary_and_default_path(self):
        payload = batch_tools.build_dump_payload(JOB, STEP, LAYER, FEATURES_TEXT,
                                                 info_command='info,...',
                                                 generated_at='2026-12-05T11:00:00Z')
        with mock.patch.object(server, '_trigger_gateway_script',
                               return_value={'status': 0, 'success': True, 'error': None}) as trigger, \
                mock.patch.object(batch_tools, 'poll_report',
                                  side_effect=self.fake_poll_writing(payload)):
            result = server.dump_layer_features(JOB, STEP, LAYER, timeout_s=5)
        trigger.assert_called_once()
        self.assertTrue(result['ok'])
        self.assertFalse(result['timed_out'])
        self.assertEqual(result['feature_count'], 5)
        self.assertEqual(result['kinds'],
                         {'line': 1, 'arc': 1, 'pad': 1, 'surface': 1, 'text': 1})
        self.assertEqual(result['bbox'],
                         {'xmin': 0.0, 'ymin': 0.0, 'xmax': 10.0, 'ymax': 5.0})
        self.assertEqual(Path(result['path']).name, 'features_job1_step1_top.json')
        self.assertEqual(Path(result['path']).parent, self.workspace.root / 'reports')
        for forbidden in ('records', 'raw_lines', 'features', 'data'):
            self.assertNotIn(forbidden, result)
        script = Path(result['script_path']).read_text(encoding='utf-8')
        self.assertTrue(literal(script, 'INFO_COMMAND').startswith('info,out_file='))

    def test_generated_script_contains_the_verified_info_command(self):
        payload = batch_tools.build_dump_payload(JOB, STEP, LAYER, FEATURES_TEXT)
        with mock.patch.object(server, '_trigger_gateway_script',
                               return_value={'status': 0, 'success': True, 'error': None}), \
                mock.patch.object(batch_tools, 'poll_report',
                                  side_effect=self.fake_poll_writing(payload)):
            result = server.dump_layer_features(JOB, STEP, LAYER, timeout_s=5)
        script = Path(result['script_path']).read_text(encoding='utf-8')
        command = literal(script, 'INFO_COMMAND')
        info_file = literal(script, 'INFO_FILE')
        self.assertEqual(
            command,
            'info,out_file=%s,units=mm,args=-t layer -e job1/step1/top '
            '-d FEATURES -o feat_index' % info_file)
        self.assertTrue(os.path.isabs(info_file.replace('/', os.sep)))

    def test_explicit_path_outside_the_roots_is_refused_before_triggering(self):
        outside = os.path.join(os.path.sep + 'definitely-not-allowed', 'x.json')
        with mock.patch.object(server, '_trigger_gateway_script') as trigger:
            with self.assertRaisesRegex(ValueError, 'outside the allowed roots'):
                server.dump_layer_features(JOB, STEP, LAYER, path=outside)
        trigger.assert_not_called()

    def test_timeout_returns_summary_with_actionable_error(self):
        timed_out = {'ok': False, 'report': None, 'waited_s': 30.0, 'timed_out': True,
                     'polls': 121,
                     'error': 'The generated script did not write its JSON report within '
                              '30 s (121 polls): <path>. A Gateway timeout is not proof '
                              'that the batch failed: the script may still be running '
                              'inside get.exe.'}
        with mock.patch.object(server, '_trigger_gateway_script',
                               return_value={'status': 0, 'success': True, 'error': None}), \
                mock.patch.object(batch_tools, 'poll_report', return_value=timed_out):
            result = server.dump_layer_features(JOB, STEP, LAYER, timeout_s=30)
        self.assertFalse(result['ok'])
        self.assertTrue(result['timed_out'])
        self.assertEqual(result['feature_count'], 0)
        self.assertIsNone(result['bbox'])
        self.assertIn('get.exe', result['error'])

    def test_script_error_report_is_returned_as_failure(self):
        payload = {'schema': 'genesis-feature-dump-v1', 'job': JOB, 'step': STEP,
                   'layer': LAYER, 'feature_count': 0,
                   'kinds': {'line': 0, 'arc': 0, 'pad': 0, 'surface': 0, 'text': 0},
                   'bbox': None, 'warning_count': 0, 'records': [],
                   'error': 'Traceback: import Genesis failed', 'ok': False}
        with mock.patch.object(server, '_trigger_gateway_script',
                               return_value={'status': 8007, 'success': False,
                                             'error': 'Field does not exist'}), \
                mock.patch.object(batch_tools, 'poll_report',
                                  side_effect=self.fake_poll_writing(payload)):
            result = server.dump_layer_features(JOB, STEP, LAYER, timeout_s=5)
        self.assertFalse(result['ok'])
        self.assertIn('import Genesis failed', result['error'])


class RunGenesisScriptFixTests(unittest.TestCase):
    """``run_genesis_script`` sends the verified program/script trigger."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix='genesis-run-script-')
        self.workspace = ScriptWorkspace(os.path.join(self.tmp, 'workspace'))
        self.script = self.workspace.root / 'scripts' / 'draft' / 'demo.py'
        self.script.parent.mkdir(parents=True, exist_ok=True)
        self.script.write_text('print("hello")\n', encoding='utf-8')
        self.patches = [
            mock.patch.object(server, '_script_workspace', self.workspace),
        ]
        for patcher in self.patches:
            patcher.start()

    def tearDown(self):
        for patcher in reversed(self.patches):
            patcher.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_signature_has_the_new_optional_parameters(self):
        parameters = __import__('inspect').signature(server.run_genesis_script).parameters
        self.assertEqual(parameters['python_executable'].default, '')
        self.assertEqual(parameters['timeout_s'].default, 30)
        self.assertIs(parameters['manual_confirmation'].default, False)

    def test_command_uses_name_python_and_params_script(self):
        root = FakeGatewayRoot()
        with mock.patch.object(server, '_get_root', return_value=root), \
                mock.patch.object(server, '_resolve_genesis_python', return_value=PYTHON):
            result = server.run_genesis_script('scripts/draft/demo.py',
                                               manual_confirmation=True)
        expected = ('script_run,name=C:/Python/Python38/python.exe,params=%s,dirmode=global'
                    % str(self.script).replace('\\', '/'))
        self.assertEqual(result['command'], expected)
        self.assertEqual(root.commands, [expected])
        self.assertEqual(result['python_executable'], PYTHON)
        self.assertEqual(result['timeout_s'], 30)
        self.assertIn('not proof', result['note'])
        self.assertEqual(result['result']['status'], 0)
        self.assertIs(result['result']['success'], True)

    def test_python_resolution_prefers_argument_then_config_then_default(self):
        with mock.patch.object(server.genesis_setup, 'load_config',
                               return_value={'genesis_python': 'D:/Python38/python.exe'}):
            self.assertEqual(server._resolve_genesis_python(),
                             'D:/Python38/python.exe')
            self.assertEqual(server._resolve_genesis_python('E:/custom/python.exe'),
                             'E:/custom/python.exe')
        with mock.patch.object(server.genesis_setup, 'load_config', return_value={}):
            self.assertEqual(server._resolve_genesis_python(), batch_tools.DEFAULT_PYTHON)
        with mock.patch.object(server.genesis_setup, 'load_config',
                               side_effect=RuntimeError('broken config')):
            self.assertEqual(server._resolve_genesis_python(), batch_tools.DEFAULT_PYTHON)

    def test_explicit_python_executable_reaches_the_trigger(self):
        root = FakeGatewayRoot()
        with mock.patch.object(server, '_get_root', return_value=root):
            result = server.run_genesis_script('scripts/draft/demo.py',
                                               manual_confirmation=True,
                                               python_executable='E:/custom/python.exe')
        self.assertEqual(result['python_executable'], 'E:/custom/python.exe')
        self.assertTrue(result['command'].startswith(
            'script_run,name=E:/custom/python.exe,params='))

    def test_invalid_timeout_is_refused_before_the_trigger(self):
        with mock.patch.object(server, '_get_root') as root:
            for value in (0, 601, True, '30'):
                with self.subTest(timeout_s=value):
                    with self.assertRaisesRegex(ValueError, 'timeout_s must be'):
                        server.run_genesis_script('scripts/draft/demo.py',
                                                  manual_confirmation=True,
                                                  timeout_s=value)
        root.assert_not_called()

    def test_sha256_check_still_runs_before_the_trigger(self):
        with mock.patch.object(server, '_get_root') as root:
            with self.assertRaisesRegex(ValueError, 'SHA-256'):
                server.run_genesis_script('scripts/draft/demo.py',
                                          manual_confirmation=True,
                                          expected_sha256='0' * 64)
        root.assert_not_called()

    def test_only_draft_scripts_may_be_executed(self):
        with self.assertRaisesRegex(ValueError, 'under scripts/draft'):
            server.run_genesis_script('scripts/reviewed/demo.py',
                                      manual_confirmation=True)

    def test_manual_confirmation_is_still_required(self):
        with self.assertRaisesRegex(ValueError, 'manual_confirmation'):
            server.run_genesis_script('scripts/draft/demo.py')

    def test_10004_is_still_marked_as_indeterminate(self):
        root = FakeGatewayRoot(status=10004)
        with mock.patch.object(server, '_get_root', return_value=root), \
                mock.patch.object(server, '_resolve_genesis_python', return_value=PYTHON):
            result = server.run_genesis_script('scripts/draft/demo.py',
                                               manual_confirmation=True)
        self.assertIsNone(result['result']['success'])
        self.assertEqual(result['result']['outcome'], 'script_exited')

    def test_docstring_states_the_in_process_facts(self):
        docstring = server.run_genesis_script.__doc__
        self.assertIn('MILLIMETRES', docstring)
        self.assertIn('8007', docstring)
        self.assertIn('10004', docstring)
        self.assertIn('timeout', docstring.lower())
        self.assertIn('not necessarily a failure', docstring)


class ReadBatchReportTests(unittest.TestCase):
    """The offline report reader never contacts Genesis and never leaks records."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix='genesis-read-report-')
        self.workspace = ScriptWorkspace(os.path.join(self.tmp, 'workspace'))
        self.patcher = mock.patch.object(server, '_script_workspace', self.workspace)
        self.patcher.start()

    def tearDown(self):
        self.patcher.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_bulk_report_summary(self):
        path = self.workspace.root / 'reports' / 'bulk_write_1.json'
        batch_tools.write_json_report(path, bulk_report())
        result = server.read_batch_report(str(path))
        self.assertEqual(result['kind'], 'bulk_write')
        self.assertTrue(result['ok'])
        self.assertEqual(result['commands_ok'], 2)
        self.assertEqual(result['layer'], LAYER)
        self.assertNotIn('commands', result)

    def test_dump_report_summary_has_no_records(self):
        path = self.workspace.root / 'reports' / 'features_job1_step1_top.json'
        payload = batch_tools.build_dump_payload(JOB, STEP, LAYER, FEATURES_TEXT)
        batch_tools.write_json_report(path, payload)
        result = server.read_batch_report(str(path))
        self.assertEqual(result['kind'], 'feature_dump')
        self.assertEqual(result['feature_count'], 5)
        self.assertNotIn('records', result)
        self.assertNotIn('warnings', result)

    def test_unknown_schema_and_missing_file_are_refused(self):
        path = self.workspace.root / 'reports' / 'other.json'
        batch_tools.write_json_report(path, {'schema': 'something-else'})
        with self.assertRaisesRegex(ValueError, 'unsupported report schema'):
            server.read_batch_report(str(path))
        with self.assertRaisesRegex(ValueError, 'not a readable JSON report'):
            server.read_batch_report(str(self.workspace.root / 'reports' / 'missing.json'))

    def test_outside_path_is_refused(self):
        outside = os.path.join(os.path.sep + 'definitely-not-allowed', 'x.json')
        with self.assertRaisesRegex(ValueError, 'outside the allowed roots'):
            server.read_batch_report(outside)


class GeneratedScriptExecutionTests(unittest.TestCase):
    """Execute the generated scripts offline against a fake in-process Genesis.

    This proves the embedded helpers are self-contained (an earlier draft
    referenced a module constant that does not exist inside get.exe) and that
    the report/payload shapes are exactly what the MCP workers poll for.
    """

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix='genesis-batch-exec-')
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def write_fake_genesis(self, source):
        with open(os.path.join(self.tmp, 'Genesis.py'), 'w', encoding='utf-8',
                  newline='\n') as handle:
            handle.write(source)

    def execute(self, script_text, name):
        path = os.path.join(self.tmp, name)
        with open(path, 'w', encoding='utf-8', newline='\n') as handle:
            handle.write(script_text)
        env = dict(os.environ, PYTHONPATH=self.tmp)
        completed = subprocess.run([sys.executable, '-B', path], env=env,
                                   stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                   stderr=subprocess.PIPE, timeout=120)
        stderr = completed.stderr.decode('utf-8', 'replace')
        self.assertEqual(completed.returncode, 0, stderr)
        self.assertEqual(stderr, '')

    def test_generated_bulk_script_runs_and_writes_the_report(self):
        self.write_fake_genesis(
            'class Genesis:\n'
            '    def __init__(self):\n'
            '        self.STATUS = 0\n'
            '        self.COMANS = ""\n'
            '    def COM(self, command):\n'
            '        self.COMANS = ""\n'
            '        self.STATUS = 0\n'
            '        return ""\n')
        plan = batch_tools.plan_bulk(FEATURES)
        report_path = os.path.join(self.tmp, 'bulk.json')
        script = batch_tools.build_bulk_script(JOB, STEP, LAYER, 'mm', plan['commands'],
                                               report_path)
        self.execute(script, 'bulk.py')
        with open(report_path, encoding='utf-8') as handle:
            report = json.load(handle)
        self.assertTrue(report['ok'])
        self.assertEqual(report['commands_total'], plan['commands_total'])
        self.assertEqual(report['commands_ok'], plan['commands_total'])
        self.assertEqual(report['commands_failed'], 0)
        self.assertEqual(report['commands_not_run'], 0)
        self.assertEqual([item['command'] for item in report['setup']],
                         literal(script, 'SETUP'))
        self.assertEqual([item['command'] for item in report['commands']],
                         plan['commands'])

    def test_generated_dump_script_parses_and_writes_json(self):
        fixture = '\n'.join(FEATURES_TEXT)
        self.write_fake_genesis(
            'FIXTURE = ' + repr(fixture) + '\n'
            'class Genesis:\n'
            '    def __init__(self):\n'
            '        self.STATUS = 0\n'
            '        self.COMANS = ""\n'
            '    def COM(self, command):\n'
            '        self.COMANS = ""\n'
            '        self.STATUS = 0\n'
            '        if command.startswith("info,out_file="):\n'
            '            path = command.split("out_file=", 1)[1].split(",", 1)[0]\n'
            '            with open(path, "w", encoding="utf-8") as handle:\n'
            '                handle.write(FIXTURE)\n'
            '        return ""\n')
        output_path = os.path.join(self.tmp, 'features.json')
        info_file = os.path.join(self.tmp, '_dump.info')
        script = batch_tools.build_dump_script(JOB, STEP, LAYER, info_file, output_path)
        self.execute(script, 'dump.py')
        with open(output_path, encoding='utf-8') as handle:
            payload = json.load(handle)
        summary = batch_tools.summarize_dump(payload)
        self.assertTrue(summary['ok'])
        self.assertEqual(summary['feature_count'], 5)
        self.assertEqual(summary['bbox'],
                         {'xmin': 0.0, 'ymin': 0.0, 'xmax': 10.0, 'ymax': 5.0})
        self.assertFalse(os.path.exists(info_file))
        self.assertEqual(payload['info_command'], literal(script, 'INFO_COMMAND'))


class ToolRegistryTests(unittest.TestCase):
    def test_three_batch_tools_are_registered(self):
        names = {tool.name for tool in server.mcp._tool_manager.list_tools()}
        for name in ('bulk_write_features', 'dump_layer_features', 'read_batch_report'):
            self.assertIn(name, names)


if __name__ == '__main__':
    unittest.main()
