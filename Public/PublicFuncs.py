"""Minimal environment helpers used by the bundled Genesis interface."""
from __future__ import annotations
import ctypes
import os
import pathlib
import tempfile
import json
from ctypes import wintypes
from typing import List, Tuple

# psutil is imported lazily on purpose. On the customer Windows host a process
# that has imported psutil loses PROCESS_VM_READ on get.exe (WinError 5), and the
# denial is inherited by child processes, so importing it at module level would
# break the Job/Step memory read for every caller of this module.

PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
PROCESS_ALL_ACCESS = 0x1F0FFF
PROCESS_QUERY_INFORMATION_VM_READ = 0x0410
PROCESS_VM_READ = 0x0010
STILL_ACTIVE = 259
ERROR_INVALID_PARAMETER = 87


def IS_WINDOWS() -> bool:
    return os.name == "nt"
def TMP_DIR() -> str:
    return os.environ.get("GENESIS_TMP_DIR", tempfile.gettempdir())
def PROJECT_ROOT_DIRECTORY() -> str:
    return str(pathlib.Path(__file__).resolve().parents[1]).replace("\\", "/")
def is_dev_mode() -> bool:
    return False
def GATEWAY(isGenesis: bool = True) -> str:
    # GENESIS_EDIR is the name used by the Genesis launch environment while
    # GENESIS_HOME is used by the MCP configuration.  Accept both so callers
    # do not have to start from the Genesis installation directory.
    home = os.environ.get("GENESIS_EDIR") or os.environ.get("GENESIS_HOME")
    if not home:
        # Direct users of GenesisInterface (not only the MCP server) should be
        # able to connect after configure_genesis, even when their process was
        # launched from an unrelated working directory.
        appdata = pathlib.Path(os.environ.get("APPDATA", pathlib.Path.home() / "AppData" / "Roaming"))
        config_path = appdata / "Genesis CAM MCP" / "config.json"
        try:
            config = json.loads(config_path.read_text(encoding="utf-8-sig"))
            if isinstance(config, dict):
                home = config.get("installation_path")
        except (OSError, ValueError, TypeError):
            home = None
    if not home:
        raise RuntimeError("Genesis installation path is not configured.")
    executable = "gateway.exe" if IS_WINDOWS() else "gateway"
    gateway = pathlib.Path(home).expanduser().resolve() / "misc" / executable
    if not gateway.is_file():
        raise FileNotFoundError(f"Genesis Gateway not found: {gateway}")
    return str(gateway)
def GENESIS_PROCESS_NAME_LIST() -> List[str]:
    return ["get.exe"] if IS_WINDOWS() else ["gt", "InCAMPro"]
def _version_addresses() -> Tuple[int, int]:
    version = os.environ.get("GENESIS_VERSION")
    if not version:
        raise RuntimeError("Genesis version is not configured.")
    from GenesisAddress import get_address
    jobs, steps = get_address()
    try:
        return int(jobs[f"JOB_{version}"], 16), int(steps[f"STEP_{version}"], 16)
    except KeyError as exc:
        raise ValueError(f"No complete memory address mapping for Genesis {version}.") from exc
def JOB_ADDRESS() -> int:
    return _version_addresses()[0]
def STEP_ADDRESS() -> int:
    return _version_addresses()[1]
def get_pid_list() -> List[int]:
    import psutil  # lazy: see the module docstring
    process_names = set(GENESIS_PROCESS_NAME_LIST())
    return [
        int(process.pid)
        for process in psutil.process_iter(["name"])
        if process.info.get("name") in process_names
    ]
def _kernel32() -> ctypes.WinDLL:
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL
    kernel32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    kernel32.GetExitCodeProcess.restype = wintypes.BOOL
    kernel32.QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE, wintypes.DWORD,
                                                    wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)]
    kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL
    return kernel32


def open_process_for_read(pid: int):
    """Open *pid* for memory reads, degrading to the narrowest usable rights.

    A sandboxed or restricted-token host is routinely denied PROCESS_ALL_ACCESS
    while still being allowed PROCESS_QUERY_INFORMATION|VM_READ, so callers must
    not treat the first failure as "process gone".
    """
    if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0:
        raise ValueError("pid must be a positive process id")
    kernel32 = _kernel32()
    for access in (PROCESS_ALL_ACCESS, PROCESS_QUERY_INFORMATION_VM_READ, PROCESS_VM_READ):
        handle = kernel32.OpenProcess(access, False, pid)
        if handle:
            return kernel32, handle, access
    return None, None, None


def list_windows() -> List[tuple]:
    """List top-level windows as (hwnd, pid, title, visible).

    Backed by user32.EnumWindows rather than process enumeration: a
    restricted-token host may be unable to enumerate get.exe while the desktop
    window list stays readable, and Genesis window titles carry evidence about
    which process owns the session.
    """
    if not IS_WINDOWS():
        return []
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    user32.EnumWindows.argtypes = [WNDENUMPROC, wintypes.LPARAM]
    user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
    user32.GetWindowTextLengthW.restype = ctypes.c_int
    user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user32.IsWindowVisible.argtypes = [wintypes.HWND]
    rows = []

    @WNDENUMPROC
    def _collect(hwnd, lparam):
        pid = wintypes.DWORD(0)
        try:
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            length = user32.GetWindowTextLengthW(hwnd)
            if length > 0:
                buffer = ctypes.create_unicode_buffer(length + 1)
                if user32.GetWindowTextW(hwnd, buffer, length + 1):
                    title = buffer.value
                    if title:
                        rows.append((int(hwnd), int(pid.value), title,
                                     bool(user32.IsWindowVisible(hwnd))))
        except OSError:
            pass
        return True

    if not user32.EnumWindows(_collect, 0):
        raise OSError(ctypes.get_last_error(), "EnumWindows failed")
    return rows


def probe_process(pid: int) -> dict:
    """Return cheap liveness evidence for one PID.

    Enumeration (psutil/WMI/tasklist) can hide a Genesis process under a
    restricted token, and a crashed process object stays openable while another
    process keeps a handle to it. Only OpenProcess plus GetExitCodeProcess
    separates "still running" from "already exited" in that situation, and both
    work with PROCESS_QUERY_LIMITED_INFORMATION alone.
    """
    if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0:
        raise ValueError("pid must be a positive process id")
    result = {"pid": pid, "alive": None, "exit_code": None, "image_path": None,
              "source": "unavailable", "error": None}
    if not IS_WINDOWS():
        import psutil  # lazy: see the module docstring
        try:
            process = psutil.Process(pid)
            result["alive"] = bool(process.is_running())
            result["source"] = "psutil"
            try:
                result["image_path"] = process.exe()
            except (psutil.Error, OSError):
                pass
        except psutil.NoSuchProcess:
            result["alive"] = False
            result["source"] = "psutil: no such process"
        except psutil.Error as exc:
            result["error"] = str(exc)
        return result

    kernel32 = _kernel32()
    handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        error = ctypes.get_last_error()
        result["error"] = error
        if error == ERROR_INVALID_PARAMETER:
            result["alive"] = False
            result["source"] = "OpenProcess: no such process"
        return result
    try:
        exit_code = wintypes.DWORD()
        if kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code)):
            result["exit_code"] = int(exit_code.value)
            result["alive"] = int(exit_code.value) == STILL_ACTIVE
            result["source"] = "OpenProcess/GetExitCodeProcess"
        # PROCESS_NAME_WIN32_PATH (1) resolves paths that flag 0 refuses for a
        # process object that is still shared by another handle.
        for flags in (1, 0):
            buffer = ctypes.create_unicode_buffer(1024)
            size = wintypes.DWORD(1024)
            if kernel32.QueryFullProcessImageNameW(handle, flags, buffer, ctypes.byref(size)):
                result["image_path"] = buffer.value
                break
    finally:
        kernel32.CloseHandle(handle)
    return result


def is_incampro(pid: int | None = None) -> bool:
    return os.environ.get("CAT_SYS") == "incam"
def getGenesisErrs() -> str:
    home = os.environ.get("GENESIS_HOME")
    if not home:
        return ""
    error_file = pathlib.Path(home) / "all" / "errs" / "ALL_ERRS"
    try:
        return error_file.read_text(encoding="latin-1")
    except OSError:
        return ""
