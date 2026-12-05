"""Offline tests for PID persistence and the ``write_bound_feature_plan`` gate.

Defect 1: ``write_bound_feature_plan`` compares the requested PID with the
persisted configuration PID, but nothing used to call
``genesis_setup.save_pid``.  These tests prove that ``configure_genesis`` and
``select_genesis_instance`` persist it and that the mismatch error names the
remedy.

Nothing here connects to Genesis, opens a Gateway/Socket, reads OCR, executes a
feature command or touches the user's real configuration file: every Genesis
boundary is monkeypatched and the integration case writes to a temporary
``GENESIS_MCP_CONFIG`` file.
"""
from __future__ import annotations

import hashlib
import os
import shutil
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest import mock

REPO_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO_DIR not in sys.path:
    sys.path.insert(0, REPO_DIR)

import genesis_setup  # noqa: E402
import server  # noqa: E402

PID = 4242
FEATURE = {'kind': 'line', 'start': [0, 0], 'end': [1, 1], 'symbol': 'r100'}
JOB = 'job'
STEP = 'step'
LAYERS = ['top']
SAVED_CONFIG = {'installation_path': REPO_DIR, 'version': '10.05'}


class FakeRoot:
    """Stand-in for the bundled Genesis ``Root``; records no live command."""

    mode = SimpleNamespace(name='gateway')
    gateway_open = True

    def __init__(self, mode):
        self.mode_arg = mode
        self.pid = None
        self.target_job = None

    def set_pid(self, pid):
        self.pid = pid


def _reviewed_digest(pid=PID, feature=None):
    manifest = server._build_feature_manifest(pid, JOB, STEP, LAYERS, [feature or FEATURE])
    return hashlib.sha256(server._canonical_feature_manifest(manifest)).hexdigest()


class ConfigurePidPersistenceTests(unittest.TestCase):
    def _configure(self, save_pid, pid=PID):
        with mock.patch.object(genesis_setup, 'verify_get_exe_pid',
                               return_value={'source': 'fake get.exe'}) as verify, \
                mock.patch.object(genesis_setup, 'save_config',
                                  return_value=os.path.join(REPO_DIR, 'config.json')) as save_config, \
                mock.patch.object(genesis_setup, 'apply_config') as apply_config, \
                mock.patch.object(genesis_setup, 'save_pid', save_pid), \
                mock.patch.object(genesis_setup, 'check_python_environment',
                                  return_value={'ready': True}), \
                mock.patch.object(genesis_setup, 'discover_instances_from_windows',
                                  return_value=[]), \
                mock.patch.object(genesis_setup, 'list_running_instances',
                                  return_value=[]), \
                mock.patch.object(server, '_root', None):
            result = server.configure_genesis(REPO_DIR, '10.05', pid=pid)
        return result, verify, save_config, apply_config

    def test_configure_genesis_persists_the_verified_pid(self):
        save_pid = mock.Mock()
        result, verify, save_config, _apply_config = self._configure(save_pid)
        verify.assert_called_once_with(PID)
        save_config.assert_called_once_with(REPO_DIR, '10.05')
        save_pid.assert_called_once_with(PID)
        self.assertEqual(result['status'], 'configured')
        self.assertIs(result['pid_saved'], True)
        self.assertNotIn('pid_save_error', result)

    def test_configure_genesis_without_pid_does_not_persist_anything(self):
        save_pid = mock.Mock()
        result, verify, _save_config, _apply_config = self._configure(save_pid, pid=None)
        verify.assert_not_called()
        save_pid.assert_not_called()
        self.assertNotIn('pid_saved', result)

    def test_a_failed_pid_write_does_not_discard_the_saved_installation(self):
        save_pid = mock.Mock(side_effect=OSError('profile is read-only'))
        result, _verify, _save_config, _apply_config = self._configure(save_pid)
        self.assertEqual(result['status'], 'configured')
        self.assertIs(result['pid_saved'], False)
        self.assertIn('read-only', result['pid_save_error'])


class SelectPidPersistenceTests(unittest.TestCase):
    def setUp(self):
        self._saved_transport_state = server._gateway_transport_state

    def tearDown(self):
        server._gateway_transport_state = self._saved_transport_state

    def _select(self, save_pid, config):
        roots = []

        def root_factory(mode):
            roots.append(FakeRoot(mode))
            return roots[-1]

        with mock.patch.object(genesis_setup, 'load_config', return_value=dict(config)), \
                mock.patch.object(genesis_setup, 'apply_config'), \
                mock.patch.object(genesis_setup, 'save_pid', save_pid), \
                mock.patch.object(server, '_require_visible_genesis',
                                  return_value={'visible': True}), \
                mock.patch.object(server, '_verify_genesis_pid',
                                  return_value={'pid': PID, 'source': 'fake'}), \
                mock.patch.object(server, '_root', None), \
                mock.patch('GenesisInterface.GenesisClasses.Root', root_factory):
            result = server.select_genesis_instance(PID)
        return result, roots

    def test_select_genesis_instance_persists_the_connected_pid(self):
        save_pid = mock.Mock()
        result, roots = self._select(save_pid, SAVED_CONFIG)
        self.assertEqual(result['status'], 'connected')
        self.assertEqual(result['transport'], 'gateway')
        self.assertEqual([root.pid for root in roots], [PID])
        save_pid.assert_called_once_with(PID)
        self.assertIs(result['pid_saved'], True)

    def test_select_genesis_instance_updates_a_different_saved_pid(self):
        save_pid = mock.Mock()
        result, _roots = self._select(save_pid, dict(SAVED_CONFIG, pid='1111'))
        self.assertEqual(result['status'], 'connected')
        save_pid.assert_called_once_with(PID)

    def test_a_failed_pid_write_keeps_the_connection_usable(self):
        save_pid = mock.Mock(side_effect=RuntimeError('configuration file is locked'))
        result, _roots = self._select(save_pid, SAVED_CONFIG)
        self.assertEqual(result['status'], 'connected')
        self.assertIs(result['pid_saved'], False)
        self.assertIn('locked', result['pid_save_error'])


class AlreadyConnectedPidPersistenceTests(unittest.TestCase):
    """The discovery tool's success branches must also persist the PID."""

    def test_window_evidence_already_connected_persists_pid(self):
        attached = FakeRoot(None)
        attached.pid = PID
        candidates = [{'pid': PID, 'installation_path': REPO_DIR, 'version': '10.05'}]
        with mock.patch.object(server, '_root', attached), \
                mock.patch.object(genesis_setup, 'discover_instances_from_windows',
                                  return_value=candidates), \
                mock.patch.object(genesis_setup, 'save_pid') as save_pid:
            result = server.discover_genesis_instances()
        self.assertEqual(result['status'], 'already_connected')
        save_pid.assert_called_once_with(PID)
        self.assertIs(result['pid_saved'], True)

    def test_process_discovery_already_connected_persists_pid(self):
        attached = FakeRoot(None)
        attached.pid = PID
        instances = [{'pid': PID, 'job': '', 'step': '', 'source': 'fake',
                      'installation_path': REPO_DIR, 'version': '10.05'}]
        with mock.patch.object(server, '_root', attached), \
                mock.patch.object(genesis_setup, 'discover_instances_from_windows',
                                  return_value=[]), \
                mock.patch.object(genesis_setup, 'list_running_instances',
                                  return_value=instances), \
                mock.patch.object(genesis_setup, 'load_config',
                                  return_value=dict(SAVED_CONFIG)), \
                mock.patch.object(genesis_setup, 'save_pid') as save_pid:
            result = server.discover_genesis_instances()
        self.assertEqual(result['status'], 'already_connected')
        save_pid.assert_called_once_with(PID)


class WriteGatePidTests(unittest.TestCase):
    def _write(self, config, reviewed_sha256=None, get_root=None):
        digest = reviewed_sha256 if reviewed_sha256 is not None else _reviewed_digest()
        root = get_root or mock.Mock(side_effect=RuntimeError('stub root reached'))
        with mock.patch.object(genesis_setup, 'apply_config', return_value=config), \
                mock.patch.object(server, '_get_root', root):
            server.write_bound_feature_plan(PID, JOB, STEP, LAYERS, [FEATURE], digest, True)
        return root

    def test_pid_mismatch_error_names_both_remedies(self):
        root = mock.Mock(side_effect=RuntimeError('stub root reached'))
        with self.assertRaises(RuntimeError) as caught:
            self._write(dict(SAVED_CONFIG), get_root=root)
        message = str(caught.exception)
        self.assertIn('write PID does not match the selected Genesis session', message)
        self.assertIn('configure_genesis(installation_path, version, pid=%d)' % PID, message)
        self.assertIn('select_genesis_instance(%d)' % PID, message)
        self.assertIs(type(caught.exception), RuntimeError)
        self.assertNotIsInstance(caught.exception, ValueError)
        root.assert_not_called()

    def test_the_mismatch_is_detected_before_any_genesis_call(self):
        root = mock.Mock(side_effect=RuntimeError('stub root reached'))
        with self.assertRaisesRegex(RuntimeError, 'write PID does not match'):
            self._write(dict(SAVED_CONFIG), get_root=root)
        root.assert_not_called()

    def test_a_matching_persisted_pid_passes_the_gate(self):
        with self.assertRaisesRegex(RuntimeError, 'stub root reached'):
            self._write(dict(SAVED_CONFIG, pid=str(PID)))

    def test_legacy_config_without_pid_still_fails_the_gate(self):
        with self.assertRaises(RuntimeError) as caught:
            self._write({'installation_path': REPO_DIR, 'version': '10.05'})
        self.assertIn('configure_genesis', str(caught.exception))


class ConfiguredPidIntegrationTests(unittest.TestCase):
    """Real ``save_pid``/``load_config`` round trip against a temp config file."""

    def setUp(self):
        self._tmp = tempfile.mkdtemp(prefix='genesis-mcp-write-gate-')
        self._home = os.path.join(self._tmp, 'e105')
        os.makedirs(os.path.join(self._home, 'misc'))
        with open(os.path.join(self._home, 'misc', 'gateway.exe'), 'wb'):
            pass
        self._config = os.path.join(self._tmp, 'config.json')
        self._saved_env = {key: os.environ.get(key)
                           for key in ('GENESIS_HOME', 'GENESIS_VERSION')}

    def tearDown(self):
        for key, value in self._saved_env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        shutil.rmtree(self._tmp, ignore_errors=True)

    def test_configure_persists_pid_and_the_write_gate_accepts_it(self):
        with mock.patch.dict(os.environ, {'GENESIS_MCP_CONFIG': self._config}), \
                mock.patch.object(genesis_setup, 'verify_get_exe_pid',
                                  return_value={'source': 'fake get.exe'}), \
                mock.patch.object(server, '_root', None):
            result = server.configure_genesis(self._home, '10.05', pid=PID)
            self.assertIs(result['pid_saved'], True)
            self.assertEqual(genesis_setup.load_config()['pid'], str(PID))
            resolved = genesis_setup.apply_config()
            self.assertEqual(str(resolved.get('pid')), str(PID))
            with mock.patch.object(server, '_get_root',
                                   side_effect=RuntimeError('stub root reached')):
                with self.assertRaisesRegex(RuntimeError, 'stub root reached'):
                    server.write_bound_feature_plan(PID, JOB, STEP, LAYERS, [FEATURE],
                                                    _reviewed_digest(), True)


if __name__ == '__main__':
    unittest.main()
