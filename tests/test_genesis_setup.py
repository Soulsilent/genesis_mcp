import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
import ctypes

import genesis_setup
from GenesisAddress import get_address


class GenesisSetupTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.previous_appdata = os.environ.get("APPDATA")
        os.environ["APPDATA"] = self.temp_dir.name
        self.home = Path(self.temp_dir.name) / "genesis-install"
        gateway = self.home / "misc" / "gateway.exe"
        gateway.parent.mkdir(parents=True)
        gateway.touch()

    def tearDown(self):
        if self.previous_appdata is None:
            os.environ.pop("APPDATA", None)
        else:
            os.environ["APPDATA"] = self.previous_appdata
        self.temp_dir.cleanup()

    def test_discover_installation_infers_e105_as_10_05(self):
        parent = Path(self.temp_dir.name) / 'scan-root'
        home = parent / 'e105'
        gateway = home / 'misc' / 'gateway.exe'
        gateway.parent.mkdir(parents=True)
        gateway.touch()
        result = genesis_setup.discover_installations([parent])
        self.assertEqual(result, [{'installation_path': str(home.resolve()), 'version': '10.05'}])

    def test_version_from_installation_path(self):
        self.assertEqual(genesis_setup._version_from_installation_path(r'C:\genesis\e105'), '10.05')
        self.assertEqual(genesis_setup._version_from_installation_path(r'C:\genesis\e105b2'), '10.05b2')
        self.assertIsNone(genesis_setup._version_from_installation_path(r'C:\vendor\release'))

    def test_running_instance_uses_executable_path_version_not_saved_version(self):
        import psutil
        process = Mock()
        process.info = {'pid': 1234, 'name': 'get.exe', 'exe': r'C:\genesis\e105\get\get.exe'}
        kernel = Mock()
        kernel.OpenProcess.return_value = 1
        kernel.ReadProcessMemory.return_value = False
        with patch.object(genesis_setup, 'apply_config', return_value={'version': '9.00a2', 'installation_path': r'C:\old\e900a2'}), \
             patch.object(psutil, 'process_iter', return_value=[process]), \
             patch('genesis_setup.ctypes.WinDLL', return_value=kernel):
            result = genesis_setup.list_running_instances()
        self.assertEqual(result[0]['version'], '10.05')
        self.assertEqual(result[0]['installation_path'], str(Path(r'C:\genesis\e105').resolve()))
        self.assertEqual(result[0]['source'], 'process executable path')

    def test_discover_installation_reports_unsupported_version(self):
        parent = Path(self.temp_dir.name) / 'scan-root'
        home = parent / 'e999'
        gateway = home / 'misc' / 'gateway.exe'
        gateway.parent.mkdir(parents=True)
        gateway.touch()
        result = genesis_setup.discover_installations([parent])
        self.assertEqual(result[0]['version'], '99.99')
        self.assertIn('not supported', result[0]['warning'])

        import psutil
        process = Mock()
        process.info = {'pid': 1234, 'name': 'get.exe'}
        kernel = Mock()
        kernel.OpenProcess.return_value = 1
        kernel.ReadProcessMemory.return_value = False
        with patch.object(genesis_setup, 'apply_config', return_value={'version': '10.05', 'installation_path': str(self.home)}), \
             patch.object(psutil, 'process_iter', return_value=[process]), \
             patch('genesis_setup.ctypes.WinDLL', return_value=kernel):
            result = genesis_setup.list_running_instances()
        self.assertEqual(result[0]['pid'], 1234)
        self.assertIn('empty or unreadable', result[0]['warning'])
        kernel.CloseHandle.assert_called_once_with(1)

    def test_load_config_rejects_invalid_field_types_and_pid(self):
        path = genesis_setup._config_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        invalid = [
            {'installation_path': [], 'version': '10.05'},
            {'installation_path': 'C:/genesis', 'version': '10.05', 'extra': 'value'},
            {'installation_path': 'C:/genesis', 'version': '10.05', 'pid': '0'},
            {'installation_path': 'C:/genesis', 'version': '10.05', 'pid': '1.5'},
        ]
        import json
        for entry in invalid:
            with self.subTest(entry=entry):
                path.write_text(json.dumps(entry), encoding='utf-8')
                with self.assertRaisesRegex(RuntimeError, 'Invalid Genesis MCP configuration'):
                    genesis_setup.load_config()

    def test_setup_persists_user_path_and_supported_version(self):
        config_path = genesis_setup.save_config(str(self.home), "10.05")

        self.assertTrue(config_path.is_file())
        self.assertEqual(
            genesis_setup.load_config(),
            {"installation_path": str(self.home.resolve()), "version": "10.05"},
        )

    def test_inspect_context_rejects_pid_identity_change(self):
        fake = Mock()
        fake.create_time.side_effect = [1.0, 2.0]
        fake.name.return_value = 'get.exe'
        with patch.object(genesis_setup, 'list_running_instances', return_value=[{'pid': 12, 'job': '123', 'step': 'orig'}]):
            with self.assertRaisesRegex(ValueError, 'changed identity'):
                genesis_setup.inspect_instance_context(12, process_factory=lambda pid: fake,
                                                        instances_factory=lambda: [{'pid': 12, 'job': '123', 'step': 'orig'}])

    def test_apply_empty_config_does_not_load_disk(self):
        with patch.object(genesis_setup, 'load_config') as load:
            self.assertEqual(genesis_setup.apply_config({}), {})
            load.assert_not_called()

    def test_save_pid_is_atomic_and_validated(self):
        path = genesis_setup.save_config(str(self.home), '10.05')
        previous = path.read_text(encoding='utf-8')
        with patch('genesis_setup.os.replace', side_effect=OSError('replace failed')):
            with self.assertRaisesRegex(OSError, 'replace failed'):
                genesis_setup.save_pid(123)
        self.assertEqual(path.read_text(encoding='utf-8'), previous)
        self.assertEqual(list(path.parent.glob('config-*.tmp')), [])
        with self.assertRaises(ValueError):
            genesis_setup.save_pid(True)
        genesis_setup.save_pid(123)
        self.assertEqual(genesis_setup.load_config()['pid'], '123')

    def test_conflicting_address_version_rejected(self):
        with self.assertRaisesRegex(ValueError, 'conflicting memory addresses'):
            genesis_setup.save_config(str(self.home), '2.07b2')

    def test_setup_rejects_unknown_version(self):
        with self.assertRaisesRegex(ValueError, "Supported versions"):
            genesis_setup.save_config(str(self.home), "99.99")

    def test_setup_rejects_missing_gateway_at_user_path(self):
        (self.home / "misc" / "gateway.exe").unlink()
        with self.assertRaisesRegex(FileNotFoundError, "Gateway"):
            genesis_setup.save_config(str(self.home), "10.05")

    def test_memory_read_requires_terminated_valid_bytes(self):
        def kernel_for(raw, success=True, count=None):
            def read(handle, address, buffer, size, read_count):
                ctypes.memmove(buffer, raw, len(raw))
                ctypes.cast(read_count, ctypes.POINTER(ctypes.c_size_t))[0] = len(raw) if count is None else count
                return success
            return Mock(ReadProcessMemory=read)
        self.assertEqual(genesis_setup._read_process_text(kernel_for(b'job\0'), 1, 100), 'job')
        self.assertEqual(genesis_setup._read_process_text(kernel_for(b'job'), 1, 100), '')
        self.assertEqual(genesis_setup._read_process_text(kernel_for(b'\xff\0'), 1, 100), '')
        self.assertEqual(genesis_setup._read_process_text(kernel_for(b'job\0', success=False), 1, 100), '')
        self.assertEqual(genesis_setup._read_process_text(kernel_for(b'job\0', count=3), 1, 100), '')

    def test_compare_instance_context(self):
        with patch.object(genesis_setup, 'inspect_instance_context', return_value={'job': '123', 'step': 'orig'}):
            self.assertTrue(genesis_setup.compare_instance_context(10, '123', 'orig')['match'])
            result = genesis_setup.compare_instance_context(10, '123', 'edit')
            self.assertFalse(result['match'])
            self.assertIn('not observed', result['interpretation'])
            with self.assertRaises(ValueError):
                genesis_setup.compare_instance_context(10, '123,other', 'orig')

    def test_process_context_does_not_claim_group_identity(self):
        fake = Mock()
        fake.create_time.return_value = 1.0
        fake.name.return_value = 'get.exe'
        result = genesis_setup.inspect_instance_context(10, process_factory=lambda pid: fake,
                                                        instances_factory=lambda: [{'pid': 10, 'job': '123', 'step': 'orig'}])
        self.assertEqual(result['job'], '123')
        self.assertIn('not proof', result['warning'])
        with self.assertRaises(ValueError):
            genesis_setup.inspect_instance_context(11)
        with self.assertRaises(ValueError):
            genesis_setup.inspect_instance_context(True)

    def test_version_map_contains_matching_job_and_step_addresses(self):
        jobs, steps = get_address()
        self.assertIn("JOB_10.05", jobs)
        self.assertIn("STEP_10.05", steps)

    def test_python_environment_reports_running_interpreter_and_dependencies(self):
        result = genesis_setup.check_python_environment()

        self.assertEqual(result["python_executable"], str(Path(os.sys.executable).resolve()))
        self.assertTrue(all(package["installed"] for package in result["packages"].values()))
        self.assertTrue(result["ready"])

    def test_save_config_falls_back_to_writable_location(self):
        # A restricted host process (for example a sandboxed MCP child) cannot
        # write %APPDATA%; configuration must move to the project workspace
        # instead of hanging on an unwritable probe.
        appdata_dir = genesis_setup._legacy_config_path().parent
        with patch.object(genesis_setup, '_directory_writable',
                          side_effect=lambda directory: Path(directory) != appdata_dir):
            path = genesis_setup.save_config(str(self.home), '10.05')
            self.assertEqual(path, genesis_setup._fallback_config_dir() / 'config.json')
            self.assertTrue(path.is_file())
            self.assertEqual(genesis_setup._config_path(), path)
            self.assertEqual(genesis_setup.load_config()['version'], '10.05')

    def test_explicit_config_override_wins(self):
        override = Path(self.temp_dir.name) / 'override' / 'config.json'
        with patch.dict(os.environ, {'GENESIS_MCP_CONFIG': str(override)}):
            self.assertEqual(genesis_setup._config_path(), override)
            path = genesis_setup.save_config(str(self.home), '10.05')
            self.assertEqual(path, override)
            self.assertTrue(override.is_file())

    def test_process_context_uses_narrow_rights_when_all_access_denied(self):
        kernel = Mock()
        kernel.OpenProcess.side_effect = [0, 7]
        self.assertEqual(genesis_setup._open_process_for_context(kernel, 10), 7)
        self.assertEqual(kernel.OpenProcess.call_args_list[0].args[0], 0x1F0FFF)
        self.assertEqual(kernel.OpenProcess.call_args_list[1].args[0], 0x0410)


if __name__ == "__main__":
    unittest.main()
