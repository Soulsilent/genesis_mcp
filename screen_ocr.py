"""Windows virtual-desktop OCR using Windows PowerShell and WinRT.

Importing this module does not capture the screen. Call screen_ocr() explicitly.
"""
from __future__ import annotations

import argparse
import json
import math
import os
from pathlib import Path
import subprocess
import sys
import tempfile


class ScreenOcrError(RuntimeError):
    """The OCR subprocess failed or returned invalid data."""


def screen_ocr(language: str | None = None, timeout: float = 30.0) -> dict:
    """Return OCR text, language, virtual-screen bounds and word coordinates.

    Coordinates are virtual-desktop coordinates (the screen origin may be negative).
    Windows must have an interactive desktop and an appropriate OCR language.
    """
    if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not math.isfinite(timeout) or timeout <= 0:
        raise ValueError('timeout must be a positive finite number of seconds')
    if language is not None and (not isinstance(language, str) or not language or '\x00' in language):
        raise ValueError('language must be a nonempty language tag or None')
    script = Path(__file__).resolve().parent / 'genesis_ocr' / 'screen_ocr.ps1'
    if not script.is_file():
        raise ScreenOcrError(f'OCR script is missing: {script}')
    system_root = os.environ.get('SystemRoot')
    if not system_root:
        raise ScreenOcrError('SystemRoot is not set; Windows PowerShell cannot be located')
    powershell = Path(system_root) / 'System32' / 'WindowsPowerShell' / 'v1.0' / 'powershell.exe'
    try:
        template = script.read_text(encoding='utf-8')
        # Execute the template as an in-memory PowerShell command. This keeps
        # OCR enabled while avoiding a persisted unsigned .ps1 file.
        language_arg = '' if language is None else f" -Language {json.dumps(language)}"
        command = [str(powershell), '-NoLogo', '-NoProfile', '-NonInteractive', '-Command', f"& {{\n{template}\n}}{language_arg}"]
        completed = subprocess.run(command, capture_output=True, timeout=timeout, check=False)
    except subprocess.TimeoutExpired as exc:
        raise ScreenOcrError(f'OCR timed out after {timeout} seconds') from exc
    except OSError as exc:
        raise ScreenOcrError(f'Unable to start PowerShell: {exc}') from exc
    if completed.returncode != 0:
        detail = completed.stderr.decode('utf-8', errors='replace').strip()
        raise ScreenOcrError(f'PowerShell OCR failed (exit {completed.returncode})' + (f': {detail}' if detail else ''))
    try:
        result = json.loads(completed.stdout.decode('utf-8-sig'))
        if not isinstance(result, dict) or not isinstance(result.get('text'), str) or not isinstance(result.get('lines'), list) or not isinstance(result.get('bounds'), dict) or not isinstance(result.get('language'), str):
            raise ValueError('unexpected OCR response structure')
        return result
    except (UnicodeDecodeError, ValueError) as exc:
        raise ScreenOcrError(f'Invalid OCR JSON response: {exc}') from exc

def require_visible_genesis(ocr_result: dict, expected_job: str | None = None, expected_step: str | None = None) -> dict:
    """Reject an OCR capture that cannot prove Genesis is visible and targeted."""
    if not isinstance(ocr_result, dict) or not isinstance(ocr_result.get('text'), str):
        raise ScreenOcrError('invalid OCR result')
    text = ocr_result['text']
    if not text.strip():
        raise ScreenOcrError('Genesis window is not visible; do not minimize Genesis before using MCP')
    if expected_job and expected_job not in text:
        raise ScreenOcrError(f'visible Genesis screen does not show Job {expected_job}')
    if expected_step and expected_step not in text:
        raise ScreenOcrError(f'visible Genesis screen does not show Step {expected_step}')
    return {'visible': True, 'job_match': not expected_job or expected_job in text,
            'step_match': not expected_step or expected_step in text,
            'warning': 'Keep Genesis visible and not minimized during MCP operations; OCR is advisory.'}
def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description='OCR the Windows virtual desktop')
    parser.add_argument('--language', help='Installed Windows OCR language tag, e.g. en-US')
    parser.add_argument('--timeout', type=float, default=30.0, help='Timeout in seconds (default: 30)')
    args = parser.parse_args(argv)
    try:
        result = screen_ocr(args.language, args.timeout)
    except (ValueError, ScreenOcrError) as exc:
        print(str(exc), file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=True))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
