import threading
import unittest
from unittest.mock import Mock, patch

import server


class DemandLifecycleTests(unittest.TestCase):
    """Offline mocks for requirement-scoped connection behavior."""

    def test_discovery_connects_when_exactly_one_instance_is_found(self):
        instance = {'pid': 42, 'job': 'job_a', 'step': 'orig'}
        connection = {'status': 'connected', 'transport': 'gateway', 'pid': 42}
        with patch.object(server.genesis_setup, 'list_running_instances', return_value=[instance]), \
             patch.object(server, '_root', None), \
             patch.object(server, 'select_genesis_instance', return_value=connection) as select:
            result = server.discover_genesis_instances()
        select.assert_called_once_with(42, transport='gateway')
        self.assertEqual(result['status'], 'connected')
        self.assertTrue(result['connected'])
        self.assertEqual(result['instance'], instance)

    def test_discovery_returns_candidates_without_connecting_when_multiple_found(self):
        instances = [{'pid': 42, 'job': 'job_a', 'step': 'orig'}, {'pid': 43, 'job': 'job_b', 'step': 'edit'}]
        with patch.object(server.genesis_setup, 'list_running_instances', return_value=instances), \
             patch.object(server, '_root', None), patch.object(server, 'select_genesis_instance') as select:
            result = server.discover_genesis_instances()
        self.assertEqual(result['status'], 'selection_required')
        self.assertFalse(result['connected'])
        self.assertEqual(result['candidates'], instances)
        select.assert_not_called()

    def test_discovery_does_not_switch_existing_connection(self):
        instance = {'pid': 43, 'job': 'job_b', 'step': 'edit'}
        root = Mock()
        root.pid = 42
        with patch.object(server.genesis_setup, 'list_running_instances', return_value=[instance]), \
             patch.object(server, '_root', root), patch.object(server, 'select_genesis_instance') as select:
            result = server.discover_genesis_instances()
        self.assertEqual(result['status'], 'selection_required')
        self.assertFalse(result['connected'])
        self.assertEqual(result['candidates'], [instance])
        select.assert_not_called()

    def test_connection_status_is_nonblocking_while_operation_lock_is_held(self):
        root = Mock()
        root.mode.name = 'GATEWAY'
        root.pid = 42
        root.gateway_open = True
        with patch.object(server, '_root', root), patch.object(server, '_session_quarantined', False):
            server._genesis_lock.acquire()
            try:
                result = server.get_genesis_connection_status()
            finally:
                server._genesis_lock.release()
        self.assertTrue(result['connected'])
        self.assertEqual(result['pid'], 42)

    def test_cleanup_failure_quarantines_then_disconnect_retry_succeeds(self):
        root = Mock()
        root._CLEANUP_CLASS.side_effect = [TimeoutError('worker join timeout'), None]
        with patch.object(server, '_root', root), patch.object(server, '_session_quarantined', False):
            with self.assertRaisesRegex(TimeoutError, 'join timeout'):
                server.disconnect_genesis()
            self.assertTrue(server._session_quarantined)
            with self.assertRaisesRegex(RuntimeError, 'cleanup is unverified'):
                server._get_root()
            self.assertEqual(server.disconnect_genesis(), {'status': 'disconnected'})
            self.assertEqual(server.disconnect_genesis(), {'status': 'already_disconnected'})
        self.assertEqual(root._CLEANUP_CLASS.call_count, 2)

    def test_gateway_selection_creates_gateway_transport_and_second_selection_cleans_prior(self):
        from GenesisInterface.GenesisEnum import GenesisMode
        gateway = Mock()
        gateway.set_pid.return_value = None
        gateway.mode = GenesisMode.GATEWAY
        with patch.object(server, '_require_visible_genesis'), patch.object(server.genesis_setup, 'load_config', return_value={'version': '10'}), \
             patch.object(server.genesis_setup, 'apply_config'), patch.object(server, '_verify_genesis_pid', return_value={'pid': 42}), \
             patch('GenesisInterface.GenesisClasses.Root', return_value=gateway) as factory, patch.object(server, '_root', None), \
             patch.object(server, '_session_quarantined', False):
            result = server.select_genesis_instance(42, 'gateway')
            self.assertEqual(result['transport'], 'gateway')
            self.assertIs(server._root, gateway)
        factory.assert_called_once_with(GenesisMode.GATEWAY)

    def test_timed_out_gateway_info_is_not_hidden_by_socket_fallback(self):
        from GenesisInterface.GenesisEnum import GenesisMode
        gateway = Mock()
        gateway.mode = GenesisMode.GATEWAY
        gateway.pid = 42
        gateway.gateway_open = True
        gateway.INFO.side_effect = TimeoutError('Gateway response timed out')
        with patch.object(server, '_get_root', return_value=gateway), patch.object(server, '_switch_to_socket_locked') as start:
            with self.assertRaises(server.GatewayTransportError):
                server._info_with_transport_fallback('-t root -d X', '')
            start.assert_not_called()

    def test_script_command_and_readback_share_gateway_root_and_produce_stage_report(self):
        import tempfile
        from pathlib import Path
        from script_workspace import ScriptWorkspace

        with tempfile.TemporaryDirectory() as directory:
            workspace = ScriptWorkspace(Path(directory))
            draft = workspace.write_draft('scripts/draft/lifecycle.py', 'print("ok")')
            root = Mock()
            root.mode.name = 'gateway'
            root.gateway_open = True
            root.current_job = 'job'
            root.current_step = 'orig'
            root.INFO.return_value = ['set result = observed']
            with patch.object(server, '_script_workspace', workspace), patch.object(server, '_get_root', return_value=root) as get_root, \
                 patch.object(server, '_execute_genesis_command', return_value={'success': True, 'status': 0}) as execute:
                result = server.run_genesis_script('scripts/draft/lifecycle.py', manual_confirmation=True,
                    expected_sha256=draft['sha256'], readback_info_args='-t root -d RESULT')
            self.assertEqual(result['result']['status'], 0)
            self.assertEqual(result['readback']['status'], 'collected')
            self.assertEqual(result['readback']['data']['result'], 'observed')
            get_root.assert_called_once()
            execute.assert_called_once()
            root.INFO.assert_called_once_with('-t root -d RESULT', unit='')

    def test_worker_operation_lock_serializes_genesis_work(self):
        entered = threading.Event()
        release = threading.Event()
        order = []
        def first():
            with server._genesis_lock:
                order.append('first-start')
                entered.set()
                release.wait(1)
                order.append('first-end')
        def second():
            entered.wait(1)
            with server._genesis_lock:
                order.append('second')
        with patch.object(server, '_genesis_lock', threading.RLock()):
            a = threading.Thread(target=first)
            b = threading.Thread(target=second)
            a.start(); b.start()
            entered.wait(1)
            release.set()
            a.join(1); b.join(1)
        self.assertEqual(order, ['first-start', 'first-end', 'second'])


if __name__ == '__main__':
    unittest.main()
