# -*- coding: utf-8 -*-
r"""Offline tests for the ten console tools added to ``server.py``.

Run from the repository root::

    .\.venv\Scripts\python.exe -m unittest discover -s tests -p "test_server_console_tools.py" -v
    .\.venv\Scripts\python.exe -m unittest discover -s tests -v

Nothing here connects to Genesis, sends COM/AUX, starts a console sampler or
starts the elevated bridge tailer: ``genesis_console`` and the lazily bound
``server.genesis_console_bridge`` symbol are monkeypatched, so no child
process, no ``AttachConsole`` call and no ``--serve`` tailer can happen.
Importing ``server`` must stay inert (no new thread, no console child, empty
command history, no console or bridge module imported).
"""
from __future__ import annotations

import ast
import inspect
import os
import subprocess
import sys
import threading
import time
import unittest
from unittest import mock

REPO_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO_DIR not in sys.path:
    sys.path.insert(0, REPO_DIR)

# Import side-effect evidence, captured around ``import server`` below.
_THREAD_IDS_BEFORE_SERVER_IMPORT = {thread.ident for thread in threading.enumerate()}
import genesis_console  # noqa: E402  (inert: defines functions only)
_SPAWNS_BEFORE_SERVER_IMPORT = genesis_console._CHILD_SPAWNS
_ATTACHES_BEFORE_SERVER_IMPORT = genesis_console._ATTACH_CALLS

import server  # noqa: E402

_THREAD_IDS_AFTER_SERVER_IMPORT = {thread.ident for thread in threading.enumerate()}
_SPAWNS_AFTER_SERVER_IMPORT = genesis_console._CHILD_SPAWNS
_ATTACHES_AFTER_SERVER_IMPORT = genesis_console._ATTACH_CALLS
_HISTORY_LENGTH_AT_IMPORT = len(server._command_history)
_BRIDGE_AT_IMPORT = server.genesis_console_bridge

CONSOLE_TOOLS = (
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
BRIDGE_TOOLS = ('read_genesis_console_bridge', 'genesis_console_capture_status',
                'read_genesis_console_auto')
EXPECTED_TOOL_COUNT = 59
TEST_LOG_PATH = os.path.join(os.sep + 'logs', 'genesis-console.jsonl')


def _bridge_stub(log_path=TEST_LOG_PATH):
    """Stand-in for ``genesis_console_bridge``: every public call is a mock."""
    return mock.Mock(
        DEFAULT_LOG_PATH=log_path,
        read_log=mock.Mock(return_value={'ok': True, 'log_path': log_path, 'records': [],
                                         'count': 0, 'last_seq': 0, 'warnings': []}),
        probe_log=mock.Mock(return_value={'ok': True, 'log_path': log_path, 'exists': True,
                                          'size_bytes': 10, 'last_seq': 3}),
        attach_or_bridge=mock.Mock(return_value={'ok': True, 'mode': 'direct',
                                                 'direct_error': None, 'records': [],
                                                 'count': 0, 'last_seq': None}),
        start_command=mock.Mock(return_value='Run "start_console_tailer.cmd" (it self-elevates)'),
        stop_path_for=mock.Mock(return_value=log_path + '.stop'),
    )


def _snapshot_payload(records=(), ok=True):
    """A fresh snapshot-shaped dict, as ``genesis_console.snapshot`` returns."""
    return {
        'ok': ok,
        'target': {'pid': 15852, 'process': 'get.exe', 'title': 'Genesis'},
        'rows_read': 3,
        'record_count': len(records),
        'records': list(records),
        'raw_lines': ['***********COMMAND 05Dec2026.104434.316 GFX 15852 1 03.05 Windows'],
        'error_count': 0,
        'warnings': [],
        'source': 'snapshot',
        'truncated': False,
        'console_status_note': 'console value is not a return code',
        'warning': 'module warning',
    }


class ImportSafetyTest(unittest.TestCase):
    """Importing ``server`` must not connect, spawn a console child or start a thread."""

    def test_import_started_no_thread_and_no_console_child(self):
        self.assertEqual(_THREAD_IDS_AFTER_SERVER_IMPORT - _THREAD_IDS_BEFORE_SERVER_IMPORT, set())
        self.assertEqual(_SPAWNS_AFTER_SERVER_IMPORT, _SPAWNS_BEFORE_SERVER_IMPORT)
        self.assertEqual(_ATTACHES_AFTER_SERVER_IMPORT, _ATTACHES_BEFORE_SERVER_IMPORT)

    def test_import_left_no_genesis_session_and_an_empty_history(self):
        self.assertIsNone(server._root)
        self.assertFalse(server._demand_active)
        self.assertEqual(_HISTORY_LENGTH_AT_IMPORT, 0)

    def test_console_module_is_imported_lazily_inside_the_tools(self):
        # A top-level ``import genesis_console`` would put it in the module globals.
        self.assertNotIn('genesis_console', vars(server))

    def test_the_bridge_module_is_bound_lazily_and_import_starts_nothing(self):
        # ``server.genesis_console_bridge`` is a placeholder until a bridge tool runs.
        self.assertIs(_BRIDGE_AT_IMPORT, None)
        self.assertTrue(callable(server._load_console_bridge))
        self.assertFalse(hasattr(server.genesis_console_bridge, 'serve'))

    def test_fresh_interpreter_import_imports_neither_console_module(self):
        code = (
            'import sys, server; '
            'print("genesis_console" in sys.modules, '
            '"genesis_console_bridge" in sys.modules, '
            'server.genesis_console_bridge is None, '
            'len(server.mcp._tool_manager.list_tools()))'
        )
        completed = subprocess.run([sys.executable, '-B', '-c', code], cwd=REPO_DIR,
                                   stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                   stderr=subprocess.PIPE, timeout=120)
        stdout = completed.stdout.decode('utf-8', 'replace').strip()
        stderr = completed.stderr.decode('utf-8', 'replace').strip()
        self.assertEqual(completed.returncode, 0, stderr)
        self.assertEqual(stdout, 'False False True %d' % EXPECTED_TOOL_COUNT)
        self.assertEqual(stderr, '')


class ToolRegistryTest(unittest.TestCase):
    def test_all_ten_tools_exist_as_plain_sync_callables(self):
        for name in CONSOLE_TOOLS:
            with self.subTest(tool=name):
                function = getattr(server, name, None)
                self.assertTrue(callable(function))
                # Plain ``def`` keeps ThreadedFastMCP wrapping it in asyncio.to_thread.
                self.assertFalse(inspect.iscoroutinefunction(function))

    def test_registered_tool_count_is_59_and_includes_the_new_names(self):
        tools = server.mcp._tool_manager.list_tools()
        names = {tool.name for tool in tools}
        self.assertEqual(len(tools), EXPECTED_TOOL_COUNT)
        self.assertEqual(set(CONSOLE_TOOLS) - names, set())
        self.assertEqual(len(names), EXPECTED_TOOL_COUNT)

    def test_the_three_bridge_tools_do_not_take_the_genesis_lock(self):
        # The docstrings mention the lock, so inspect the code, not the prose.
        for name in BRIDGE_TOOLS:
            with self.subTest(tool=name):
                tree = ast.parse(inspect.getsource(getattr(server, name)))
                used = {node.id for node in ast.walk(tree) if isinstance(node, ast.Name)}
                used |= {node.attr for node in ast.walk(tree)
                         if isinstance(node, ast.Attribute)}
                self.assertNotIn('_genesis_lock', used)


class ValidationTest(unittest.TestCase):
    """Invalid arguments raise ValueError and never reach the console module."""

    def test_read_console_validation(self):
        with mock.patch.object(genesis_console, 'snapshot') as snapshot:
            for value in (0, 201, -1, True, 1.5, '5', None):
                with self.subTest(tail_lines=value):
                    with self.assertRaisesRegex(ValueError, 'tail_lines must be between 1 and 200'):
                        server.read_genesis_console(tail_lines=value)
            for pid in (0, -1, True, '15852', 1.5):
                with self.subTest(pid=pid):
                    with self.assertRaisesRegex(ValueError, 'pid must be a positive integer'):
                        server.read_genesis_console(pid=pid)
            for title in ('a\nb', 'a\rb', 'a\x00b', 'x' * 257, None, 7):
                with self.subTest(title=title):
                    with self.assertRaisesRegex(ValueError, 'title must be a string'):
                        server.read_genesis_console(title=title)
            for include_raw in (1, 0, 'true', None):
                with self.subTest(include_raw=include_raw):
                    with self.assertRaisesRegex(ValueError, 'include_raw must be a boolean'):
                        server.read_genesis_console(include_raw=include_raw)
        snapshot.assert_not_called()

    def test_start_monitor_validation(self):
        with mock.patch.object(genesis_console, 'start_monitor') as start_monitor:
            for value in (10, 99, 10001, True, 300.5, '300', None):
                with self.subTest(poll_ms=value):
                    with self.assertRaisesRegex(ValueError, 'poll_ms must be between 100 and 10000'):
                        server.start_genesis_console_monitor(poll_ms=value)
            for pid in (0, -1, True, '15852'):
                with self.subTest(pid=pid):
                    with self.assertRaisesRegex(ValueError, 'pid must be a positive integer'):
                        server.start_genesis_console_monitor(pid=pid)
            with self.assertRaisesRegex(ValueError, 'tail_lines must be between 1 and 200'):
                server.start_genesis_console_monitor(tail_lines=0)
        start_monitor.assert_not_called()

    def test_events_validation(self):
        with mock.patch.object(genesis_console, 'events') as events:
            for value in (0, 201, -1, True, 5.0, '5'):
                with self.subTest(limit=value):
                    with self.assertRaisesRegex(ValueError, 'limit must be between 1 and 200'):
                        server.get_genesis_console_events(limit=value)
            for since_seq in (-1, True, '3', 1.5):
                with self.subTest(since_seq=since_seq):
                    with self.assertRaisesRegex(ValueError, 'since_seq must be a non-negative integer'):
                        server.get_genesis_console_events(since_seq=since_seq)
            for only_failures in (1, 0, 'true', None):
                with self.subTest(only_failures=only_failures):
                    with self.assertRaisesRegex(ValueError, 'only_failures must be a boolean'):
                        server.get_genesis_console_events(only_failures=only_failures)
        events.assert_not_called()

    def test_command_history_validation_keeps_the_recovered_message(self):
        for value in (0, 201, -1, True, 20.0, '20'):
            with self.subTest(limit=value):
                with self.assertRaisesRegex(ValueError, 'limit must be between 1 and 200.'):
                    server.get_genesis_command_history(limit=value)

    def test_title_is_stripped_before_it_reaches_the_module(self):
        self.assertEqual(server._validate_console_args(title='  get.exe  ')['title'], 'get.exe')
        self.assertEqual(server._validate_console_args(title='   ')['title'], '')
        with mock.patch.object(genesis_console, 'snapshot', side_effect=lambda **kwargs: _snapshot_payload()) as snapshot:
            server.read_genesis_console(title='  My Genesis window  ')
        self.assertEqual(snapshot.call_args.kwargs['title'], 'My Genesis window')

    def test_boundary_values_are_accepted(self):
        with mock.patch.object(genesis_console, 'snapshot', side_effect=lambda **kwargs: _snapshot_payload()) as snapshot:
            server.read_genesis_console(tail_lines=200, pid=1, title='')
        self.assertEqual(snapshot.call_args.kwargs, {'pid': 1, 'title': '', 'tail_lines': 200})
        with mock.patch.object(genesis_console, 'start_monitor', return_value={'ok': True}) as start_monitor:
            server.start_genesis_console_monitor(poll_ms=10000, tail_lines=200)
        self.assertEqual(start_monitor.call_args.kwargs, {'pid': None, 'title': '', 'poll_ms': 10000, 'tail_lines': 200})

    def test_log_path_validation_accepts_the_boundaries(self):
        validator = mock.Mock()
        stub = mock.Mock(validate_log_path=validator)
        with mock.patch.object(server, 'genesis_console_bridge', stub):
            self.assertEqual(server._validate_console_args(log_path='')['log_path'], '')
            self.assertEqual(server._validate_console_args(log_path=' C:\\logs\\a.jsonl ')['log_path'],
                             'C:\\logs\\a.jsonl')
            self.assertEqual(server._validate_console_args(log_path='x' * 1024)['log_path'], 'x' * 1024)
        # The trimmed, non-empty path is handed to the reader's allowlist check.
        self.assertEqual([call.args for call in validator.call_args_list],
                         [('C:\\logs\\a.jsonl',), ('x' * 1024,)])


class ForwardingTest(unittest.TestCase):
    """Each tool forwards exactly its normalised arguments and returns the module result."""

    def test_list_consoles_wraps_the_module_list(self):
        consoles = [{'pid': 15852, 'process': 'get.exe', 'title': 'Genesis', 'is_genesis': True}]
        with mock.patch.object(genesis_console, 'list_consoles', return_value=consoles) as listing:
            result = server.list_genesis_consoles()
        listing.assert_called_once_with()
        self.assertEqual(result['console_count'], 1)
        self.assertIs(result['consoles'], consoles)
        self.assertIn('does not prove', result['warning'])

    def test_read_console_forwards_arguments_and_strips_raw(self):
        payload = _snapshot_payload(records=[{
            'seq': 0, 'kind': 'command', 'status': -1, 'ok': None, 'has_error': False,
            'error_lines': [], 'raw': '***********COMMAND ... script_run ... (-1)',
        }])
        with mock.patch.object(genesis_console, 'snapshot', return_value=payload) as snapshot:
            result = server.read_genesis_console(tail_lines=5, pid=15852, title='  win  ',
                                                 include_raw=False)
        snapshot.assert_called_once_with(pid=15852, title='win', tail_lines=5)
        self.assertNotIn('raw', result['records'][0])
        self.assertEqual(result['records'][0]['status'], -1)
        self.assertIsNone(result['records'][0]['ok'])
        self.assertIs(result['include_raw'], False)
        self.assertIs(result['ok'], True)
        self.assertIn('not proof', result['warning'])

    def test_read_console_keeps_raw_when_requested(self):
        payload = _snapshot_payload(records=[{'seq': 0, 'kind': 'command', 'status': 22,
                                              'ok': None, 'has_error': False,
                                              'error_lines': [], 'raw': 'raw record'}])
        with mock.patch.object(genesis_console, 'snapshot', return_value=payload):
            result = server.read_genesis_console(tail_lines=5, include_raw=True)
        self.assertEqual(result['records'][0]['raw'], 'raw record')
        self.assertIs(result['include_raw'], True)

    def test_read_console_returns_the_clean_error_dict_with_the_integrity_hint(self):
        module_hint = 'AttachConsole can fail when the console is elevated and this process is not.'
        payload = _snapshot_payload(ok=False)
        payload.update({'error': 'AttachConsole(15852) failed (WinError 5)', 'hint': module_hint,
                        'truncated': True, 'records': []})
        payload['warnings'].append(payload['error'])
        with mock.patch.object(genesis_console, 'snapshot', return_value=payload):
            result = server.read_genesis_console(pid=15852, include_raw=False)
        self.assertIs(result['ok'], False)
        self.assertEqual(result['error'], 'AttachConsole(15852) failed (WinError 5)')
        self.assertEqual(result['records'], [])
        self.assertIn(module_hint, result['hint'])
        self.assertIn(server._CONSOLE_INTEGRITY_HINT, result['hint'])
        self.assertEqual(payload['hint'], module_hint)  # module dict not mutated
        self.assertIn('C:\\Python\\Python38\\python.exe', result['hint'])

    def test_start_monitor_forwards_arguments_and_returns_the_module_dict(self):
        payload = {'ok': True, 'running': True, 'target': {'pid': 15852},
                   'poll_ms': 500, 'tail_lines': 10}
        with mock.patch.object(genesis_console, 'start_monitor', return_value=payload) as start_monitor:
            result = server.start_genesis_console_monitor(pid=15852, title=' t ', poll_ms=500,
                                                          tail_lines=10)
        start_monitor.assert_called_once_with(pid=15852, title='t', poll_ms=500, tail_lines=10)
        self.assertIs(result, payload)

    def test_start_monitor_forwards_the_defaults(self):
        with mock.patch.object(genesis_console, 'start_monitor', return_value={'ok': True}) as start_monitor:
            server.start_genesis_console_monitor()
        start_monitor.assert_called_once_with(pid=None, title='', poll_ms=300, tail_lines=40)

    def test_start_monitor_failure_dict_is_returned_unchanged(self):
        payload = {'ok': False, 'running': True,
                   'error': 'a console monitor is already running',
                   'hint': 'Call stop_monitor() first.'}
        with mock.patch.object(genesis_console, 'start_monitor', return_value=payload):
            self.assertIs(server.start_genesis_console_monitor(), payload)

    def test_monitor_status_returns_the_module_dict(self):
        payload = {'ok': True, 'running': False, 'next_step': 'start_monitor(pid=...) to begin sampling.'}
        with mock.patch.object(genesis_console, 'monitor_status', return_value=payload) as monitor_status:
            self.assertIs(server.genesis_console_monitor_status(), payload)
        monitor_status.assert_called_once_with()

    def test_events_forwards_filters_and_returns_the_module_dict(self):
        payload = {'ok': True, 'count': 0, 'records': []}
        with mock.patch.object(genesis_console, 'events', return_value=payload) as events:
            self.assertIs(server.get_genesis_console_events(limit=5, since_seq=3,
                                                            only_failures=True), payload)
        events.assert_called_once_with(limit=5, since_seq=3, only_failures=True)

    def test_events_forwards_the_defaults(self):
        with mock.patch.object(genesis_console, 'events', return_value={'ok': True}) as events:
            server.get_genesis_console_events()
        events.assert_called_once_with(limit=50, since_seq=None, only_failures=False)

    def test_stop_monitor_returns_the_module_dict_and_is_repeatable(self):
        payload = {'ok': True, 'running': False, 'stopped': False,
                   'message': 'no console monitor is running'}
        with mock.patch.object(genesis_console, 'stop_monitor', return_value=payload) as stop_monitor:
            self.assertIs(server.stop_genesis_console_monitor(), payload)
            self.assertIs(server.stop_genesis_console_monitor(), payload)
        self.assertEqual(stop_monitor.call_count, 2)


class ConsoleBridgeToolsTest(unittest.TestCase):
    """The three bridge tools: default log path, verbatim forwarding, mode reporting, status."""

    def setUp(self):
        self._saved_state = dict(server._console_direct_state)
        server._console_direct_state.update(state=None, last_error=None,
                                            last_error_utc=None, last_success_utc=None)

    def tearDown(self):
        server._console_direct_state.clear()
        server._console_direct_state.update(self._saved_state)

    def test_read_bridge_validation_rejects_bad_arguments(self):
        stub = _bridge_stub()
        with mock.patch.object(server, 'genesis_console_bridge', stub):
            for limit in (0, 500, -1, True, 50.0, '50', None):
                with self.subTest(limit=limit):
                    with self.assertRaisesRegex(ValueError, 'limit must be between 1 and 200'):
                        server.read_genesis_console_bridge(limit=limit)
            for since_seq in (-1, True, '3', 1.5):
                with self.subTest(since_seq=since_seq):
                    with self.assertRaisesRegex(
                            ValueError, 'since_seq must be a non-negative integer'):
                        server.read_genesis_console_bridge(since_seq=since_seq)
            for only_failures in (1, 0, 'true', None):
                with self.subTest(only_failures=only_failures):
                    with self.assertRaisesRegex(ValueError, 'only_failures must be a boolean'):
                        server.read_genesis_console_bridge(only_failures=only_failures)
            for include_raw in (1, 0, 'true', None):
                with self.subTest(include_raw=include_raw):
                    with self.assertRaisesRegex(ValueError, 'include_raw must be a boolean'):
                        server.read_genesis_console_bridge(include_raw=include_raw)
            for log_path in ('a\x00b', 'a\nb', 'x' * 1025, None, 7):
                with self.subTest(log_path=repr(log_path)[:40]):
                    with self.assertRaisesRegex(ValueError, 'log_path must'):
                        server.read_genesis_console_bridge(log_path=log_path)
        stub.read_log.assert_not_called()

    def test_status_and_auto_validate_the_log_path(self):
        stub = _bridge_stub()
        with mock.patch.object(server, 'genesis_console_bridge', stub):
            for function in (server.genesis_console_capture_status,
                             server.read_genesis_console_auto):
                with self.subTest(tool=function.__name__):
                    with self.assertRaisesRegex(ValueError, 'log_path must'):
                        function(log_path='a\x00b')
        stub.probe_log.assert_not_called()
        stub.attach_or_bridge.assert_not_called()

    def test_read_bridge_defaults_the_log_path_and_forwards_verbatim(self):
        stub = _bridge_stub()
        with mock.patch.object(server, 'genesis_console_bridge', stub):
            result = server.read_genesis_console_bridge(limit=5, since_seq=3,
                                                        only_failures=True, include_raw=True)
        stub.read_log.assert_called_once_with(log_path=stub.DEFAULT_LOG_PATH, limit=5,
                                              since_seq=3, only_failures=True, include_raw=True)
        self.assertIs(result, stub.read_log.return_value)

    def test_read_bridge_forwards_an_explicit_log_path_and_the_defaults(self):
        stub = _bridge_stub()
        with mock.patch.object(server, 'genesis_console_bridge', stub):
            server.read_genesis_console_bridge(log_path='  C:\\reports\\x.jsonl  ')
        stub.read_log.assert_called_once_with(log_path='C:\\reports\\x.jsonl', limit=50,
                                              since_seq=None, only_failures=False,
                                              include_raw=False)

    def test_read_bridge_returns_a_structured_error_when_the_module_raises(self):
        stub = _bridge_stub()
        stub.read_log.side_effect = OSError('denied by the tailer ACL')
        with mock.patch.object(server, 'genesis_console_bridge', stub):
            result = server.read_genesis_console_bridge()
        self.assertIs(result['ok'], False)
        self.assertIn('OSError: denied by the tailer ACL', result['error'])
        self.assertIn('hint', result)
        self.assertIn('records', result)

    def test_auto_defaults_the_log_path_and_forwards_arguments(self):
        stub = _bridge_stub()
        with mock.patch.object(server, 'genesis_console_bridge', stub):
            server.read_genesis_console_auto()
        stub.attach_or_bridge.assert_called_once_with(pid=None, title='',
                                                      log_path=stub.DEFAULT_LOG_PATH,
                                                      tail_lines=40)

    def test_auto_keeps_mode_and_direct_error_from_the_bridge_module(self):
        stub = _bridge_stub()
        fallback = {'ok': True, 'mode': 'bridge',
                    'direct_error': 'AttachConsole(15852) failed (WinError 5)',
                    'records': [{'command': 'disp_on', 'status': -1}], 'count': 1,
                    'last_seq': 4, 'hint': 'start the elevated tailer'}
        stub.attach_or_bridge.return_value = fallback
        with mock.patch.object(server, 'genesis_console_bridge', stub):
            result = server.read_genesis_console_auto(tail_lines=7, pid=15852,
                                                      title='  Genesis  ',
                                                      log_path='C:\\reports\\x.jsonl')
        stub.attach_or_bridge.assert_called_once_with(pid=15852, title='Genesis',
                                                      log_path='C:\\reports\\x.jsonl',
                                                      tail_lines=7)
        self.assertEqual(result['mode'], 'bridge')
        self.assertEqual(result['direct_error'], fallback['direct_error'])
        self.assertEqual(result['records'], fallback['records'])
        self.assertEqual(result['last_seq'], 4)
        self.assertEqual(server._console_direct_state['state'], 'blocked')
        self.assertEqual(server._console_direct_state['last_error'],
                         fallback['direct_error'])

    def test_auto_always_reports_a_mode_and_direct_error(self):
        stub = _bridge_stub()
        stub.attach_or_bridge.return_value = {'ok': False}
        with mock.patch.object(server, 'genesis_console_bridge', stub):
            result = server.read_genesis_console_auto(pid=1)
        self.assertEqual(result['mode'], 'direct')
        self.assertIsNone(result['direct_error'])

    def test_auto_returns_a_structured_error_when_the_module_raises(self):
        stub = _bridge_stub()
        stub.attach_or_bridge.side_effect = RuntimeError('boom')
        with mock.patch.object(server, 'genesis_console_bridge', stub):
            result = server.read_genesis_console_auto(pid=15852)
        self.assertIs(result['ok'], False)
        self.assertIn('RuntimeError: boom', result['error'])
        self.assertEqual(result['mode'], 'direct')
        self.assertIn('hint', result)

    def test_capture_status_combines_the_probe_with_cheap_direct_checks(self):
        stub = _bridge_stub()
        stub.probe_log.return_value = {'ok': True, 'exists': True, 'size_bytes': 42,
                                       'last_seq': 9, 'age_seconds': 0.2,
                                       'log_path': stub.DEFAULT_LOG_PATH}
        consoles = [{'pid': 1, 'process': 'get.exe', 'title': 'Genesis', 'is_genesis': True},
                    {'pid': 2, 'process': 'cmd.exe', 'title': 'x', 'is_genesis': False}]
        with mock.patch.object(server, 'genesis_console_bridge', stub), \
                mock.patch.object(genesis_console, 'list_consoles',
                                  return_value=consoles) as listing:
            result = server.genesis_console_capture_status()
        listing.assert_called_once_with()
        self.assertEqual(set(result), {'ok', 'direct', 'bridge', 'recommended_mode', 'next_step'})
        self.assertIs(result['ok'], True)
        self.assertEqual(result['recommended_mode'], 'bridge')  # unknown direct + log exists
        self.assertEqual(result['direct']['state'], 'unknown')
        self.assertIsNone(result['direct']['possible'])
        self.assertEqual(result['direct']['console_count'], 2)
        self.assertEqual(result['direct']['genesis_consoles'], consoles[:1])
        self.assertTrue(result['bridge']['exists'])
        self.assertEqual(result['bridge']['last_seq'], 9)
        self.assertEqual(result['bridge']['stop_path'], stub.DEFAULT_LOG_PATH + '.stop')
        self.assertEqual(result['bridge']['start_command'], stub.start_command.return_value)
        self.assertIn('start_console_tailer.cmd', result['next_step'])
        stub.attach_or_bridge.assert_not_called()
        stub.read_log.assert_not_called()
        stub.serve.assert_not_called()

    def test_capture_status_never_attaches_a_console_or_spawns_a_child(self):
        attaches, spawns = genesis_console._ATTACH_CALLS, genesis_console._CHILD_SPAWNS
        stub = _bridge_stub()
        with mock.patch.object(server, 'genesis_console_bridge', stub), \
                mock.patch.object(genesis_console, 'list_consoles', return_value=[]):
            server.genesis_console_capture_status()
        self.assertEqual(genesis_console._ATTACH_CALLS, attaches)
        self.assertEqual(genesis_console._CHILD_SPAWNS, spawns)

    def test_capture_status_reports_a_blocked_direct_read_after_auto(self):
        stub = _bridge_stub()
        stub.attach_or_bridge.return_value = {
            'ok': True, 'mode': 'bridge',
            'direct_error': 'AttachConsole(15852) failed (WinError 5)', 'records': [],
            'count': 0, 'last_seq': 1}
        with mock.patch.object(server, 'genesis_console_bridge', stub), \
                mock.patch.object(genesis_console, 'list_consoles', return_value=[]):
            server.read_genesis_console_auto(pid=15852)
            result = server.genesis_console_capture_status()
        self.assertEqual(result['direct']['state'], 'blocked')
        self.assertIs(result['direct']['possible'], False)
        self.assertEqual(result['direct']['last_error'],
                         'AttachConsole(15852) failed (WinError 5)')
        self.assertEqual(result['recommended_mode'], 'bridge')
        self.assertIn('read_genesis_console_auto', result['next_step'])

    def test_capture_status_recommends_direct_after_a_direct_success(self):
        stub = _bridge_stub()
        stub.probe_log.return_value = {'ok': False, 'exists': False,
                                       'log_path': stub.DEFAULT_LOG_PATH}
        stub.attach_or_bridge.return_value = {'ok': True, 'mode': 'direct',
                                              'direct_error': None,
                                              'records': [{'command': 'disp_on'}]}
        with mock.patch.object(server, 'genesis_console_bridge', stub), \
                mock.patch.object(genesis_console, 'list_consoles', return_value=[]):
            server.read_genesis_console_auto(pid=15852)
            result = server.genesis_console_capture_status()
        self.assertEqual(result['direct']['state'], 'ok')
        self.assertIs(result['direct']['possible'], True)
        self.assertEqual(result['recommended_mode'], 'direct')
        self.assertIn('read_genesis_console_auto', result['next_step'])

    def test_capture_status_keeps_direct_possible_after_a_non_integrity_failure(self):
        stub = _bridge_stub()
        stub.attach_or_bridge.return_value = {
            'ok': False, 'mode': 'direct',
            'direct_error': 'no running process with pid 999', 'records': []}
        with mock.patch.object(server, 'genesis_console_bridge', stub), \
                mock.patch.object(genesis_console, 'list_consoles', return_value=[]):
            server.read_genesis_console_auto(pid=999)
            result = server.genesis_console_capture_status()
        self.assertEqual(result['direct']['state'], 'failed')
        self.assertIs(result['direct']['possible'], True)
        self.assertEqual(result['recommended_mode'], 'direct')
        self.assertEqual(result['direct']['last_error'], 'no running process with pid 999')

    def test_capture_status_stays_structured_when_the_probe_raises(self):
        stub = _bridge_stub()
        stub.probe_log.side_effect = OSError('probe denied')
        with mock.patch.object(server, 'genesis_console_bridge', stub), \
                mock.patch.object(genesis_console, 'list_consoles', return_value=[]):
            result = server.genesis_console_capture_status()
        self.assertIs(result['bridge']['exists'], False)
        self.assertIn('OSError: probe denied', result['bridge']['error'])
        self.assertEqual(result['recommended_mode'], 'direct')

    def test_capture_status_reports_an_unimportable_console_layer(self):
        stub = _bridge_stub()
        stub.probe_log.return_value = {'ok': False, 'exists': False,
                                       'log_path': stub.DEFAULT_LOG_PATH}
        with mock.patch.object(server, 'genesis_console_bridge', stub), \
                mock.patch.object(genesis_console, 'list_consoles',
                                  side_effect=ImportError('console layer unavailable')):
            result = server.genesis_console_capture_status()
        self.assertIs(result['direct']['imported'], False)
        self.assertIs(result['direct']['possible'], False)
        self.assertEqual(result['recommended_mode'], 'bridge')
        self.assertIn('start_console_tailer.cmd', result['next_step'])
        self.assertIs(result['ok'], False)

    def test_bridge_tools_do_not_wait_for_the_genesis_operation_lock(self):
        stub = _bridge_stub()
        held = threading.Event()
        release = threading.Event()

        def hold_genesis_lock():
            with server._genesis_lock:
                held.set()
                release.wait(5.0)

        worker = threading.Thread(target=hold_genesis_lock, daemon=True)
        worker.start()
        try:
            self.assertTrue(held.wait(2.0))
            with mock.patch.object(server, 'genesis_console_bridge', stub), \
                    mock.patch.object(genesis_console, 'list_consoles', return_value=[]):
                started = time.monotonic()
                auto = server.read_genesis_console_auto()
                status = server.genesis_console_capture_status()
                read = server.read_genesis_console_bridge()
                elapsed = time.monotonic() - started
        finally:
            release.set()
            worker.join(2.0)
        self.assertIs(auto['ok'], True)
        self.assertEqual(status['recommended_mode'], 'direct')
        self.assertIs(read['ok'], True)
        self.assertLess(elapsed, 1.0)


class ConsoleBridgeReadPolicyTest(unittest.TestCase):
    """The bridge reader's allowlist is surfaced by the server's log_path check."""

    OUTSIDE = os.path.abspath(os.path.join(os.sep, 'no-such-dir',
                                           'not-a-bridge-log.jsonl'))

    def _real_bridge(self):
        import genesis_console_bridge as real_bridge
        return real_bridge

    def test_the_default_log_path_is_allowed(self):
        real_bridge = self._real_bridge()
        with mock.patch.object(server, 'genesis_console_bridge', real_bridge):
            values = server._validate_console_args(log_path=real_bridge.DEFAULT_LOG_PATH)
        self.assertEqual(values['log_path'], real_bridge.DEFAULT_LOG_PATH)

    def test_every_bridge_tool_rejects_a_path_outside_the_allowed_roots(self):
        enclosed = os.path.join(REPO_DIR, 'workspace', 'reports')
        env = {'TEMP': enclosed, 'TMP': enclosed,
               'GENESIS_MCP_CONSOLE_LOG_DIR': ''}
        real_bridge = self._real_bridge()
        with mock.patch.dict(os.environ, env), \
                mock.patch.object(server, 'genesis_console_bridge', real_bridge):
            for function in (server.read_genesis_console_bridge,
                             server.genesis_console_capture_status,
                             server.read_genesis_console_auto):
                with self.subTest(tool=function.__name__):
                    with self.assertRaisesRegex(ValueError,
                                                'GENESIS_MCP_CONSOLE_LOG_DIR'):
                        function(log_path=self.OUTSIDE)


class CommandHistoryTest(unittest.TestCase):
    def setUp(self):
        self._saved = list(server._command_history)
        server._command_history.clear()

    def tearDown(self):
        server._command_history.clear()
        server._command_history.extend(self._saved)

    def test_returns_the_newest_entries_oldest_first_as_a_list(self):
        entries = [{'channel': 'COM', 'command': 'command_%d' % index, 'status': index,
                    'success': index == 0} for index in range(4)]
        for entry in entries:
            server._command_history.append(entry)
        result = server.get_genesis_command_history(limit=2)
        self.assertIsInstance(result, list)
        self.assertEqual(result, entries[-2:])
        self.assertEqual(server.get_genesis_command_history(limit=200), entries)
        self.assertEqual(server.get_genesis_command_history(), entries)

    def test_returns_an_empty_list_before_any_command(self):
        self.assertEqual(server.get_genesis_command_history(limit=1), [])

    def test_run_genesis_info_appends_an_info_entry_without_changing_its_result(self):
        lines = ["set gJOBS_LIST = (job_a job_b)"]
        with mock.patch.object(server, '_info_with_transport_fallback',
                               return_value=(None, lines, 'gateway')) as fallback:
            result = server.run_genesis_info('-t root -d JOBS_LIST')
        fallback.assert_called_once_with('-t root -d JOBS_LIST', 'mm')
        self.assertEqual(result['data'], {'gJOBS_LIST': ['job_a', 'job_b']})
        entry = server._command_history[-1]
        self.assertEqual(entry['channel'], 'INFO')
        self.assertEqual(entry['transport'], 'gateway')
        self.assertEqual(entry['command'], '-t root -d JOBS_LIST')
        for key in ('success', 'status', 'error', 'error_description',
                    'error_catalog_error', 'readans', 'comans'):
            self.assertIn(key, entry)

    def test_does_not_wait_for_the_genesis_operation_lock(self):
        server._command_history.append({'channel': 'COM', 'command': 'probe'})
        held = threading.Event()
        release = threading.Event()

        def hold_genesis_lock():
            with server._genesis_lock:
                held.set()
                release.wait(5.0)

        worker = threading.Thread(target=hold_genesis_lock, daemon=True)
        worker.start()
        try:
            self.assertTrue(held.wait(2.0))
            started = time.monotonic()
            result = server.get_genesis_command_history(limit=1)
            elapsed = time.monotonic() - started
        finally:
            release.set()
            worker.join(2.0)
        self.assertEqual(result, [{'channel': 'COM', 'command': 'probe'}])
        self.assertLess(elapsed, 1.0)

    def test_console_tools_do_not_wait_for_the_genesis_operation_lock(self):
        held = threading.Event()
        release = threading.Event()

        def hold_genesis_lock():
            with server._genesis_lock:
                held.set()
                release.wait(5.0)

        worker = threading.Thread(target=hold_genesis_lock, daemon=True)
        worker.start()
        try:
            self.assertTrue(held.wait(2.0))
            with mock.patch.object(genesis_console, 'monitor_status',
                                   return_value={'ok': True, 'running': False}):
                started = time.monotonic()
                result = server.genesis_console_monitor_status()
                elapsed = time.monotonic() - started
        finally:
            release.set()
            worker.join(2.0)
        self.assertIs(result['ok'], True)
        self.assertLess(elapsed, 1.0)


class ShutdownTest(unittest.TestCase):
    def test_shutdown_stops_the_console_monitor_before_disconnecting_genesis(self):
        calls = []

        def stop_monitor():
            calls.append('console')
            return {'ok': True, 'running': False}

        def disconnect_genesis():
            calls.append('genesis')
            return {'status': 'disconnected'}

        with mock.patch.object(genesis_console, 'stop_monitor', side_effect=stop_monitor), \
                mock.patch.object(server, 'disconnect_genesis', side_effect=disconnect_genesis):
            server._shutdown_genesis()
        self.assertEqual(calls, ['console', 'genesis'])

    def test_shutdown_is_safe_to_run_twice(self):
        with mock.patch.object(genesis_console, 'stop_monitor',
                               return_value={'ok': True, 'running': False}) as stop_monitor, \
                mock.patch.object(server, 'disconnect_genesis',
                                  return_value={'status': 'already_disconnected'}):
            server._shutdown_genesis()
            server._shutdown_genesis()
        self.assertEqual(stop_monitor.call_count, 2)


class HintTest(unittest.TestCase):
    def test_tool_docstrings_state_the_low_integrity_hint_and_ok_semantics(self):
        read_doc = ' '.join(server.read_genesis_console.__doc__.split())
        self.assertIn('``ok`` is always None', read_doc)
        self.assertIn('NOT a Genesis return code', read_doc)
        self.assertIn('High-integrity interpreter', read_doc)
        self.assertIn('C:\\Python\\Python38\\python.exe', read_doc)
        self.assertIn('venv outside the Low-labeled tree', read_doc)
        start_doc = ' '.join(server.start_genesis_console_monitor.__doc__.split())
        self.assertIn('High-integrity interpreter', start_doc)

    def test_integrity_hint_text(self):
        self.assertEqual(
            server._CONSOLE_INTEGRITY_HINT,
            'Live console reads require a High-integrity process: run the MCP server from a '
            'High-integrity interpreter (e.g. C:\\Python\\Python38\\python.exe) or a venv '
            'outside the Low-labeled tree for live console reads.')

    def test_command_history_docstring_names_the_appending_tools(self):
        doc = server.get_genesis_command_history.__doc__
        self.assertIn('run_genesis_com', doc)
        self.assertIn('run_genesis_aux', doc)
        self.assertIn('run_genesis_info', doc)
        self.assertIn('no ``_genesis_lock``', doc)

    def test_bridge_docstrings_state_both_modes_and_the_console_caveat(self):
        for name in BRIDGE_TOOLS:
            with self.subTest(tool=name):
                doc = ' '.join(getattr(server, name).__doc__.split())
                self.assertIn('start_console_tailer.cmd', doc)
                self.assertIn('elevated shell', doc)
                self.assertIn('High-integrity server interpreter', doc)
                self.assertIn('not proof of data effects', doc)


if __name__ == '__main__':
    unittest.main()
