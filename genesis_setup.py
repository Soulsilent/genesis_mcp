from __future__ import annotations

import ctypes
import importlib.metadata
import json
import os
import platform
import re
import tempfile
from ctypes import wintypes
from pathlib import Path
from typing import Any

from GenesisAddress import get_address


REQUIRED_DISTRIBUTIONS = {
    "mcp": "mcp",
    "psutil": "psutil",
    "asq": "asq",
}


def _legacy_config_path() -> Path:
    if os.name == "nt":
        base = Path(os.environ.get("APPDATA", Path.home() / "AppData" / "Roaming"))
    else:
        base = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config"))
    return base / "Genesis CAM MCP" / "config.json"


def _override_config_path() -> Path | None:
    override = os.environ.get("GENESIS_MCP_CONFIG")
    if override:
        return Path(override).expanduser()
    return None


def _directory_writable(directory: Path) -> bool:
    """Probe a directory with a plain open/create probe.

    Uses builtin ``open`` rather than ``tempfile.mkstemp``: a sandboxed or
    redirected profile can hang (not fail) on exclusive-create, which used to
    block the whole Genesis tool chain inside ``save_config``.
    """
    probe = directory / f'.genesis-write-probe-{os.getpid()}'
    try:
        directory.mkdir(parents=True, exist_ok=True)
        with open(probe, 'w', encoding='utf-8') as stream:
            stream.write('probe')
        return True
    except OSError:
        return False
    finally:
        try:
            probe.unlink()
        except OSError:
            pass


def _fallback_config_dir() -> Path:
    return Path(__file__).resolve().parent / 'workspace'


def _writable_config_path() -> Path:
    """Return the first writable candidate for persisting configuration.

    A host process may run with a restricted profile where ``%APPDATA%`` is not
    writable (for example a sandboxed MCP child): fall back to the project
    workspace, then to the temporary directory.
    """
    override = _override_config_path()
    if override is not None:
        return override
    candidates = [
        _legacy_config_path(),
        _fallback_config_dir() / 'config.json',
        Path(tempfile.gettempdir()) / 'GenesisCAMMCP' / 'config.json',
    ]
    for candidate in candidates:
        if _directory_writable(candidate.parent):
            return candidate
    return candidates[0]


def _config_path() -> Path:
    """Path used for reading configuration.

    Prefers an explicit override, then a file in the first writable location
    (so a sandbox fallback that was just written is honoured), then a legacy
    ``%APPDATA%`` file written by an earlier unrestricted run.
    """
    override = _override_config_path()
    if override is not None:
        return override
    writable = _writable_config_path()
    if writable.is_file():
        return writable
    legacy = _legacy_config_path()
    if legacy.is_file():
        return legacy
    return writable


def _atomic_write_json(path: Path, payload: dict[str, Any]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f'config-{os.getpid()}-{os.urandom(4).hex()}.tmp')
    try:
        with open(temporary, 'w', encoding='utf-8') as stream:
            json.dump(payload, stream, ensure_ascii=False, indent=2)
        os.replace(temporary, path)
    except Exception:
        try:
            os.unlink(temporary)
        except OSError:
            pass
        raise
    return path


def discover_installations(roots: list[str | os.PathLike[str]] | None = None) -> list[dict[str, str]]:
    """Find Genesis installation roots and infer supported versions from eNNN names.

    Scans only common install roots unless callers provide roots explicitly; it
    never recursively walks an entire drive. Ambiguous/unsupported candidates
    are reported with a warning and are not silently selected.
    """
    if roots is None:
        roots = [Path('C:/genesis'), Path('C:/InCAM'), Path('D:/genesis'), Path('D:/InCAM')]
    candidates: dict[str, dict[str, str]] = {}
    for raw_root in roots:
        root = Path(raw_root).expanduser()
        if not root.is_dir():
            continue
        # A root can itself be a version directory (e105) or a parent containing
        # only immediate eNNN children. Avoid deep/slow filesystem crawls.
        possible = [root]
        try:
            possible.extend(child for child in root.iterdir() if child.is_dir() and child.name.casefold().startswith('e'))
        except OSError:
            continue
        for home in possible:
            gateway = home / 'misc' / ('gateway.exe' if os.name == 'nt' else 'gateway')
            if not gateway.is_file():
                continue
            match = __import__('re').fullmatch(r'e(\d{2,3})([a-zA-Z]\d*)?', home.name, __import__('re').IGNORECASE)
            if not match:
                continue
            digits, suffix = match.groups()
            if len(digits) == 3:
                version = f'{digits[:-1]}.{digits[-2:]}'
            elif len(digits) > 3:
                version = f'{digits[:-2]}.{digits[-2:]}'
            else:
                version = f'{digits[:-1] or "0"}.{digits[-1:]}'
            if suffix:
                version += suffix.lower()
            address_map = get_address()
            if f'JOB_{version}' not in address_map[0] or f'STEP_{version}' not in address_map[1]:
                candidates[str(home.resolve())] = {'installation_path': str(home.resolve()), 'version': version,
                    'warning': 'Version inferred from directory name but not supported by the address map.'}
            else:
                candidates[str(home.resolve())] = {'installation_path': str(home.resolve()), 'version': version}
    return list(candidates.values())


def load_config() -> dict[str, str]:
    path = _config_path()
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        return {}
    except (OSError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"Cannot read Genesis MCP configuration at {path}: {exc}") from exc
    if not isinstance(data, dict):
        raise RuntimeError(f"Invalid Genesis MCP configuration at {path}.")
    allowed = {'installation_path', 'version', 'pid'}
    if any(key not in allowed for key in data) or any(not isinstance(key, str) or not isinstance(value, str) for key, value in data.items()):
        raise RuntimeError(f"Invalid Genesis MCP configuration at {path}: expected string fields only.")
    if 'pid' in data:
        try:
            if int(data['pid']) <= 0:
                raise ValueError
        except (TypeError, ValueError):
            raise RuntimeError(f"Invalid Genesis MCP configuration at {path}: pid must be positive.")
    return data


def save_config(installation_path: str, version: str) -> Path:
    home = Path(installation_path).expanduser().resolve()
    if not home.is_dir():
        raise FileNotFoundError(f"Genesis installation directory does not exist: {home}")

    jobs, steps = get_address()
    # The supplied table contains conflicting duplicate entries for 2.07b2.
    # Do not guess which build the user runs.
    if version == '2.07b2':
        raise ValueError('Version 2.07b2 has conflicting memory addresses; obtain an authoritative mapping before use.')
    job_key, step_key = f"JOB_{version}", f"STEP_{version}"
    if job_key not in jobs or step_key not in steps:
        supported = sorted({key.removeprefix("JOB_") for key in jobs} & {key.removeprefix("STEP_") for key in steps})
        raise ValueError(f"Unsupported Genesis version {version!r}. Supported versions: {', '.join(supported)}")

    gateway = home / "misc" / ("gateway.exe" if os.name == "nt" else "gateway")
    if not gateway.is_file():
        raise FileNotFoundError(f"Genesis Gateway was not found at the supplied installation path: {gateway}")

    path = _writable_config_path()
    payload = {"installation_path": str(home), "version": version}
    return _atomic_write_json(path, payload)


def apply_config(config: dict[str, str] | None = None) -> dict[str, str]:
    if config is None:
        config = load_config()
    home = config.get("installation_path")
    version = config.get("version")
    if home and version:
        os.environ["GENESIS_HOME"] = home
        os.environ["GENESIS_VERSION"] = version
    return config


def save_pid(pid: int) -> None:
    config = load_config()
    if not config:
        raise RuntimeError("Genesis installation path and version are not configured.")
    if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0:
        raise ValueError('pid must be a positive integer')
    config["pid"] = str(pid)
    return _atomic_write_json(_writable_config_path(), config)


def check_python_environment() -> dict[str, Any]:
    packages = {}
    for name, distribution in REQUIRED_DISTRIBUTIONS.items():
        try:
            version = importlib.metadata.version(distribution)
            packages[name] = {"installed": True, "version": version}
        except importlib.metadata.PackageNotFoundError:
            packages[name] = {"installed": False, "version": None}
    return {
        "python_executable": str(Path(os.sys.executable).resolve()),
        "python_version": platform.python_version(),
        "platform": platform.platform(),
        "packages": packages,
        "ready": all(item["installed"] for item in packages.values()),
    }


def _version_from_installation_path(path: str) -> str | None:
    import re
    name = Path(path).name
    match = re.fullmatch(r'e(\d{2,3})([a-zA-Z]\d*)?', name, re.IGNORECASE)
    if not match:
        return None
    digits, suffix = match.groups()
    version = f'{digits[:-1]}.{digits[-2:]}' if len(digits) == 3 else f'{digits[:-1] or "0"}.{digits[-1:]}'
    return version + (suffix.lower() if suffix else '')


def _windows_image_path(device_path: str) -> str | None:
    """Translate an NT device path (\\Device\\HarddiskVolumeN\\...) to a DOS path."""
    if not device_path:
        return None
    if device_path.startswith('\\\\?\\') or (len(device_path) > 1 and device_path[1] == ':'):
        return device_path
    try:
        kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)
        kernel32.QueryDosDeviceW.argtypes = [wintypes.LPCWSTR, wintypes.LPWSTR, wintypes.DWORD]
    except OSError:
        return None
    for letter in 'ABCDEFGHIJKLMNOPQRSTUVWXYZ':
        drive = f'{letter}:'
        buffer = ctypes.create_unicode_buffer(1024)
        if not kernel32.QueryDosDeviceW(drive, buffer, 1024):
            continue
        target = buffer.value
        if target and device_path.casefold().startswith(target.casefold()):
            return drive + device_path[len(target):]
    return None


_WINDOW_PID_PATTERN = re.compile(r'pid:\s*(\d{1,7})', re.IGNORECASE)


def discover_instances_from_windows(*, window_factory=None, probe_factory=None) -> list[dict[str, Any]]:
    """Find running Genesis PIDs from the desktop window list.

    Process enumeration (psutil/WMI/tasklist) can be blind under a restricted
    token while the window list remains readable. Evidence used here:
    - the window's owning process, when that process really is get.exe;
    - a ``pid:<n>`` field in the title (Genesis under an X server names its
      client PID there), verified by the same image check.
    Only a live process whose image ends with get.exe is reported.
    """
    if window_factory is None:
        from Public import PublicFuncs
        window_factory = PublicFuncs.list_windows
    if probe_factory is None:
        probe_factory = probe_process
    found: dict[int, dict[str, Any]] = {}
    try:
        windows = window_factory()
    except Exception:
        return []
    for entry in windows:
        try:
            _hwnd, owner_pid, title, _visible = entry
        except (TypeError, ValueError):
            continue
        candidates = [('window owner', owner_pid)]
        match = _WINDOW_PID_PATTERN.search(str(title or ''))
        if match:
            candidates.append(('window title pid', int(match.group(1))))
        for source, pid in candidates:
            if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0 or pid in found:
                continue
            try:
                probe = probe_factory(pid)
            except Exception:
                continue
            if not isinstance(probe, dict) or probe.get('alive') is not True:
                continue
            image = str(probe.get('image_path') or '')
            if not image.casefold().endswith('get.exe'):
                continue
            dos_path = _windows_image_path(image)
            home = None
            version = None
            if dos_path:
                exe_path = Path(dos_path)
                if exe_path.parent.name.casefold() == 'get':
                    home = str(exe_path.parent.parent)
                    version = _version_from_installation_path(home)
            found[pid] = {'pid': pid, 'image_path': dos_path or image, 'window_title': str(title),
                          'source': source, 'installation_path': home, 'version': version}
    return list(found.values())


def list_running_instances() -> list[dict[str, Any]]:
    if os.name != "nt":
        raise RuntimeError("Genesis memory-address instance discovery is currently supported on Windows only.")

    config = apply_config()
    jobs, steps = get_address()
    import psutil

    process_names = {"get.exe"}
    instances = []
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.ReadProcessMemory.argtypes = [
        wintypes.HANDLE,
        wintypes.LPCVOID,
        wintypes.LPVOID,
        ctypes.c_size_t,
        ctypes.POINTER(ctypes.c_size_t),
    ]
    kernel32.ReadProcessMemory.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL

    for process in psutil.process_iter(["pid", "name", "exe"]):
        if (process.info.get("name") or "").casefold() not in process_names:
            continue
        pid = int(process.info["pid"])
        executable = process.info.get('exe')
        inferred_home = None
        inferred_version = None
        if executable:
            exe_path = Path(executable)
            # Standard installations place get.exe in <home>/get/get.exe.
            candidate_home = exe_path.parent.parent
            inferred_version = _version_from_installation_path(str(candidate_home))
            if inferred_version:
                inferred_home = str(candidate_home.resolve())
        version = inferred_version or config.get('version')
        home = inferred_home or config.get('installation_path')
        source = 'process executable path' if inferred_version and inferred_home else 'configured installation'
        if not version or version == '2.07b2':
            instances.append({'pid': pid, 'job': '', 'step': '', 'installation_path': home,
                              'version': version, 'source': source,
                              'warning': 'Cannot safely infer a supported Genesis version; configure the exact installation and version.'})
            continue
        job_key, step_key = f'JOB_{version}', f'STEP_{version}'
        if job_key not in jobs or step_key not in steps:
            instances.append({'pid': pid, 'job': '', 'step': '', 'installation_path': home,
                              'version': version, 'source': source,
                              'warning': f'No supported JOB/STEP address mapping for inferred Genesis version {version}.'})
            continue
        if not home:
            instances.append({'pid': pid, 'job': '', 'step': '', 'version': version,
                              'source': source, 'warning': 'Genesis installation path is unknown; configure it before connecting.'})
            continue
        gateway = Path(home) / 'misc' / ('gateway.exe' if os.name == 'nt' else 'gateway')
        if not gateway.is_file():
            instances.append({'pid': pid, 'job': '', 'step': '', 'installation_path': home,
                              'version': version, 'source': source,
                              'warning': f'Gateway executable not found: {gateway}'})
            continue
        job_address = int(jobs[job_key], 16)
        step_address = int(steps[step_key], 16)
        handle = _open_process_for_context(kernel32, pid)
        if not handle:
            instances.append({'pid': pid, 'job': '', 'step': '', 'installation_path': home,
                              'version': version, 'source': source,
                              'warning': 'Process memory could not be opened; Job/Step are unknown.'})
            continue
        try:
            job = _read_process_text(kernel32, handle, job_address)
            step = _read_process_text(kernel32, handle, step_address)
            instance = {'pid': pid, 'job': job, 'step': step, 'installation_path': home,
                        'version': version, 'source': source}
            if not job and not step:
                instance['warning'] = 'Job/Step are empty or unreadable; process existence does not prove editor context.'
            instances.append(instance)
        finally:
            kernel32.CloseHandle(handle)
    return instances


def probe_process(pid: int) -> dict[str, Any]:
    """Liveness evidence for one PID (delegates to the bundled wrapper helper).

    Enumeration-based checks (psutil/WMI/tasklist) can miss a Genesis process
    under a restricted token, while a crashed process object stays openable
    while another process still holds a handle to it. OpenProcess plus
    GetExitCodeProcess covers both cases without process enumeration.
    """
    from Public import PublicFuncs

    return PublicFuncs.probe_process(pid)


def _read_process_field(kernel32: Any, handle: Any, address: int) -> tuple[str, str | None]:
    """Read one text field, keeping "failed read" separate from "empty field".

    An empty string with ``error is None`` means the read succeeded and Genesis
    simply has nothing open (no Job, or a Job without a Step). That distinction
    matters: reporting "unreadable" for "nothing open" sends users chasing a
    permissions problem that does not exist.
    """
    buffer = ctypes.create_string_buffer(256)
    read = ctypes.c_size_t()
    if not kernel32.ReadProcessMemory(handle, ctypes.c_void_p(address), buffer, 256, ctypes.byref(read)):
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
        return '', f'bytes at 0x{address:X} are not a Job/Step name'
    return value, None


def _read_context_field(pid: int, address: int) -> tuple[str, str | None]:
    """Read one Job/Step field, with a psutil-free helper as the second attempt."""
    kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.ReadProcessMemory.argtypes = [wintypes.HANDLE, wintypes.LPCVOID, wintypes.LPVOID,
                                           ctypes.c_size_t, ctypes.POINTER(ctypes.c_size_t)]
    kernel32.ReadProcessMemory.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL
    direct_error = None
    handle = _open_process_for_context(kernel32, pid)
    if handle:
        try:
            value, error = _read_process_field(kernel32, handle, address)
        finally:
            kernel32.CloseHandle(handle)
        if error is None:
            return value, None  # readable — possibly empty
        direct_error = error
    else:
        direct_error = 'OpenProcess was denied for every access level'
    # A host process that imported psutil can lose PROCESS_VM_READ on get.exe
    # (measured on the customer host); a fresh stdlib-only interpreter still reads it.
    try:
        from process_context_reader import read_via_helper
    except Exception:
        return '', direct_error
    value, error = read_via_helper(pid, address)
    if error is None:
        return value, None
    return '', f'{direct_error}; isolated read: {error}' if error else direct_error


def verify_get_exe_pid(pid: int) -> dict[str, Any]:
    """Verify that *pid* is a running get.exe, tolerating a restricted token.

    Liveness comes from OpenProcess/GetExitCodeProcess plus the image path, not
    from psutil: enumeration can hide get.exe under a restricted token, a crashed
    process object stays openable while another process holds a handle to it, and
    — measured on the customer host — the mere act of importing psutil in this process
    makes the OS deny PROCESS_VM_READ on get.exe, which would break the Job/Step
    read later. A truly exited PID must be reported as exited instead of being
    attached, because a Gateway to a dead Genesis only produces timeouts.
    """
    if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0:
        raise ValueError('pid must be a positive integer')
    if os.name == 'nt':
        probe = probe_process(pid)
        exit_code = probe.get('exit_code')
        if probe.get('alive') is False:
            detail = f' (exit code {exit_code})' if exit_code is not None else ''
            raise ValueError(
                f'PID {pid} has exited{detail}: it can no longer host a Genesis session; '
                'start Genesis and use the current get.exe PID')
        if probe.get('alive') is not True:
            raise ValueError(f'PID {pid} is unavailable: process liveness could not be verified '
                             f'({probe.get("error")})')
        image = probe.get('image_path') or ''
        if image and not image.casefold().endswith('get.exe'):
            raise ValueError(f'PID {pid} is not a running get.exe (image: {image})')
        return {'pid': pid,
                'source': 'OpenProcess/GetExitCodeProcess verified get.exe process' if image
                          else 'OpenProcess/GetExitCodeProcess liveness only; image name unavailable',
                'image_path': image or None}
    import psutil
    process = psutil.Process(pid)
    if not process.is_running() or (process.name() or '').casefold() not in {'get', 'gt', 'incampro'}:
        raise ValueError(f'PID {pid} is not a running Genesis process')
    return {'pid': pid, 'source': 'psutil verified Genesis process',
            'create_time': process.create_time()}


def inspect_instance_context(pid: int, *, process_factory=None, instances_factory=None) -> dict[str, Any]:
    """Read a selected PID's configured Job/Step memory fields, without a Gateway.

    These fields are process-level observations, not a group-to-window mapping.
    The default path never imports psutil (see ``verify_get_exe_pid``); callers
    that already hold a process object may pass ``process_factory`` to keep the
    extra identity check.
    """
    if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0:
        raise ValueError('pid must be a positive integer')
    if process_factory is not None:
        try:
            selected = process_factory(pid)
            creation_time = selected.create_time()
            process_name = selected.name()
        except Exception as exc:
            raise ValueError(f'PID {pid} is no longer available: {exc}') from exc
        try:
            current = process_factory(pid)
            if current.create_time() != creation_time or current.name() != process_name:
                raise ValueError(f'PID {pid} changed identity during context inspection')
        except ValueError:
            raise
        except Exception as exc:
            raise ValueError(f'PID {pid} changed identity during context inspection: {exc}') from exc
    else:
        probe = probe_process(pid)
        exit_code = probe.get('exit_code')
        if probe.get('alive') is False:
            detail = f' (exit code {exit_code})' if exit_code is not None else ''
            raise ValueError(f'PID {pid} has exited{detail}; it no longer hosts a Genesis session')
        if probe.get('alive') is not True:
            raise ValueError(f'PID {pid} is no longer available: {probe.get("error")}')
    instance = None
    if instances_factory is not None:
        instance = next((item for item in instances_factory() if item['pid'] == pid), None)
    read_errors: list[str] = []
    if instance is None:
        # A selected PID is authoritative for this read; process snapshots can race.
        config = apply_config()
        if config.get('version') == '2.07b2':
            raise ValueError('Version 2.07b2 has conflicting memory addresses; obtain an authoritative mapping before use.')
        jobs, steps = get_address()
        try:
            job_address = int(jobs[f"JOB_{config['version']}"], 16)
            step_address = int(steps[f"STEP_{config['version']}"], 16)
        except (KeyError, TypeError) as exc:
            raise ValueError(f'PID {pid} memory context could not be read: {exc}') from exc
        job, job_error = _read_context_field(pid, job_address)
        step, step_error = _read_context_field(pid, step_address)
        instance = {
            'pid': pid, 'job': job, 'step': step,
            'job_state': 'open' if job else ('unreadable' if job_error else 'empty'),
            'step_state': 'open' if step else ('unreadable' if step_error else 'empty'),
            'job_error': job_error, 'step_error': step_error,
            'source': 'configured process memory addresses',
        }
    job_state = instance.get('job_state')
    step_state = instance.get('step_state')
    result = {'pid': pid, 'job': instance['job'], 'step': instance['step'],
              'source': instance.get('source', 'configured process memory addresses'),
              'warning': 'Process-level values are not proof of group ownership or of the current affected layers; they may change immediately.'}
    if job_state:
        result['job_state'] = job_state
    if step_state:
        result['step_state'] = step_state
    for key, message in (('job_error', instance.get('job_error')), ('step_error', instance.get('step_error'))):
        if message:
            result[key] = message
    states = (job_state, step_state)
    if all(state in ('open', 'empty', 'unreadable') for state in states):
        if 'unreadable' in states:
            result['context_state'] = 'unreadable'
            result['context_note'] = ('Job/Step 无法从进程内存读取（权限或地址映射不符）；'
                                      '请显式传入 job_name/step_name，或改用 run_genesis_info 取料号。')
        elif job_state == 'empty':
            result['context_state'] = 'no_job_open'
            result['context_note'] = ('进程内存可读，但 Genesis 当前没有打开 Job；'
                                      '请在 Genesis 中打开 Job，或显式传入 job_name。')
        elif step_state == 'empty':
            result['context_state'] = 'job_open_no_step'
            result['context_note'] = (f'Job {instance["job"]} 已打开，但当前没有打开 Step；'
                                      '请打开 Step，或显式传入 step_name。')
        else:
            result['context_state'] = 'job_open_step_open'
    return result


def compare_instance_context(pid: int, job: str, step: str) -> dict[str, Any]:
    """Compare process-memory Job/Step fields with the user's target, read only."""
    import re
    for name, value in [('job', job), ('step', step)]:
        if not isinstance(value, str) or not re.fullmatch(r'[A-Za-z0-9_.+-]{1,128}', value):
            raise ValueError(f'invalid {name}')
    context = inspect_instance_context(pid)
    match = context['job'] == job and context['step'] == step
    return {'pid': pid, 'expected_job': job, 'expected_step': step,
            'observed_job': context['job'], 'observed_step': context['step'],
            'match': match,
            'interpretation': 'target context observed' if match else 'target context not observed; Job or Step may not be open or current',
            'warning': 'Memory addresses may be invalid or stale; this comparison does not prove group ownership or affected layers.'}


def _open_process_for_context(kernel32: Any, pid: int) -> Any:
    # PROCESS_ALL_ACCESS is only available to a fully privileged caller. A
    # sandboxed or restricted-token host can still read memory with the narrow
    # rights below, so fall back instead of treating the PID as unreadable.
    # Do not adjust the token here: AdjustTokenPrivileges can invalidate the
    # handle path on some Genesis/Windows combinations.
    for access in (0x1F0FFF, 0x0410, 0x0010):
        try:
            handle = kernel32.OpenProcess(access, False, pid)
        except OSError:
            handle = None
        if handle:
            return handle
    return None

def _read_process_text(kernel32: Any, handle: Any, address: int) -> str:
    buffer = ctypes.create_string_buffer(256)
    bytes_read = ctypes.c_size_t()
    success = kernel32.ReadProcessMemory(handle, ctypes.c_void_p(address), buffer, 256, ctypes.byref(bytes_read))
    if not success or not bytes_read.value or b'\x00' not in buffer.raw[:bytes_read.value]:
        return ''
    raw = buffer.raw[:bytes_read.value].split(b'\x00', 1)[0]
    try:
        return raw.decode('utf-8', errors='strict').strip()
    except UnicodeDecodeError:
        return ''
