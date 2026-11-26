from __future__ import annotations

import ctypes
import importlib.metadata
import json
import os
import platform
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


def verify_get_exe_pid(pid: int) -> dict[str, Any]:
    """Verify that *pid* is a running get.exe, tolerating a restricted token.

    A sandboxed host process can be denied psutil's identity queries while still
    being allowed to open the process with narrow rights. Existence via
    OpenProcess is weaker evidence than psutil's name/creation-time check, so the
    returned ``source`` says which check actually passed.
    """
    if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0:
        raise ValueError('pid must be a positive integer')
    import psutil
    try:
        process = psutil.Process(pid)
        if not process.is_running() or (process.name() or '').casefold() != 'get.exe':
            raise ValueError(f'PID {pid} is not a running get.exe')
        return {'pid': pid, 'source': 'psutil verified get.exe process',
                'create_time': process.create_time()}
    except ValueError:
        raise
    except psutil.Error as exc:
        kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)
        kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.CloseHandle.restype = wintypes.BOOL
        handle = kernel32.OpenProcess(0x1000, False, pid)
        if not handle:
            raise ValueError(f'PID {pid} is unavailable: {exc}') from exc
        kernel32.CloseHandle(handle)
        return {'pid': pid, 'source': 'restricted token; existence confirmed by OpenProcess only'}


def inspect_instance_context(pid: int, *, process_factory=None, instances_factory=None) -> dict[str, Any]:
    """Read a selected PID's configured Job/Step memory fields, without a Gateway.

    These fields are process-level observations, not a group-to-window mapping.
    """
    if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0:
        raise ValueError('pid must be a positive integer')
    import psutil
    if process_factory is None:
        process_factory = psutil.Process
    try:
        selected = process_factory(pid)
        creation_time = selected.create_time()
        process_name = selected.name()
    except psutil.Error as exc:
        raise ValueError(f'PID {pid} is no longer available: {exc}') from exc
    instances = list_running_instances() if instances_factory is None else instances_factory()
    try:
        current = process_factory(pid)
        if current.create_time() != creation_time or current.name() != process_name:
            raise ValueError(f'PID {pid} changed identity during context inspection')
    except psutil.Error as exc:
        raise ValueError(f'PID {pid} changed identity during context inspection: {exc}') from exc
    instance = next((item for item in instances if item['pid'] == pid), None)
    if instance is None:
        # A selected PID is authoritative for this read; process snapshots can race.
        config = apply_config()
        if config.get('version') == '2.07b2':
            raise ValueError('Version 2.07b2 has conflicting memory addresses; obtain an authoritative mapping before use.')
        jobs, steps = get_address()
        try:
            job_address = int(jobs[f"JOB_{config['version']}"], 16)
            step_address = int(steps[f"STEP_{config['version']}"], 16)
            kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)
            kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
            kernel32.OpenProcess.restype = wintypes.HANDLE
            kernel32.ReadProcessMemory.argtypes = [wintypes.HANDLE, wintypes.LPCVOID, wintypes.LPVOID, ctypes.c_size_t, ctypes.POINTER(ctypes.c_size_t)]
            kernel32.ReadProcessMemory.restype = wintypes.BOOL
            kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
            kernel32.CloseHandle.restype = wintypes.BOOL
            handle = _open_process_for_context(kernel32, pid)
            if handle:
                try:
                    instance = {'pid': pid, 'job': _read_process_text(kernel32, handle, job_address),
                                'step': _read_process_text(kernel32, handle, step_address),
                                'source': 'direct process memory read'}
                finally:
                    kernel32.CloseHandle(handle)
        except (KeyError, ValueError, OSError) as exc:
            raise ValueError(f'PID {pid} memory context could not be read: {exc}') from exc
    if instance is None:
        # Distinguish "no such process" from "process exists but a restricted
        # token/sandbox denied memory access"; only the latter is recoverable
        # through Gateway-only reads.
        try:
            import psutil
            exists = psutil.Process(pid).is_running()
        except Exception:
            exists = False
        if exists:
            raise ValueError(
                f'PID {pid} exists but its process memory could not be read '
                '(restricted token or sandbox). Gateway reads such as run_genesis_info '
                'and query_step_geometry do not require process memory; pass the PID '
                'explicitly to configure_genesis/select_genesis_instance.')
        raise ValueError(f'PID {pid} was not found among readable Genesis instances')
    return {'pid': pid, 'job': instance['job'], 'step': instance['step'],
            'source': 'configured process memory addresses',
            'warning': 'Process-level values are not proof of group ownership or of the current affected layers; they may change immediately.'}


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
