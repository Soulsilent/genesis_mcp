import hashlib
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import server
from script_workspace import ScriptWorkspace


class ScriptWorkspaceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.ws = ScriptWorkspace(Path(self.temp.name))

    def tearDown(self):
        self.temp.cleanup()

    def test_draft_write_read_and_hash(self):
        result = self.ws.write_draft('scripts/draft/check.py', "print('Genesis')\n", {'job': 's2t13167va'})
        read = self.ws.read('scripts/draft/check.py')
        self.assertEqual(result['sha256'], read['sha256'])
        self.assertEqual(read['content'], "print('Genesis')\n")

    def test_offline_basic_acceptance_flow(self):
        created = self.ws.write_draft('scripts/draft/demo.py', "print('demo')\n", {'purpose': 'offline acceptance'})
        loaded = self.ws.read('scripts/draft/demo.py')
        self.assertEqual(created['sha256'], loaded['sha256'])
        self.assertEqual(loaded['content'], "print('demo')\n")
        with self.assertRaises(FileExistsError):
            self.ws.write_draft('scripts/draft/demo.py', "print('changed')\n")

        self.ws.write_draft('scripts/draft/check.py', 'print(1)')
        with self.assertRaises(FileExistsError):
            self.ws.write_draft('scripts/draft/check.py', 'print(2)')
        self.ws.write_draft('scripts/draft/check.py', 'print(2)', overwrite=True)
        self.assertEqual(self.ws.read('scripts/draft/check.py')['content'], 'print(2)')

    def test_path_escape_rejected(self):
        with self.assertRaises(ValueError):
            self.ws.read('../outside.py')
        with self.assertRaises(ValueError):
            self.ws.write_draft('scripts/../outside.py', 'print(1)')


class ScriptRunValidationTests(unittest.TestCase):
    def test_requires_confirmation_before_path_or_connection(self):
        with self.assertRaisesRegex(ValueError, 'manual_confirmation'):
            server.run_genesis_script('scripts/draft/x.py')

    def test_rejects_non_draft_scripts(self):
        with tempfile.TemporaryDirectory() as directory:
            workspace = ScriptWorkspace(directory)
            reports = Path(directory) / 'reports'
            reports.mkdir(exist_ok=True)
            (reports / 'x.py').write_text('print(1)', encoding='utf-8')
            with patch.object(server, '_script_workspace', workspace):
                with self.assertRaisesRegex(ValueError, 'scripts/draft'):
                    server.run_genesis_script('reports/x.py', manual_confirmation=True)

    def test_rejects_digest_change(self):
        with tempfile.TemporaryDirectory() as directory:
            workspace = ScriptWorkspace(directory)
            item = workspace.write_draft('scripts/draft/x.py', 'print(1)')
            with patch.object(server, '_script_workspace', workspace):
                with self.assertRaisesRegex(ValueError, 'SHA-256'):
                    server.run_genesis_script('scripts/draft/x.py', manual_confirmation=True, expected_sha256='0' * 64)

    def test_gateway_execution_collects_info_and_geometry_readback(self):
        with tempfile.TemporaryDirectory() as directory:
            workspace = ScriptWorkspace(directory)
            item = workspace.write_draft('scripts/draft/x.py', 'print(1)')
            root = Mock()
            root.mode.name = 'gateway'
            root.gateway_open = True
            root.current_job = 'job1'
            root.current_step = 'step1'
            root.INFO.return_value = ['set RESULT = done']
            geometry = {'job_name': 'job1', 'step_name': 'step1', 'layers': [{'layer': 'top', 'success': True}]}
            with patch.object(server, '_script_workspace', workspace), patch.object(server, '_get_root', return_value=root), patch.object(server, '_execute_genesis_command', return_value={'success': True, 'status': 0}) as execute, patch.object(server, 'query_step_geometry', return_value=geometry) as query:
                result = server.run_genesis_script('scripts/draft/x.py', manual_confirmation=True, expected_sha256=item['sha256'], readback_info_args='-t root -d TEST', readback_job_name='job1', readback_step_name='step1', readback_layer_names=['top'])
            execute.assert_called_once()
            query.assert_called_once_with('job1', 'step1', ['top'], 'mm')
            self.assertEqual(result['readback']['status'], 'collected')
            self.assertEqual(result['readback']['data']['RESULT'], 'done')
            self.assertEqual(result['geometry_readback']['status'], 'collected')
            self.assertTrue(Path(result['report']['path']).is_file())


if __name__ == '__main__':
    unittest.main()
