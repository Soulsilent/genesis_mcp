import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch, Mock

import server
from GenesisInterface.GenesisClasses import Genesis
from Public import PublicFuncs


class InfoTests(unittest.TestCase):
    def test_list_jobs_uses_single_info_request_and_returns_names(self):
        lines = ["set gJOBS_LIST = ('jobB' 'jobA' 'jobB')\n"]
        with patch.object(server, '_info_with_transport_fallback', return_value=(Mock(), lines, 'gateway')) as query:
            self.assertEqual(server.list_jobs(), ['jobA', 'jobB'])
        query.assert_called_once_with('-t root -d JOBS_LIST', '')

    def test_connection_status_exposes_transport_lifecycle(self):
        from GenesisInterface.GenesisEnum import GenesisMode
        root = Mock()
        root.mode = GenesisMode.GATEWAY
        root.pid = 3912
        root.target_job = 'jobA'
        root.gateway_open = True
        root.socket_open = False
        with patch.object(server, '_root', root), patch.object(server, '_session_quarantined', False):
            result = server.get_genesis_connection_status()
        self.assertEqual(result['transport'], 'GATEWAY')
        self.assertEqual(result['pid'], 3912)
        self.assertEqual(result['target_job'], 'jobA')
        self.assertTrue(result['gateway_open'])
        self.assertFalse(result['socket_open'])

    def test_connection_status_does_not_wait_for_busy_operation(self):
        from GenesisInterface.GenesisEnum import GenesisMode
        root = Mock()
        root.mode = GenesisMode.GATEWAY
        root.pid = 3912
        root.gateway_open = False
        with patch.object(server, '_root', root), patch.object(server, '_session_quarantined', False):
            server._genesis_lock.acquire()
            try:
                result = server.get_genesis_connection_status()
            finally:
                server._genesis_lock.release()
        self.assertTrue(result['connected'])
        self.assertFalse(result['gateway_open'])

        with patch.object(server.genesis_setup, 'save_config', return_value=Path('config.json')), \
             patch.object(server.genesis_setup, 'check_python_environment', return_value={'ready': True}), \
             patch.object(server.genesis_setup, 'list_running_instances', return_value=[{'pid': 10}]), \
             patch.object(server.genesis_setup, 'apply_config'):
            result = server.configure_genesis('C:/genesis/e105', '10.05')
        self.assertEqual(result['instance_selection'], 'auto_select')

        with patch.object(server.genesis_setup, 'save_config', return_value=Path('config.json')), \
             patch.object(server.genesis_setup, 'check_python_environment', return_value={'ready': True}), \
             patch.object(server.genesis_setup, 'list_running_instances', return_value=[{'pid': 10}, {'pid': 11}]), \
             patch.object(server.genesis_setup, 'apply_config'):
            result = server.configure_genesis('C:/genesis/e105', '10.05')
        self.assertEqual(result['instance_selection'], 'user_select')

    def test_info_falls_back_from_gateway_to_socket(self):
        from GenesisInterface.GenesisEnum import GenesisMode
        gateway = Mock()
        gateway.mode = GenesisMode.GATEWAY
        gateway.pid = 3912
        gateway.gateway_open = True
        gateway.INFO.side_effect = RuntimeError('unsupported command')
        socket_root = Mock()
        socket_root.mode = GenesisMode.SOCKET
        socket_root.INFO.return_value = ["set gJOBS_LIST = ('jobA')\\n"]
        with patch.object(server, '_get_root', return_value=gateway), \
             patch.object(server, '_load_genesis_api', return_value=(Mock(return_value=socket_root), GenesisMode)), \
             patch.object(server, '_cleanup_temporary_socket') as cleanup, \
             patch.object(server, '_root', gateway):
            root, lines, transport = server._info_with_transport_fallback('-t root -d JOBS_LIST', 'mm')
        self.assertIs(root, socket_root)
        self.assertEqual(lines, socket_root.INFO.return_value)
        self.assertEqual(transport, 'socket')
        socket_root.set_pid.assert_called_once_with(3912)
        cleanup.assert_called_once_with(socket_root)
        gateway = Mock()
        gateway.mode = GenesisMode.GATEWAY
        gateway.gateway_open = True
        gateway.INFO.side_effect = RuntimeError('generic failure')
        with patch.object(server, '_get_root', return_value=gateway), \
             patch.object(server, '_load_genesis_api') as load_api:
            with self.assertRaisesRegex(server.GatewayCommandError, 'Gateway INFO command failed: generic failure'):
                server._info_with_transport_fallback('-t root -d JOBS_LIST', 'mm')
        load_api.assert_not_called()

        expected = {'ready': True, 'packages': {}}
        with patch.object(server.genesis_setup, 'check_python_environment', return_value=expected), \
             patch.object(server, '_get_root', side_effect=AssertionError('must not connect')):
            self.assertEqual(server.check_python_environment(), expected)

    def test_info_returns_raw_and_parsed_and_warnings(self):
        root = Mock()
        root.INFO.return_value = ["set gA = 'hello world'\n", 'set gB = (a "b c")\n', 'feature record\n', 'set gEmpty = \n', 'set gBad = "oops\n']
        with patch.object(server, '_get_root', return_value=root):
            result = server.run_genesis_info(' -t root -d JOBS_LIST ', 'inch')
        self.assertEqual(result['data'], {'gA': 'hello world', 'gB': ['a', 'b c'], 'gEmpty': ''})
        self.assertEqual(result['raw_lines'], root.INFO.return_value)
        self.assertEqual(len(result['warnings']), 2)
        root.INFO.assert_called_once_with('-t root -d JOBS_LIST', unit='inch')

    def test_read_current_info_uses_session_without_pid(self):
        root = Mock()
        root.INFO.return_value = ['set gJOB = 123\n', 'feature record\n']
        with patch.object(server, '_get_root', return_value=root):
            result = server.read_current_info('-t root -d JOBS_LIST', 'mm')
        self.assertEqual(result['data'], {'gJOB': '123'})
        self.assertEqual(result['raw_lines'], root.INFO.return_value)
        root.INFO.assert_called_once_with('-t root -d JOBS_LIST', unit='mm')


        before = ['#1 #L 0 0 1 1 r10 P 0']
        expected = ['#2 #T 1 2 standard P 0 N 1 1 1 TEST 1', '#3 #S P 0']
        after = before + expected
        result = server.compare_expected_info_additions(before, after, expected, 'mm')
        self.assertEqual(result['status'], 'expected_additions_observed')
        mismatch = server.compare_expected_info_additions(before, after, expected + ['#9 #L 0 0 2 2 r10 P 0'], 'mm')
        self.assertEqual(mismatch['status'], 'mismatch')


        from identity_evidence import evaluate_identity_evidence
        args = dict(expected_job='123', expected_step='orig', expected_layers=['top', 'bot'],
                    gateway={'job': '123', 'step': 'orig'},
                    socket={'job': '123', 'step': 'orig', 'work_layer': 'top', 'affected_layers': ['top', 'bot'], 'units': 'mm'},
                    ocr_text='Genesis Job 123 Step orig', plan_sha256='a' * 64)
        self.assertFalse(evaluate_identity_evidence(**args, manual_confirmation=False)['approved_for_assistant_flow'])
        self.assertTrue(evaluate_identity_evidence(**args, manual_confirmation=True)['approved_for_assistant_flow'])
        args['socket']['affected_layers'] = ['top']
        self.assertFalse(evaluate_identity_evidence(**args, manual_confirmation=True)['approved_for_assistant_flow'])

    def test_native_info_rejects_malformed_oversized_response(self):
        root = Mock()
        root.INFO.return_value = ['x' * 65537]
        with patch.object(server, '_get_root', return_value=root):
            with self.assertRaisesRegex(RuntimeError, 'safety limits'):
                server.run_genesis_info('-t job -e 123 -d JOB')
        root.INFO.return_value = 'not a list'
        with patch.object(server, '_get_root', return_value=root):
            with self.assertRaisesRegex(RuntimeError, 'safety limits'):
                server.run_genesis_info('-t job -e 123 -d JOB')

    def test_invalid_input_never_connects(self):
        with patch.object(server, '_get_root') as get_root:
            for args, unit in [('', 'mm'), ('x\ny', 'mm'), ('x\0y', 'mm'), ('x', 'cm'), (None, 'mm'), ('x' * 16385, 'mm')]:
                with self.subTest(args=args, unit=unit), self.assertRaises(ValueError):
                    server.run_genesis_info(args, unit)
            get_root.assert_not_called()

    def test_info_explicitly_requests_units(self):
        root = Genesis.__new__(Genesis)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'result'
            def command(text):
                path.write_text('set gValue = 1\n')
                return 0
            with patch.object(Genesis, 'tmp_file', str(path)), patch.object(root, 'COM', side_effect=command) as com:
                root.INFO('-t step -e job/step -d PROF_LIMITS', unit='inch')
                self.assertIn('units=inch,', com.call_args.args[0])
                root.INFO('-t step -e job/step -d PROF_LIMITS', unit='mm')
                self.assertIn('units=mm,', com.call_args.args[0])
                root.INFO('-t step -e job/step -d PROF_LIMITS', unit='')
                self.assertNotIn('units=', com.call_args.args[0])

    def test_info_removes_stale_output(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'result'
            path.write_text('stale')
            root = Genesis.__new__(Genesis)
            with patch.object(Genesis, 'tmp_file', str(path)), patch.object(root, 'COM', return_value=0):
                with self.assertRaises(FileNotFoundError):
                    root.INFO('-t root -d JOBS_LIST')

    def test_info_rejects_invalid_unit_before_file_or_command(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'result'
            path.write_text('keep')
            root = Genesis.__new__(Genesis)
            with patch.object(Genesis, 'tmp_file', str(path)), patch.object(root, 'COM') as command:
                with self.assertRaisesRegex(ValueError, 'INFO unit'):
                    root.INFO('-t root -d JOBS_LIST', unit='bad')
                command.assert_not_called()
                self.assertEqual(path.read_text(), 'keep')

    def test_info_nonzero_status_rejects_partial_file(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'result'
            root = Genesis.__new__(Genesis)
            def failed_info(_):
                path.write_text('partial')
                return 42
            with patch.object(Genesis, 'tmp_file', str(path)), patch.object(root, 'COM', side_effect=failed_info):
                with self.assertRaisesRegex(RuntimeError, 'INFO failed with status 42'):
                    root.INFO('-t root -d JOBS_LIST')

    def test_invalid_connection_parameters_do_not_capture_screen(self):
        with patch.object(server, '_require_visible_genesis') as visible:
            for args in [(0, 'gateway', None), (1, None, None), (1, 'bad', None), (1, 'gateway', 'bad/job')]:
                with self.subTest(args=args), self.assertRaises(ValueError):
                    server.select_genesis_instance(*args)
            visible.assert_not_called()

    def test_socket_selection_requires_gateway_base(self):
        from GenesisInterface.GenesisEnum import GenesisMode
        root = Mock()
        root.mode = GenesisMode.GATEWAY
        root.gateway_open = True
        root.pid = 10
        socket_root = Mock()
        socket_root._gateway_state_snapshot = None
        with patch.object(server, '_require_visible_genesis'), patch.object(server, '_verify_genesis_pid', return_value={'pid': 10}), patch.object(server.genesis_setup, 'load_config', return_value={'version': '10.05'}), patch.object(server, '_root', root), patch.object(server, '_switch_to_socket_locked', return_value=socket_root) as switch:
            result = server.select_genesis_instance(10, 'socket')
            self.assertEqual(result['transport'], 'socket')
            switch.assert_called_once()

        with patch.object(server, '_require_visible_genesis'), patch.object(server, '_verify_genesis_pid', return_value={'pid': 10}), patch.object(server.genesis_setup, 'load_config', return_value={'version': '10.05'}), patch.object(server, '_root', None):
            with self.assertRaises(server.GatewayTransportError):
                server.select_genesis_instance(10, 'socket')

    def test_disconnect_is_idempotent_and_failure_retriable(self):
        root = Mock()
        root._CLEANUP_CLASS.side_effect = [RuntimeError('not stopped'), None]
        with patch.object(server, '_root', root), patch.object(server, '_session_quarantined', False):
            with self.assertRaisesRegex(RuntimeError, 'not stopped'):
                server.disconnect_genesis()
            self.assertIs(server._root, root)
            with self.assertRaisesRegex(RuntimeError, 'cleanup is unverified'):
                server._get_root()
            self.assertEqual(server.disconnect_genesis()['status'], 'disconnected')
            self.assertEqual(server.disconnect_genesis()['status'], 'already_disconnected')

    def test_cleanup_closes_resources_and_resets_flags(self):
        stream, sock, proc, worker = Mock(), Mock(), Mock(), Mock()
        proc.poll.return_value = None
        worker.is_alive.return_value = False
        with tempfile.TemporaryDirectory() as directory, patch.multiple(
            Genesis, sf=stream, sock=sock, gateway_proc=proc, socket_server=worker,
            socket_open=True, gateway_open=True, cleanup_uncertain=False, tmp_file=str(Path(directory) / 'missing')
        ):
            Genesis._CLEANUP_CLASS()
            stream.write.assert_called_once_with('@%#%@CLOSEDOWN\n')
            stream.close.assert_called_once()
            sock.close.assert_called_once()
            proc.stdin.write.assert_called_once_with('.\n')
            proc.kill.assert_not_called()
            proc.wait.assert_called_once_with(timeout=5)
            self.assertFalse(Genesis.socket_open)
            self.assertFalse(Genesis.gateway_open)
            Genesis._CLEANUP_CLASS()

    def test_cleanup_reports_running_script(self):
        worker = Mock()
        worker.is_alive.return_value = True
        with tempfile.TemporaryDirectory() as directory, patch.multiple(
            Genesis, sf=None, sock=None, gateway_proc=None, socket_server=worker,
            socket_open=True, gateway_open=False, cleanup_uncertain=False, tmp_file=str(Path(directory) / 'missing')
        ):
            with self.assertRaisesRegex(RuntimeError, 'did not exit'):
                Genesis._CLEANUP_CLASS()
            self.assertIs(Genesis.socket_server, worker)

    def test_failed_socket_close_is_not_forgotten_on_retry(self):
        stream, worker = Mock(), Mock()
        stream.flush.side_effect = OSError('connection lost')
        worker.is_alive.return_value = False
        with tempfile.TemporaryDirectory() as directory, patch.multiple(
            Genesis, sf=stream, sock=None, gateway_proc=None, socket_server=worker,
            socket_open=True, gateway_open=False, cleanup_uncertain=False,
            tmp_file=str(Path(directory) / 'missing')
        ):
            with self.assertRaisesRegex(RuntimeError, 'CLOSEDOWN'):
                Genesis._CLEANUP_CLASS()
            with self.assertRaisesRegex(RuntimeError, 'remains unverified'):
                Genesis._CLEANUP_CLASS()
            with self.assertRaisesRegex(RuntimeError, 'cleanup is unverified'):
                Genesis.init_socket(123)

    def test_interactive_prompt_injection_rejected_before_connection(self):
        with patch.object(server, '_require_socket_session') as session, patch.object(server, '_get_root') as get_root:
            for message in ('', 'hello\n@%#%@COM delete', 'x\x00y', 'x' * 4097):
                with self.subTest(message=message[:30]), self.assertRaises(ValueError):
                    server.run_genesis_pause(message)
                with self.assertRaises(ValueError):
                    server.run_genesis_mouse(message)
            for mode in ('p\nCOM', 'p x', '', '1'):
                with self.subTest(mode=mode), self.assertRaises(ValueError):
                    server.run_genesis_mouse('pick', mode)
            session.assert_not_called()
            get_root.assert_not_called()

    def test_interactive_invalid_status_is_unknown(self):
        from GenesisInterface.GenesisEnum import GenesisMode
        root = Genesis.__new__(Genesis)
        for method in ('PAUSE', 'MOUSE'):
            with self.subTest(method=method), patch.object(Genesis, 'mode', GenesisMode.SOCKET), \
                 patch.object(Genesis, 'send_cmd'), patch.object(Genesis, 'get_reply', return_value='bad'), \
                 patch.object(Genesis, 'get_comans') as answer:
                with self.assertRaisesRegex(RuntimeError, 'status is unknown'):
                    getattr(root, method)('message')
                self.assertIsNone(root.STATUS)
                answer.assert_not_called()

    def test_socket_start_failure_without_stream_is_uncertain(self):
        worker = Mock()
        worker.is_alive.return_value = False
        with tempfile.TemporaryDirectory() as directory, patch.multiple(
            Genesis, sf=None, sock=None, gateway_proc=None, socket_server=worker,
            socket_open=False, gateway_open=False, cleanup_uncertain=False,
            tmp_file=str(Path(directory) / 'missing')
        ):
            with self.assertRaisesRegex(RuntimeError, 'control stream'):
                Genesis._CLEANUP_CLASS()
            self.assertTrue(Genesis.cleanup_uncertain)
            with self.assertRaisesRegex(RuntimeError, 'remains unverified'):
                Genesis._CLEANUP_CLASS()

    def test_cleanup_join_failure_still_closes_gateway(self):
        worker, proc = Mock(), Mock()
        worker.join.side_effect = RuntimeError('join failed')
        proc.poll.return_value = None
        with tempfile.TemporaryDirectory() as directory, patch.multiple(
            Genesis, sf=None, sock=None, gateway_proc=proc, socket_server=worker,
            socket_open=True, gateway_open=True, cleanup_uncertain=False, tmp_file=str(Path(directory) / 'missing')
        ):
            with self.assertRaisesRegex(RuntimeError, 'exit cannot be verified'):
                Genesis._CLEANUP_CLASS()
            proc.stdin.write.assert_called_once_with('.\n')
            proc.kill.assert_not_called()
            proc.wait.assert_called_once_with(timeout=5)
            self.assertIs(Genesis.socket_server, worker)

    def test_select_instance_rejects_invalid_input_before_connection(self):
        with patch.object(server, 'disconnect_genesis') as disconnect, patch.object(server.genesis_setup, 'load_config') as config:
            for pid, transport in [(True, 'gateway'), (0, 'socket'), (10, None), (10, 'other')]:
                with self.subTest(pid=pid, transport=transport), self.assertRaises(ValueError):
                    server.select_genesis_instance(pid, transport)
            disconnect.assert_not_called()
            config.assert_not_called()

    def test_socket_environment_failure_does_not_partially_mutate(self):
        import os
        with patch.dict(os.environ, {'MCP_ENV_TEST': 'original'}), \
             patch.object(Genesis, 'send_cmd'), \
             patch.object(Genesis, 'get_reply', side_effect=['MCP_ENV_TEST=new\n', 'malformed\n']):
            with self.assertRaisesRegex(RuntimeError, 'Malformed'):
                Genesis.inherit_environment()
            self.assertEqual(os.environ['MCP_ENV_TEST'], 'original')

    def test_socket_environment_limits_inherited_variables(self):
        import os
        with patch.dict(os.environ, {'GENESIS_HOME': 'trusted', 'GENESIS_MCP_SCREEN_OCR': '0'}, clear=False), \
             patch.object(Genesis, 'send_cmd'), \
             patch.object(Genesis, 'get_reply', side_effect=['JOB= a=b  \n', 'GENESIS_HOME=evil\n', 'GENESIS_MCP_SCREEN_OCR=1\n', 'END\n']):
            Genesis.inherit_environment()
            self.assertEqual(os.environ['JOB'], ' a=b  ')
            self.assertEqual(os.environ['GENESIS_HOME'], 'trusted')
            self.assertEqual(os.environ['GENESIS_MCP_SCREEN_OCR'], '0')

    def test_socket_environment_rejects_duplicate_context_atomically(self):
        import os
        with patch.dict(os.environ, {'JOB': 'old', 'STEP': 'old'}, clear=False), \
             patch.object(Genesis, 'send_cmd'), \
             patch.object(Genesis, 'get_reply', side_effect=['JOB=first\n', 'JOB=second\n', 'END\n']):
            with self.assertRaisesRegex(RuntimeError, 'Duplicate'):
                Genesis.inherit_environment()
            self.assertEqual(os.environ['JOB'], 'old')
            self.assertEqual(os.environ['STEP'], 'old')

    def test_socket_environment_clears_missing_context(self):
        import os
        with patch.dict(os.environ, {'JOB': 'stale', 'STEP': 'stale'}, clear=False), \
             patch.object(Genesis, 'send_cmd'), \
             patch.object(Genesis, 'get_reply', side_effect=['JOB=current\n', 'END\n']):
            Genesis.inherit_environment()
            self.assertEqual(os.environ['JOB'], 'current')
            self.assertNotIn('STEP', os.environ)

    def test_socket_start_refuses_existing_worker(self):
        worker = Mock()
        with patch.multiple(Genesis, sf=None, sock=None, socket_server=worker, socket_open=False):
            with self.assertRaisesRegex(RuntimeError, 'cleanup is unverified'):
                Genesis.init_socket(123)
            self.assertIs(Genesis.socket_server, worker)

    def test_gateway_path_resolves_environment_and_saved_config_without_cwd(self):
        import json
        import os
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory) / 'e105'
            gateway = home / 'misc' / 'gateway.exe'
            gateway.parent.mkdir(parents=True)
            gateway.write_text('gateway')
            appdata = Path(directory) / 'appdata'
            config = appdata / 'Genesis CAM MCP' / 'config.json'
            config.parent.mkdir(parents=True)
            config.write_text(json.dumps({'installation_path': str(home)}), encoding='utf-8')
            with patch.dict('os.environ', {'APPDATA': str(appdata)}, clear=False), \
                 patch.dict('os.environ', {'GENESIS_EDIR': '', 'GENESIS_HOME': ''}):
                self.assertEqual(Path(PublicFuncs.GATEWAY()), gateway.resolve())
            with patch.dict('os.environ', {'GENESIS_EDIR': str(home), 'GENESIS_HOME': ''}):
                self.assertEqual(Path(PublicFuncs.GATEWAY()), gateway.resolve())

    def test_gateway_start_uses_absolute_path_and_argument_vector(self):
        from GenesisInterface.GenesisEnum import GenesisMode
        from unittest.mock import Mock
        process = Mock()
        process.is_running.return_value = True
        gateway = Mock()
        gateway.poll.return_value = None
        with patch.object(Genesis, 'gateway_proc', None), patch.object(Genesis, 'gateway_open', False), patch.object(Genesis, 'cleanup_uncertain', False), \
             patch('GenesisInterface.GenesisClasses.psutil.Process', return_value=process), \
             patch('GenesisInterface.GenesisClasses.PublicFuncs.GATEWAY', return_value=r'C:\\genesis\\e105\\misc\\gateway.exe'), \
             patch('GenesisInterface.GenesisClasses.subprocess.Popen', return_value=gateway) as popen, \
             patch('GenesisInterface.GenesisClasses.socket.gethostname', return_value='host'):
            Genesis.init_gateway(321)
            self.assertEqual(popen.call_args.args[0], [str(Path(r'C:\\genesis\\e105\\misc\\gateway.exe').resolve()), '%321@host.host'])
            self.assertFalse(popen.call_args.kwargs['shell'])
            self.assertTrue(Genesis.gateway_open)

    def test_gateway_write_marks_broken_channel_unusable(self):
        from GenesisInterface.GenesisEnum import GenesisMode
        process = Mock()
        process.poll.return_value = None
        process.stdin.write.side_effect = BrokenPipeError('closed')
        with patch.object(Genesis, 'mode', GenesisMode.GATEWAY), \
             patch.object(Genesis, 'gateway_open', True), patch.object(Genesis, 'gateway_proc', process):
            with self.assertRaisesRegex(RuntimeError, 'write failed'):
                Genesis.send_command_to_gateway('COM', 'get_units')
            self.assertFalse(Genesis.gateway_open)

    def test_step_open_rejects_missing_group(self):
        from GenesisInterface.GenesisClasses import Step
        step = Step.__new__(Step)
        step.job = Mock(name='job')
        step.job.name = '123'
        step.name = 'orig'
        step.COMANS = ' \n'
        with patch.object(step, 'COM', return_value=0), patch.object(step, 'stepInit') as init:
            with self.assertRaisesRegex(RuntimeError, 'no editor group'):
                step.open()
            self.assertIsNone(step.group)
            init.assert_not_called()

    def test_step_com_does_not_dispatch_after_failed_group_binding(self):
        from GenesisInterface.GenesisClasses import Step
        step = Step.__new__(Step)
        step.group = '10'
        with patch.object(step, 'AUX', return_value=3), patch.object(Genesis, 'send_cmd') as send:
            with self.assertRaisesRegex(RuntimeError, 'COM not sent'):
                step.COM('add_pad,x=0,y=0')
            send.assert_not_called()
        with patch.object(step, 'AUX', side_effect=RuntimeError('unknown response')), patch.object(Genesis, 'send_cmd') as send:
            with self.assertRaisesRegex(RuntimeError, 'unknown response'):
                step.COM('add_pad,x=0,y=0')
            send.assert_not_called()

    def test_aux_invalid_reply_reports_unknown_status(self):
        root = Genesis.__new__(Genesis)
        with patch.object(Genesis, 'send_cmd'), patch.object(Genesis, 'get_reply', return_value='not-a-status\n'), patch.object(Genesis, 'get_comans') as answers:
            with self.assertRaisesRegex(RuntimeError, 'status is unknown'):
                root.AUX('set_group,group=10')
            self.assertIsNone(root.STATUS)
            answers.assert_not_called()

    def test_stale_saved_pid_is_rejected_before_gateway_start(self):
        with patch.object(server, '_root', None), patch.object(server, '_session_quarantined', False), patch.object(server, '_require_visible_genesis') as visible, patch.object(server.genesis_setup, 'apply_config') as config, patch.object(server, '_load_genesis_api') as load:
            with self.assertRaisesRegex(RuntimeError, 'No Genesis Gateway/Socket service is connected'):
                server._get_root()
            visible.assert_not_called()
            config.assert_not_called()
            load.assert_not_called()

    def test_unknown_primitive_codes_and_extra_fields_warn(self):
        records = ['#1 #A 0 0 1 1 2 2 r10 BAD 3 Z\n', '#2 #P 1 2 r10 P 4 0 Q\n', '#3 #L 0 1 2 3 r10 P 4 extra\n']
        result = server._analyze_feature_records(records)
        self.assertEqual(result['features'][2]['extra_fields'], ['extra'])
        self.assertEqual(len(result['warnings']), 4)

    def test_unknown_multiletter_feature_not_attached_to_previous(self):
        lines = ['#1 #P 1 1 r300 P 0 0 N', '#2 #CUSTOM a b', '#3 #L 0 0 1 1 r10 P 0']
        result = server._analyze_feature_records(lines)
        self.assertEqual([feature['kind'] for feature in result['features']], ['pad', 'unknown', 'line'])
        self.assertEqual(result['features'][0]['following_records'], [])
        self.assertEqual(result['features'][1]['raw'], lines[1])
        self.assertIn('unsupported feature type CUSTOM', result['warnings'][0])

    def test_duplicate_feature_indices_are_reported(self):
        lines = ['#01 #P 1 1 r300 P 0 0 N\n', '#1 #L 0 0 1 1 r100 P 0\n']
        result = server._analyze_feature_records(lines)
        self.assertEqual(len(result['features']), 2)
        self.assertFalse(result['features'][0]['duplicate_index'])
        self.assertTrue(result['features'][1]['duplicate_index'])
        self.assertIn('duplicate feature index 1', result['warnings'][0])
        self.assertEqual(result['features'][1]['raw'], lines[1])

    def test_info_header_does_not_create_warning(self):
        result = server._analyze_feature_records(['### Layer - test features data ###\n', '#1 #P 1 1 r300 P 0 0 N\n'])
        self.assertEqual(result['warnings'], [])
        self.assertEqual(result['features'][0]['kind'], 'pad')

    def test_analyze_rejects_non_finite_numbers(self):
        import json
        records = ['#1 #L NaN 1 2 3 r10 P 4\n', '#2 #P 1 2 r10 P 4 inf N\n', '#3 #A 1 2 3 4 5 -inf r10 P 4 Y\n']
        result = server._analyze_feature_records(records)
        self.assertTrue(all('parse_error' in feature for feature in result['features']))
        self.assertEqual(len(result['warnings']), 3)
        json.dumps(result, allow_nan=False)

    def test_analyze_feature_geometry_and_preserve_invalid(self):
        lines = ['#1 #L 0 1 2 3 r10 P 4\n', '#2 #A 0 1 2 3 1 2 r20 N 5 Y\n', '#3 #P 5 6 r50 P 7 90 N\n', '#4 #S P 0\n', '#OB 0 0 I\n', '#5 #L bad\n', '#6 #Z custom\n']
        result = server._analyze_feature_records(lines)
        self.assertEqual(result['features'][0]['start'], [0.0, 1.0])
        self.assertEqual(result['features'][1]['center'], [1.0, 2.0])
        self.assertEqual(result['features'][2]['symbol'], 'r50')
        self.assertEqual(result['features'][3]['following_records'], ['#OB 0 0 I\n'])
        self.assertIn('parse_error', result['features'][4])
        self.assertEqual(result['features'][5]['kind'], 'unknown')
        self.assertEqual(len(result['warnings']), 2)

    def test_compare_snapshot_tools_reject_oversized_raw_lines(self):
        with self.assertRaisesRegex(ValueError, 'safety limits'):
            server.compare_single_primitive_readback(['x' * 65537], [], 'mm')
        base = {'job_name': '123', 'step_name': 'orig', 'layer_name': 'top', 'unit': 'mm', 'mode': 'all', 'raw_lines': ['x'] * 100001}
        with self.assertRaisesRegex(ValueError, 'safety limits'):
            server.compare_layer_feature_snapshots(base, {**base, 'raw_lines': []})

    def test_compare_single_primitive_readback_tool(self):
        before = ['#1 #L 0 0 1 1 r10 P 0']
        after = ['#4 #L 0 0 1 1 r10 P 0', '#7 #P 2 2 r20 P 0 0 N']
        with patch.object(server, '_get_root', side_effect=AssertionError('must not connect')):
            result = server.compare_single_primitive_readback(before, after, 'mm')
        self.assertEqual(result['status'], 'single_addition_observed')
        with self.assertRaises(ValueError):
            server.compare_single_primitive_readback(before, after, '')

    def test_compare_layer_snapshots_offline_and_metadata_checks(self):
        snapshot = {'job_name': '123', 'step_name': 'orig', 'layer_name': 'top', 'unit': 'mm', 'mode': 'all', 'raw_lines': ['#1 #P 1 2 r10 P 0 0 N']}
        with patch.object(server, '_get_root', side_effect=AssertionError('must not connect')):
            result = server.compare_layer_feature_snapshots(snapshot, dict(snapshot))
            self.assertEqual(result['status'], 'normalized_records_equal')
            for field, value in [('job_name', 'other'), ('step_name', 'other'), ('layer_name', 'other'), ('unit', 'inch'), ('unit', None), ('mode', 'selected')]:
                changed = dict(snapshot, **{field: value})
                with self.subTest(field=field, value=value), self.assertRaises(ValueError):
                    server.compare_layer_feature_snapshots(snapshot, changed)
            empty = dict(snapshot, raw_lines=[])
            self.assertEqual(server.compare_layer_feature_snapshots(empty, empty)['status'], 'indeterminate')

    def test_layer_read_counts_unknown_indexed_headers(self):
        root = Mock()
        root.INFO.return_value = ['#1 #P 1 1 r10 P 0 0 N', '#2 #CUSTOM foo', '#3 #Z bar', '#     #OB 1 2 I']
        with patch.object(server, '_get_root', return_value=root):
            result = server.read_layer_features('123', 'orig', 'top')
        self.assertEqual(result['indexed_feature_counts'], {'pad': 1})
        self.assertEqual(result['unknown_indexed_header_count'], 2)
        self.assertEqual(result['raw_lines'], root.INFO.return_value)

    def test_read_layer_features_preserves_contours_and_counts_headers(self):
        root = Mock()
        root.INFO.return_value = ['#1 #L 0 0 1 1 r10 P\n', '#2 #S P\n', '#OB 0 0 I\n', '#OS 1 1\n', '#3 #A 0 0\n', 'unknown\n']
        with patch.object(server, '_get_root', return_value=root):
            result = server.read_layer_features('123', 'edit', 'top', mode='all')
        self.assertEqual(result['raw_lines'], root.INFO.return_value)
        self.assertEqual(result['indexed_feature_counts'], {'line': 1, 'surface': 1, 'arc': 1})
        self.assertEqual(result['info_args'], '-t layer -e 123/edit/top -d FEATURES -o feat_index')
        root.INFO.assert_called_once_with(result['info_args'], unit='mm')

    def test_unspecified_info_unit_is_not_mislabeled(self):
        root = Mock()
        root.INFO.return_value = []
        with patch.object(server, '_get_root', return_value=root):
            result = server.read_layer_features('123', 'orig', 'test', unit='')
        self.assertIsNone(result['unit'])
        self.assertIn('units are unspecified', result['note'])

    def test_read_layer_features_rejects_unsafe_input(self):
        with patch.object(server, '_get_root') as get_root:
            for values in [('123', 'edit', 'top -d ATTR', 'mm', 'all'), ('123', 'edit', 'top', 'mm', 'bad'), (None, 'edit', 'top', 'mm', 'all'), ('123', 'edit', 'x' * 129, 'mm', 'all')]:
                with self.assertRaises(ValueError):
                    server.read_layer_features(*values)
            get_root.assert_not_called()

    def test_query_step_geometry_auto_discovers_and_aggregates(self):
        analyses = [
            {'indexed_feature_counts': {'line': 2, 'pad': 3}, 'text_records': [{}], 'surface_records': [{}, {}], 'warnings': [], 'detail_warnings': []},
            {'indexed_feature_counts': {'arc': 1, 'pad': 1}, 'text_records': [], 'surface_records': [{}], 'warnings': ['w'], 'detail_warnings': []},
        ]
        with patch.object(server, 'get_step_info', return_value={'layers': ['top', 'bot']}), \
             patch.object(server, 'analyze_layer_features', side_effect=analyses):
            result = server.query_step_geometry('123', 'orig')
        self.assertEqual(result['aggregate_geometry_summary']['indexed_feature_counts'], {'line': 2, 'pad': 4, 'arc': 1})
        self.assertEqual(result['aggregate_geometry_summary']['texts'], 1)
        self.assertEqual(result['aggregate_geometry_summary']['surfaces'], 3)
        self.assertEqual(result['successful_layers'], 2)


        with patch.object(server, 'get_step_info', return_value={'layers': ['top', 'bot']}), \
             patch.object(server, 'analyze_layer_features', side_effect=[
                 {'indexed_feature_counts': {'pad': 2}, 'text_records': [{}], 'surface_records': [{}], 'warnings': [], 'detail_warnings': []},
                 RuntimeError('INFO failed')]):
            result = server.query_step_geometry('123', 'orig')
        self.assertEqual(result['successful_layers'], 1)
        self.assertEqual(result['failed_layers'], 1)
        self.assertEqual(result['layers'][0]['geometry_summary']['texts'], 1)
        self.assertFalse(result['layers'][1]['success'])


        step = Mock()
        step.layers = {'good': Mock(), 'bad': Mock()}
        job = Mock()
        job.steps = {'orig': step}
        root = Mock()
        root.jobs = {'123': job}
        def analyze(job, step, layer, unit, mode):
            if layer == 'bad':
                raise RuntimeError('broken layer')
            return {'raw_lines': ['#1 #P ...'], 'features': []}
        with patch.object(server, '_get_root', return_value=root), patch.object(server, 'analyze_layer_features', side_effect=analyze):
            result = server.analyze_step_layers('123', 'orig')
            self.assertFalse(result['complete'])
            self.assertEqual(result['layers'][0]['error'], 'broken layer')
            self.assertEqual(len(result['layers']), 1)
            with self.assertRaisesRegex(ValueError, 'exceeds'):
                server.analyze_step_layers('123', 'orig', max_layers=1)

    def test_selected_layer_batch_freezes_input(self):
        root, job, step = Mock(), Mock(), Mock()
        step.layers = {'a': Mock(), 'b': Mock()}
        job.steps = {'orig': step}
        root.jobs = {'123': job}
        layers = ['a', 'b']
        def analyze(job, step, layer, unit, mode):
            layers[:] = ['bad']
            return {'layer_name': layer}
        with patch.object(server, '_get_root', return_value=root), patch.object(server, 'analyze_layer_features', side_effect=analyze):
            result = server.analyze_selected_layers('123', 'orig', layers)
        self.assertEqual(result['requested_layers'], ['a', 'b'])
        self.assertEqual([entry['layer'] for entry in result['layers']], ['a', 'b'])

    def test_selected_layers_stops_on_error(self):
        def analyze(job, step, layer, unit, mode):
            if layer == 'b':
                raise RuntimeError('bad layer')
            return {'layer_name': layer}
        root, job, step = Mock(), Mock(), Mock()
        step.layers = {'a': Mock(), 'b': Mock(), 'c': Mock()}
        job.steps = {'orig': step}
        root.jobs = {'123': job}
        with patch.object(server, '_get_root', return_value=root), patch.object(server, 'analyze_layer_features', side_effect=analyze) as analyze_mock:
            with self.assertRaisesRegex(ValueError, 'Layers not found'):
                server.analyze_selected_layers('123', 'orig', ['a', 'missing'])
            analyze_mock.assert_not_called()
            success = server.analyze_selected_layers('123', 'orig', ['c', 'a'])
            self.assertTrue(success['complete'])
            self.assertEqual([row['layer'] for row in success['layers']], ['c', 'a'])
            analyze_mock.reset_mock()
            result = server.analyze_selected_layers('123', 'orig', ['a', 'b', 'c'])
            self.assertFalse(result['complete'])
            self.assertEqual([row['layer'] for row in result['layers']], ['a', 'b'])
            self.assertEqual(analyze_mock.call_count, 2)
            with self.assertRaises(ValueError):
                server.analyze_selected_layers('123', 'orig', ['a', 'a'])

    def test_step_layer_summary_is_partial_on_failure(self):
        step = Mock()
        step.layers = {'a': Mock(), 'b': Mock(), 'c': Mock()}
        job = Mock()
        job.steps = {'orig': step}
        root = Mock()
        root.jobs = {'123': job}
        def analyze(job, step, layer, unit, mode):
            if layer == 'b':
                raise RuntimeError('read failed')
            return {'indexed_feature_counts': {'pad': 2, 'line': 3}, 'unknown_indexed_header_count': 4}
        with patch.object(server, '_get_root', return_value=root), patch.object(server, 'analyze_layer_features', side_effect=analyze):
            result = server.analyze_step_layers('123', 'orig')
        self.assertFalse(result['complete'])
        self.assertEqual(result['completed_layer_count'], 1)
        self.assertEqual(result['total_layer_count'], 3)
        self.assertEqual(result['indexed_feature_counts'], {'pad': 2, 'line': 3})
        self.assertEqual(result['unknown_indexed_header_count'], 4)

    def test_job_open_and_change_state_unknown_is_not_false(self):
        from GenesisInterface.GenesisClasses import Job
        job = Job.__new__(Job)
        job.name = '123'
        with patch.object(job, 'COM', return_value=0), patch.object(job, 'COMANS', 'yes\n', create=True):
            self.assertTrue(job.is_opened)
        with patch.object(job, 'COM', return_value=0), patch.object(job, 'COMANS', '', create=True):
            with self.assertRaisesRegex(RuntimeError, 'open state is unknown'):
                _ = job.is_opened
        with patch.object(job, 'DICT_INFO', return_value={'gIS_CHANGED': 'unknown'}):
            with self.assertRaisesRegex(RuntimeError, 'change state is unknown'):
                _ = job.is_changed
        with patch.object(job, 'DICT_INFO', return_value={'gIS_CHANGED': 'no'}):
            self.assertFalse(job.is_changed)

    def test_step_info_does_not_read_unbound_editor(self):
        step = Mock()
        step.layers = {'top': Mock()}
        step.net_list = []
        step.profile_limits_no_zero = {'x_min': 1, 'x_max': 2}
        job = Mock()
        job.steps = {'edit': step}
        root = Mock()
        root.jobs = {'123': job}
        with patch.object(server, '_get_root', return_value=root):
            result = server.get_step_info('123', 'edit')
        self.assertIsNone(result['unit'])
        self.assertEqual(result['profile_limits'], {'x_min': 1, 'x_max': 2})
        self.assertIn('verified editor group', result['warning'])

    def test_layer_info_reads_empty_property(self):
        layer = Mock()
        layer.isLayerEmpty = 'yes'
        step = Mock()
        step.layers = {'top': layer}
        job = Mock()
        job.steps = {'edit': step}
        root = Mock()
        root.jobs = {'test': job}
        with patch.object(server, '_get_root', return_value=root):
            result = server.get_layer_info('test', 'edit', 'top')
        self.assertEqual(result['is_empty'], 'yes')

    def test_info_exception_propagates(self):
        root = Mock()
        root.INFO.side_effect = OSError('missing output')
        with patch.object(server, '_get_root', return_value=root), self.assertRaisesRegex(server.GatewayTransportError, 'Gateway transport failed.*missing output'):
            server.run_genesis_info('-t root -d JOBS_LIST')


if __name__ == '__main__':
    unittest.main()
