import contextlib
import io
import json
import subprocess
import unittest
from unittest.mock import patch

import screen_ocr


DATA = {'text': '你好', 'language': 'zh-CN', 'bounds': {'x': -100, 'y': 0, 'width': 200, 'height': 100}, 'lines': [{'text': '你好', 'words': [{'text': '你好', 'x': -90, 'y': 2, 'width': 20, 'height': 10}]}]}


class ScreenOcrTests(unittest.TestCase):
    def test_require_visible_genesis_rejects_minimized_or_wrong_target(self):
        with self.assertRaisesRegex(screen_ocr.ScreenOcrError, 'not visible'):
            screen_ocr.require_visible_genesis({'text': ''})
        with self.assertRaisesRegex(screen_ocr.ScreenOcrError, 'does not show Job'):
            screen_ocr.require_visible_genesis({'text': 'Genesis Step: orig'}, '123', 'orig')
        with self.assertRaisesRegex(screen_ocr.ScreenOcrError, 'does not show Step'):
            screen_ocr.require_visible_genesis({'text': 'Genesis Job: 123'}, '123', 'orig')
        result = screen_ocr.require_visible_genesis({'text': 'Genesis Job: 123 Step: orig'}, '123', 'orig')
        self.assertTrue(result['visible'])
        self.assertTrue(result['job_match'])
        self.assertTrue(result['step_match'])


        import server
        with patch.dict('os.environ', {'GENESIS_MCP_SCREEN_OCR': '0'}), patch('screen_ocr.screen_ocr') as capture:
            with self.assertRaisesRegex(RuntimeError, 'disabled'):
                server.read_screen_ocr()
            capture.assert_not_called()

    @patch('screen_ocr.subprocess.run')
    def test_success_utf8_and_arguments(self, run):
        run.return_value = subprocess.CompletedProcess([], 0, json.dumps(DATA, ensure_ascii=False).encode(), b'')
        self.assertEqual(screen_ocr.screen_ocr('zh-CN', 8), DATA)
        args, kw = run.call_args
        self.assertTrue(args[0][0].lower().endswith('powershell.exe'))
        self.assertIn('-Command', args[0])
        self.assertNotIn('-File', args[0])
        self.assertNotIn('Bypass', args[0])
        self.assertIn('-Language "zh-CN"', args[0][-1])
        self.assertIn('-NoProfile', args[0])
        self.assertEqual(kw['timeout'], 8)
        self.assertTrue(kw['capture_output'])

    @patch('screen_ocr.subprocess.run')
    def test_errors(self, run):
        run.side_effect = subprocess.TimeoutExpired('powershell.exe', 1)
        with self.assertRaisesRegex(screen_ocr.ScreenOcrError, 'timed out'):
            screen_ocr.screen_ocr(timeout=1)
        run.side_effect = OSError('not found')
        with self.assertRaisesRegex(screen_ocr.ScreenOcrError, 'not found'):
            screen_ocr.screen_ocr()
        run.side_effect = None
        run.return_value = subprocess.CompletedProcess([], 2, b'', b'Execution policy restricts scripts')
        with self.assertRaisesRegex(screen_ocr.ScreenOcrError, 'Execution policy'):
            screen_ocr.screen_ocr()
        run.return_value = subprocess.CompletedProcess([], 2, b'', b'failure')
        with self.assertRaisesRegex(screen_ocr.ScreenOcrError, 'failure'):
            screen_ocr.screen_ocr()
        for data in (b'noise\n{}', b'[]', b'\xff', b'{}'):
            run.return_value = subprocess.CompletedProcess([], 0, data, b'')
            with self.subTest(data=data), self.assertRaisesRegex(screen_ocr.ScreenOcrError, 'Invalid OCR JSON'):
                screen_ocr.screen_ocr()

    @patch('screen_ocr.subprocess.run')
    def test_validation_does_not_start_process(self, run):
        for timeout in (0, -1, float('inf'), float('nan'), True):
            with self.subTest(timeout=timeout), self.assertRaises(ValueError):
                screen_ocr.screen_ocr(timeout=timeout)
        for language in ('', '\0', 4):
            with self.subTest(language=language), self.assertRaises(ValueError):
                screen_ocr.screen_ocr(language=language)
        run.assert_not_called()

    @patch('screen_ocr.screen_ocr', return_value=DATA)
    def test_cli_json_only(self, ocr):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            self.assertEqual(screen_ocr.main(['--language', 'zh-CN', '--timeout', '4']), 0)
        self.assertEqual(json.loads(out.getvalue()), DATA)
        self.assertEqual(err.getvalue(), '')
        ocr.assert_called_once_with('zh-CN', 4)

    @patch('screen_ocr.screen_ocr', side_effect=screen_ocr.ScreenOcrError('broken'))
    def test_cli_failure_stderr_only(self, ocr):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            self.assertEqual(screen_ocr.main([]), 1)
        self.assertEqual(out.getvalue(), '')
        self.assertIn('broken', err.getvalue())


if __name__ == '__main__':
    unittest.main()
