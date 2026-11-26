import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import server
from Public import PublicFuncs


class GenesisCommandTests(unittest.TestCase):
    def test_command_exception_suppresses_stale_answers(self):
        class Root:
            STATUS = 17
            READANS = 'stale answer'
            COMANS = 'stale answer'
            def AUX(self, command):
                raise RuntimeError('unknown status')
        root = Root()
        with patch.object(server, '_switch_to_socket_locked', return_value=root), \
             patch.object(server, '_cleanup_temporary_socket') as cleanup:
            result = server._run_genesis_command('AUX', 'set_group,group=10')
        cleanup.assert_called_once_with(root)
        self.assertFalse(result['success'])
        self.assertIsNone(result['status'])
        self.assertIsNone(result['readans'])
        self.assertIsNone(result['comans'])

    def test_error_catalog_failure_preserves_command_result(self):
        class Root:
            STATUS = None
            READANS = 'failure response'
            COMANS = 'failure response'
            def COM(self, command):
                return 7
            def getErrStr(self, status):
                raise OSError('catalog unavailable')
        with patch.object(server, '_get_root', return_value=Root()):
            result = server._run_genesis_command('COM', 'get_units')
        self.assertEqual(result['status'], 7)
        self.assertFalse(result['success'])
        self.assertEqual(result['error'], 'COM returned status 7')
        self.assertIn('catalog unavailable', result['error_catalog_error'])
        self.assertEqual(result['comans'], 'failure response')

    def test_invalid_status_does_not_report_success_or_stale_reply(self):
        class Root:
            STATUS = None
            READANS = 'stale'
            COMANS = 'stale'
            def COM(self, command):
                return False
        with patch.object(server, '_get_root', return_value=Root()):
            result = server._run_genesis_command('COM', 'get_units')
        self.assertFalse(result['success'])
        self.assertIn('status is unknown', result['error'])
        self.assertIsNone(result['comans'])

    def test_command_is_trimmed(self):
        self.assertEqual(server._validate_genesis_command("  get_user_name  "), "get_user_name")

    def test_empty_command_is_rejected(self):
        for command in ("", "   ", None):
            with self.subTest(command=command):
                with self.assertRaisesRegex(ValueError, "non-empty string"):
                    server._validate_genesis_command(command)
        with self.assertRaisesRegex(ValueError, 'exceeds'):
            server._validate_genesis_command('x' * 16385)

    def test_multiline_and_nul_commands_are_rejected(self):
        for command in ("COM\nAUX", "COM\rAUX", "COM\x00AUX"):
            with self.subTest(command=command):
                with self.assertRaisesRegex(ValueError, "single line"):
                    server._validate_genesis_command(command)

    def test_error_catalog_parses_genesis_error_descriptions(self):
        catalog = server._parse_genesis_error_catalog("$cmd $-1 Invalid command\n$2 Success")

        self.assertEqual(catalog, {-1: "Invalid command", 2: "Success"})

    def test_transport_prefix_is_rejected_with_correct_format_hint(self):
        with self.assertRaisesRegex(ValueError, "without the COM/AUX transport prefix"):
            server._validate_genesis_command("COM open_job,job=123")

    def test_cmd_log_analysis_identifies_nonzero_command_statuses(self):
        results = server._analyze_genesis_cmd_log(
            "get_units (-1)\ninfo,out_file=tmp (0)\nopen_job (7)",
            {-1: "Invalid command"},
        )

        self.assertEqual(len(results), 2)
        self.assertEqual(results[0]["command"], "get_units")
        self.assertEqual(results[0]["description"], "Invalid command")
        self.assertIn("not found in the loaded", results[1]["description"])
        unavailable = server._analyze_genesis_cmd_log('open_job (42)', {})
        self.assertIn('description unavailable', unavailable[0]['description'])
        self.assertEqual(unavailable[0]['status'], 42)

    def test_third_party_add_text_and_rectangle_surface_commands(self):
        from unittest.mock import Mock
        from GenesisInterface.GenesisClasses import Step, Point
        root = Mock()
        job = Mock()
        job.name = '123'
        step = Step(root, job, 'orig')
        step.group = '9'
        step.COM = Mock(return_value=0)
        step.add_text(Point(1, 2), 'TEST', 1000, 500, 'standard', 1)
        text_command = next(call.args[0] for call in step.COM.call_args_list if call.args[0].startswith('add_text,'))
        self.assertIn('text=TEST', text_command)
        self.assertIn('fontname=standard', text_command)
        step.COM.reset_mock()
        step.add_rect_surface(Point(0, 0), Point(1, 1))
        commands = [call.args[0] for call in step.COM.call_args_list]
        self.assertIn('add_surf_strt,surf_type=feature', commands)
        self.assertEqual(commands[-2], 'add_surf_end,attributes=no,polarity=positive')
        self.assertEqual(commands[-1], 'cur_atr_reset')


        previous_home = os.environ.get("GENESIS_HOME")
        with tempfile.TemporaryDirectory() as directory:
            error_file = Path(directory) / "all" / "errs" / "ALL_ERRS"
            error_file.parent.mkdir(parents=True)
            error_file.write_text("$cmd $-1 Invalid command", encoding="latin-1")
            os.environ["GENESIS_HOME"] = directory
            try:
                self.assertEqual(PublicFuncs.getGenesisErrs(), "$cmd $-1 Invalid command")
            finally:
                if previous_home is None:
                    os.environ.pop("GENESIS_HOME", None)
                else:
                    os.environ["GENESIS_HOME"] = previous_home


if __name__ == "__main__":

    unittest.main()
