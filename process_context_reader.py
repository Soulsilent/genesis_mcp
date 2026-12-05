"""Read a Genesis Job/Step memory field from a stdlib-only process.

Why this file exists
--------------------
On some Windows hosts a process that imported psutil is denied
``PROCESS_VM_READ`` on unrelated processes such as ``get.exe``, even when it
runs elevated and even for the same PID that a *fresh* interpreter can read
without trouble (measured on the customer host: after ``import psutil``,
``OpenProcess(0x0410, get.exe)`` fails with WinError 5, while a plain
``ctypes`` process reads the field successfully). The Genesis MCP imports
psutil for its own discovery/verification work, so its own process cannot read
the live Job/Step — which is exactly why the open Job/Step used to look
"unreadable" while everything else worked.

The workaround is deliberately boring: ask a brand-new interpreter, which
imports only the standard library, to do the read and print JSON. Importing
anything third-party here would defeat the purpose, so this module must stay
standard-library only.

Usage as a script (JSON on stdout, exit code 0 even for a failed read):

    python process_context_reader.py <pid> <address-hex> [<address-hex> ...]
    {"pid": 30120, "fields": [{"address": 53630364, "value": "job", "error": null}]}
"""
from __future__ import annotations

import ctypes
import json
import subprocess
import sys
import tempfile
import time
from ctypes import wintypes

ACCESS_LEVELS = (0x1F0FFF, 0x0410, 0x0010)
READ_SIZE = 256
DEFAULT_TIMEOUT = 4.0
# A sandboxed parent can spawn this helper into the same denied token (or block
# its pipes), so a failed attempt is remembered briefly: repeating a multi-second
# stall for every tool call would be worse than falling back to explicit names.
_FAILED_UNTIL: dict[tuple[int, int], float] = {}
FAILURE_TTL = 60.0


def _kernel32():
    kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.ReadProcessMemory.argtypes = [wintypes.HANDLE, wintypes.LPCVOID, wintypes.LPVOID,
                                           ctypes.c_size_t, ctypes.POINTER(ctypes.c_size_t)]
    kernel32.ReadProcessMemory.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL
    return kernel32


def read_process_text(pid: int, address: int) -> tuple[str, str | None]:
    """Return ``(value, error)`` for one process memory field.

    Rights degrade from PROCESS_ALL_ACCESS to VM_READ so a partially restricted
    token still succeeds instead of reporting an empty Job/Step.
    """
    if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0:
        return '', f'invalid pid {pid!r}'
    if isinstance(address, bool) or not isinstance(address, int) or address <= 0:
        return '', f'invalid address {address!r}'
    kernel32 = _kernel32()
    handle = 0
    access = None
    for access in ACCESS_LEVELS:
        handle = kernel32.OpenProcess(access, False, pid)
        if handle:
            break
    if not handle:
        return '', f'OpenProcess({pid}) denied for every access level (WinError {ctypes.get_last_error()})'
    try:
        buffer = ctypes.create_string_buffer(READ_SIZE)
        read = ctypes.c_size_t()
        if not kernel32.ReadProcessMemory(handle, ctypes.c_void_p(address), buffer, READ_SIZE,
                                          ctypes.byref(read)):
            return '', f'ReadProcessMemory(0x{address:X}) failed (WinError {ctypes.get_last_error()})'
        if not read.value:
            return '', f'ReadProcessMemory(0x{address:X}) returned no bytes'
        raw = buffer.raw[:read.value]
        if b'\x00' not in raw:
            return '', f'no NUL-terminated text at 0x{address:X}'
        try:
            value = raw.split(b'\x00', 1)[0].decode('utf-8').strip()
        except UnicodeDecodeError:
            return '', f'bytes at 0x{address:X} are not UTF-8 text'
        if value and not value.isprintable():
            return '', f'bytes at 0x{address:X} are not a job/step name'
        # An empty string with no error means "readable, nothing open".
        return value, None
    finally:
        try:
            kernel32.CloseHandle(handle)
        except OSError:
            pass


def read_via_helper(pid: int, address: int, timeout: float = DEFAULT_TIMEOUT) -> tuple[str, str | None]:
    """Read one field from a fresh interpreter; ``('', reason)`` when that fails."""
    key = (int(pid), int(address))
    now = time.monotonic()
    retry_at = _FAILED_UNTIL.get(key)
    if retry_at is not None:
        if retry_at > now:
            return '', 'isolated read skipped after a recent failure'
        _FAILED_UNTIL.pop(key, None)
    if not sys.executable:
        return '', 'no interpreter is available for the isolated read'
    try:
        # Output goes to temporary files instead of pipes: a sandboxed parent may
        # not be allowed to exchange data over anonymous pipes.
        with tempfile.TemporaryFile('w+', encoding='utf-8') as out, \
                tempfile.TemporaryFile('w+', encoding='utf-8') as err:
            completed = subprocess.run(
                [sys.executable, str(__file__), str(int(pid)), hex(int(address))],
                stdout=out, stderr=err, text=True, timeout=timeout, check=False,
                stdin=subprocess.DEVNULL, cwd=None,
            )
            out.seek(0)
            stdout_text = out.read()
            err.seek(0)
            stderr_text = err.read()
    except (OSError, subprocess.TimeoutExpired) as exc:
        _FAILED_UNTIL[key] = now + FAILURE_TTL
        return '', f'isolated context read failed to start: {exc}'
    if completed.returncode != 0:
        _FAILED_UNTIL[key] = now + FAILURE_TTL
        detail = (stderr_text or '').strip().splitlines()
        return '', f'isolated context read exited {completed.returncode}' + (f': {detail[-1]}' if detail else '')
    try:
        payload = json.loads(stdout_text or '{}')
        field = payload['fields'][0]
    except (ValueError, KeyError, IndexError, TypeError):
        _FAILED_UNTIL[key] = now + FAILURE_TTL
        return '', 'isolated context read returned an invalid response'
    if field.get('error') is None:
        # Success — the value may legitimately be empty ("nothing open").
        return str(field.get('value') or ''), None
    _FAILED_UNTIL[key] = now + FAILURE_TTL
    return '', str(field.get('error'))


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if not args:
        print(json.dumps({'error': 'usage: process_context_reader.py <pid> <address> [<address> ...]'}))
        return 2
    try:
        pid = int(args[0], 0)
        addresses = [int(item, 0) for item in args[1:]]
    except ValueError as exc:
        print(json.dumps({'error': f'invalid argument: {exc}'}))
        return 2
    fields = []
    for address in addresses:
        value, error = read_process_text(pid, address)
        fields.append({'address': address, 'value': value, 'error': error})
    print(json.dumps({'pid': pid, 'fields': fields}, ensure_ascii=True))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
