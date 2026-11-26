"""MCP adapter for the repository's existing Genesis Python wrapper."""

from __future__ import annotations

import atexit
import asyncio
import functools
import hashlib
import inspect
import math
import re
import shlex
import subprocess
import threading
from datetime import datetime, timezone
from collections import deque
from pathlib import Path
from typing import Any

import genesis_info_catalog as gen_info
import genesis_setup
from script_workspace import ScriptWorkspace

from mcp.server.fastmcp import FastMCP

class ThreadedFastMCP(FastMCP):
    """Keep blocking Genesis operations off the MCP event loop."""

    def tool(self, *args, **kwargs):
        register = super().tool(*args, **kwargs)

        def decorate(fn):
            if inspect.iscoroutinefunction(fn):
                return register(fn)

            @functools.wraps(fn)
            async def run_in_worker(*call_args, **call_kwargs):
                return await asyncio.to_thread(fn, *call_args, **call_kwargs)

            register(run_in_worker)
            return fn

        return decorate


INFO_INSTRUCTIONS = (
    'Genesis CAM 使用说明（INFO 内定变量）：\n'
    '1) 查询 Genesis 数据库统一走 INFO：run_genesis_info("args")，args 形如 '
    '"-t layer -e <job>/<step>/<layer> -d TOOL"；不要带 "COM info," 前缀。\n'
    '2) INFO 输出是 shell 变量 set g<类别><参数> = 值或数组，例如 -t layer -d TOOL 会得到 '
    'gTOOLnum、gTOOLdrill_size 等一组平行数组。\n'
    '3) 不确定实体/数据类别/参数时，先查 info_catalog（离线、不连接 Genesis）：'
    'query 可搜索中文说明或变量名（如 "钻头尺寸"、"gTOOLdrill_size"）；'
    'entity 列出该实体全部数据类别、参数、选项、示例 args；'
    'entity + data_type 查看单个类别的参数、选项与将生成的变量。'
    '目录整理自《GENESIS2000 内定变量》2008 版，只作提示：Genesis 10.05 可能有更多字段，'
    '目录未命中不代表命令无效，仍可直接试探。\n'
    '4) 只读流程：list_jobs → get_step_info(job, step) → 选层 → run_genesis_info。'
    '几何内容用 read_layer_features / analyze_layer_features / query_step_geometry，'
    '避免直接拉全量 FEATURES。check 类查询需要 -o action=<序号>，序号来自 -d CHECKS_LIST。\n'
    '5) 任何写入（图形、COM/AUX 修改、脚本执行）都必须先由用户明确确认 Job、Step、图层。'
)

mcp = ThreadedFastMCP("Genesis CAM", instructions=INFO_INSTRUCTIONS)
_genesis_lock = threading.RLock()
_root: Any | None = None
_session_quarantined = False
# Socket roots use class-level communication state in the bundled wrapper.  Keep
# the Gateway state here so a temporary Socket cannot replace or clean it.
_gateway_transport_state: dict[str, Any] | None = None
_command_history: deque[dict[str, Any]] = deque(maxlen=200)
_script_workspace = ScriptWorkspace(Path(__file__).resolve().parent / 'workspace')
_demand_active = False
_demand_pid: int | None = None



class GatewayTransportError(RuntimeError):
    """Gateway channel is not usable; Socket fallback must not hide this."""


class GatewayCommandError(RuntimeError):
    """Gateway replied, but the requested command failed."""


class GatewayUnsupportedCommand(GatewayCommandError):
    """Gateway explicitly rejected a command as unsupported."""
_visibility_checked_at = 0.0
_visibility_check_ttl = 3.0


def _load_genesis_api() -> tuple[Any, Any]:
    """Import the bundled Genesis wrapper only when a tool needs it."""
    from GenesisInterface.GenesisClasses import Root
    from GenesisInterface.GenesisEnum import GenesisMode

    return Root, GenesisMode


def _require_visible_genesis(expected_job: str | None = None, expected_step: str | None = None, timeout: float = 5.0) -> dict[str, Any]:
    global _visibility_checked_at
    now = __import__('time').monotonic()
    if expected_job is None and expected_step is None and now - _visibility_checked_at <= _visibility_check_ttl:
        return {'visible': True, 'cached': True}
    from screen_ocr import require_visible_genesis, screen_ocr
    try:
        result = require_visible_genesis(screen_ocr(timeout=timeout), expected_job, expected_step)
        if expected_job is None and expected_step is None:
            _visibility_checked_at = now
        return result
    except Exception as exc:
        _visibility_checked_at = 0.0
        raise RuntimeError('Genesis must remain visible and not minimized before using MCP; OCR visibility check failed: ' + str(exc)) from exc
def _get_root() -> Any:
    global _root, _session_quarantined
    if _session_quarantined:
        raise RuntimeError('Genesis session cleanup is unverified; stop commands, inspect Genesis and confirm script exit before restarting the MCP service. Manually restart Genesis only if needed.')
    if _root is None:
        raise RuntimeError('No Genesis Gateway/Socket service is connected; call select_genesis_instance first.')
    _require_visible_genesis()
    return _root


def _get_job(root: Any, job_name: str) -> Any:
    jobs = root.jobs
    if job_name not in jobs:
        raise ValueError(f"Genesis 中不存在 Job: {job_name}")
    return jobs[job_name]


@mcp.tool()
def read_screen_ocr(language: str = '') -> dict[str, Any]:
    """Read entire Windows desktop. Disabled unless operator explicitly enables GENESIS_MCP_SCREEN_OCR=1; ask user permission each time. OCR is not proof of window identity."""
    import os
    if os.environ.get('GENESIS_MCP_SCREEN_OCR') != '1':
        raise RuntimeError('Full-screen OCR is disabled; an operator must explicitly enable GENESIS_MCP_SCREEN_OCR=1 and authorize each capture.')
    from screen_ocr import screen_ocr
    return screen_ocr(language or None)


@mcp.tool()
def check_python_environment() -> dict[str, Any]:
    """检查 MCP 当前 Python 解释器和依赖；只检查、不安装、不连接 Genesis。"""
    return genesis_setup.check_python_environment()


@mcp.tool()
def create_genesis_script_draft(relative_path: str, content: str, context: dict[str, Any] | None = None, overwrite: bool = False) -> dict[str, Any]:
    """Create a script draft under the Genesis project workspace; this never executes it."""
    return _script_workspace.write_draft(relative_path, content, context, overwrite=overwrite)


@mcp.tool()
def read_genesis_script(relative_path: str) -> dict[str, Any]:
    """Read a script strictly within the Genesis project workspace."""
    return _script_workspace.read(relative_path)


@mcp.tool()
def run_genesis_script(relative_path: str, manual_confirmation: bool = False, params: str = '', expected_sha256: str | None = None, readback_info_args: str = '', readback_job_name: str | None = None, readback_step_name: str | None = None, readback_layer_names: list[str] | None = None, readback_unit: str = 'mm') -> dict[str, Any]:
    """Execute a workspace script through Gateway after explicit user confirmation."""
    if not manual_confirmation:
        raise ValueError('Explicit manual_confirmation=true is required to execute a script')
    path = _script_workspace.resolve(relative_path)
    normalized_path = path.relative_to(_script_workspace.root).as_posix()
    if not normalized_path.startswith('scripts/draft/') or path.suffix.lower() not in {'.py', '.script'}:
        raise ValueError('only .py or .script files under scripts/draft may be executed')
    content = path.read_text(encoding='utf-8')
    digest = hashlib.sha256(content.encode('utf-8')).hexdigest()
    if expected_sha256 is not None and digest != expected_sha256:
        raise ValueError('script changed since the supplied confirmation SHA-256 was captured')
    if not isinstance(params, str) or any(ch in params for ch in '\r\n\x00'):
        raise ValueError('params must be a single line without NUL characters')
    if not isinstance(readback_info_args, str) or any(ch in readback_info_args for ch in '\r\n\x00') or len(readback_info_args) > 16384:
        raise ValueError('readback_info_args must be a single INFO line under 16384 characters')
    if readback_unit not in ('mm', 'inch', ''):
        raise ValueError("readback_unit must be 'mm', 'inch', or empty")
    if readback_layer_names is not None and (not isinstance(readback_layer_names, list) or not 1 <= len(readback_layer_names) <= 100):
        raise ValueError('readback_layer_names must contain 1 to 100 layers')
    if (readback_job_name is None) != (readback_step_name is None):
        raise ValueError('readback_job_name and readback_step_name must be provided together')
    with _genesis_lock:
        root = _get_root()
        mode = getattr(getattr(root, 'mode', None), 'name', '').lower()
        if mode != 'gateway' or getattr(root, 'gateway_open', True) is False:
            raise GatewayTransportError('scripts require an active Gateway connection')
        job = getattr(root, 'current_job', '')
        step = getattr(root, 'current_step', '')
        command = f'script_run,name={str(path).replace(chr(92), "/")},dirmode=global,params={params},env1=JOB={job},env2=STEP={step}'
        report = {'script_path': str(path), 'sha256': digest, 'job': job, 'step': step, 'params': params, 'started_at': datetime.now(timezone.utc).isoformat()}
        report['result'] = _execute_genesis_command(root, 'COM', command)
        if report['result'].get('status') == 10004:
            # Genesis 10.05 returns $gen_csh 10004 "Script exited" both for a
            # clean script exit and for a script exception, so the status alone
            # cannot prove success or failure. Keep the raw code, mark the
            # outcome indeterminate and require readback to confirm effects.
            report['result']['success'] = None
            report['result']['outcome'] = 'script_exited'
            report['result']['note'] = (
                'Genesis 返回 10004（Script exited）：脚本已结束，但该状态码无法区分正常结束与脚本异常；'
                '请用 readback_info_args / readback_job_name + readback_step_name 回读确认实际效果。')
        if readback_info_args.strip():
            try:
                readback_lines = root.INFO(readback_info_args.strip(), unit='')
                readback_data, readback_warnings = _parse_info_lines(readback_lines)
                report['readback'] = {'args': readback_info_args.strip(), 'raw_lines': readback_lines, 'data': readback_data, 'warnings': readback_warnings, 'status': 'collected'}
            except Exception as exc:
                report['readback'] = {'args': readback_info_args.strip(), 'status': 'failed', 'error': str(exc)}
        else:
            report['readback'] = {'status': 'not_requested', 'warning': 'No post-execution INFO readback was requested.'}
        if readback_job_name is not None:
            try:
                report['geometry_readback'] = query_step_geometry(readback_job_name, readback_step_name, readback_layer_names, readback_unit)
                report['geometry_readback']['status'] = 'collected'
            except Exception as exc:
                report['geometry_readback'] = {'status': 'failed', 'job_name': readback_job_name, 'step_name': readback_step_name, 'error': str(exc)}
        else:
            report['geometry_readback'] = {'status': 'not_requested', 'warning': 'No post-execution Layer/FEATURES readback was requested.'}
        report['warning'] = 'Gateway status does not prove script data effects; readback results are observations and require task-specific interpretation.'
        report['report'] = _script_workspace.record_report(path.stem, report)
        return report


@mcp.tool()
def inspect_genesis_context() -> dict[str, Any]:
    """Return a compact, read-only context summary for script analysis."""
    with _genesis_lock:
        root = _get_root()
        mode = getattr(getattr(root, 'mode', None), 'name', '').lower()
        pid = getattr(root, 'pid', None)
        context: dict[str, Any] = {
            'transport': mode,
            'pid': pid,
            'gateway_open': bool(getattr(root, 'gateway_open', False)),
            'socket_open': bool(getattr(root, 'socket_open', False)),
            'target_job': getattr(root, 'target_job', None),
        }
        if pid:
            try:
                process_context = genesis_setup.inspect_instance_context(pid)
            except Exception as exc:
                context['process_context_error'] = str(exc)
            else:
                context['process_context'] = process_context
        return {
            **context,
            'warning': 'Process Job/Step values are observations and do not prove editor group or layer identity; use targeted INFO/Layer tools for further analysis.',
        }
@mcp.tool()
def get_genesis_connection_status() -> dict[str, Any]:
    """Return connection state without waiting on a potentially blocked Genesis operation."""
    # These fields are process-local booleans/references.  Do not acquire the
    # Genesis operation lock here: a timed-out worker may still hold it while
    # its pipe read is unwinding, and status must remain usable for recovery.
    root = _root
    if root is None:
        return {'connected': False, 'quarantined': _session_quarantined, 'operation_busy': False}
    mode = getattr(getattr(root, 'mode', None), 'name', None)
    root_pid = getattr(root, 'pid', None)
    return {'connected': True, 'transport': mode,
            'pid': root_pid,
            'target_job': getattr(root, 'target_job', None),
            'gateway_open': bool(getattr(root, 'gateway_open', False)),
            'gateway_process_alive': _gateway_process_alive(root),
            'socket_open': bool(getattr(root, 'socket_open', False)),
            'warning': 'Connection status is a nonblocking process-local snapshot and does not prove the active editor target.'}

@mcp.tool()
def discover_genesis_installations() -> list[dict[str, str]]:
    """Scan common Genesis installation roots and infer supported versions."""
    return genesis_setup.discover_installations()


@mcp.tool()
def configure_genesis(installation_path: str, version: str, pid: int | None = None) -> dict[str, Any]:
    """保存 Genesis 路径/版本；提供 PID 时跳过慢速内存扫描并直接验证候选进程。"""
    global _root
    if pid is not None and (isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0):
        raise ValueError('pid must be a positive integer')
    if pid is not None:
        genesis_setup.verify_get_exe_pid(pid)
    with _genesis_lock:
        if _root is not None:
            disconnect_genesis()
        config_path = genesis_setup.save_config(installation_path, version)
        config = {"installation_path": str(Path(installation_path).expanduser().resolve()), "version": version}
        genesis_setup.apply_config(config)
        discovery_warning = None
        if pid is not None:
            instances = [{'pid': pid, 'job': '', 'step': '', 'source': 'user-provided PID; context read on connect'}]
        else:
            try:
                instances = genesis_setup.list_running_instances()
            except Exception as exc:
                instances = []
                discovery_warning = f'memory-address discovery unavailable: {exc}'
            if not instances:
                import psutil
                for process in psutil.process_iter(['pid', 'name']):
                    if (process.info.get('name') or '').casefold() == 'get.exe':
                        instances.append({'pid': int(process.info['pid']), 'job': '', 'step': '', 'source': 'live get.exe process'})
        result = {
            "status": "configured",
            "installation_path": str(Path(installation_path).expanduser().resolve()),
            "version": version,
            "config_file": str(config_path),
            "python_environment": genesis_setup.check_python_environment(),
            "running_instances": instances,
            "instance_selection": "user_provided" if pid is not None else ("auto_select" if len(instances) == 1 else ("user_select" if len(instances) > 1 else "none_found")),
            "next_step": "Call select_genesis_instance for the returned PID; then query a user-specified Job." if len(instances) != 1 else "Call select_genesis_instance for the single returned PID; then query a user-specified Job.",
        }
        if discovery_warning:
            result['discovery_warning'] = discovery_warning
        return result



@mcp.tool()
def disconnect_genesis() -> dict[str, Any]:
    """Disconnect Gateway or stop the in-Genesis Socket script; report cleanup failures."""
    global _root, _session_quarantined
    with _genesis_lock:
        if _root is None:
            if _session_quarantined:
                raise RuntimeError('Cleanup is unverified; inspect Genesis before restarting the MCP service.')
            return {'status': 'already_disconnected'}
        root = _root
        try:
            root._CLEANUP_CLASS()
        except Exception:
            _session_quarantined = True
            raise
        _root = None
        _session_quarantined = False
        return {'status': 'disconnected'}


def _shutdown_genesis() -> None:
    try:
        disconnect_genesis()
    except Exception:
        import logging
        logging.exception('Genesis shutdown cleanup failed')


atexit.register(_shutdown_genesis)


@mcp.tool()
def begin_genesis_demand(pid: int, target_job: str | None = None) -> dict[str, Any]:
    """Begin one user-demand lease by attaching its chosen PID through Gateway."""
    global _demand_active, _demand_pid
    with _genesis_lock:
        if _demand_active:
            raise RuntimeError(f'Genesis demand already active for PID {_demand_pid}; finish it before starting another demand')
        if _root is not None:
            raise RuntimeError('A Genesis session is already connected; disconnect it before beginning a demand lease')
        result = select_genesis_instance(pid, transport='gateway', target_job=target_job)
        _demand_active = True
        _demand_pid = pid
        return {**result, 'demand_lease': 'active'}


@mcp.tool()
def end_genesis_demand() -> dict[str, Any]:
    """Finish one user-demand lease and close its Gateway connection."""
    global _demand_active, _demand_pid
    with _genesis_lock:
        if not _demand_active:
            return {'status': 'no_active_demand'}
        try:
            result = disconnect_genesis()
        except Exception:
            # Preserve the active lease/quarantine marker so recovery is explicit.
            raise
        _demand_active = False
        _demand_pid = None
        return {**result, 'demand_lease': 'ended'}
@mcp.tool()
def discover_genesis_instances() -> dict[str, Any]:
    """Discover Genesis processes; connect automatically only when exactly one is found."""
    global _root
    with _genesis_lock:
        instances = genesis_setup.list_running_instances()
        if len(instances) == 0:
            return {'status': 'no_instances', 'connected': False, 'candidates': [],
                    'message': ('未发现运行中的 Genesis 实例；请确认 Genesis 已启动后重试。'
                                '若本进程运行在受限沙箱中，进程枚举可能看不到 get.exe，'
                                '此时请从操作系统获取 PID 后直接调用 configure_genesis(pid=...) '
                                '或 select_genesis_instance(pid=...)。')}
        if len(instances) > 1:
            return {'status': 'selection_required', 'connected': False, 'candidates': instances,
                    'message': '发现多个 Genesis 实例；请用户选择 PID 后调用 select_genesis_instance，不会自动选择。'}

        instance = instances[0]
        pid = instance.get('pid')
        if instance.get('warning'):
            return {'status': 'configuration_required', 'connected': False,
                    'candidates': instances,
                    'message': '无法从进程路径可靠确定安装路径/版本或读取上下文；请配置正确的安装路径和版本后重试。'}
        current_pid = getattr(_root, 'pid', None) if _root is not None else None
        if _root is not None:
            mode = getattr(getattr(_root, 'mode', None), 'name', '').lower()
            connected = (current_pid == pid and mode == 'gateway'
                         and bool(getattr(_root, 'gateway_open', False)))
            if connected:
                return {'status': 'already_connected', 'connected': True,
                        'transport': 'gateway', 'pid': pid, 'instance': instance}
            if current_pid != pid:
                return {'status': 'selection_required', 'connected': False,
                        'candidates': instances,
                        'message': f'当前已连接 PID {current_pid}；不会自动切换到 PID {pid}。请先断开或明确选择。'}
            raise RuntimeError('Genesis 已有连接但状态不健康；请先调用 disconnect_genesis 并检查清理结果。')

        discovered_home = instance.get('installation_path')
        discovered_version = instance.get('version')
        if discovered_home and discovered_version:
            configured = genesis_setup.load_config()
            if (configured.get('installation_path') != discovered_home
                    or configured.get('version') != discovered_version):
                genesis_setup.save_config(discovered_home, discovered_version)
        result = select_genesis_instance(pid, transport='gateway')
        return {'status': 'connected', 'connected': True, 'instance': instance, **result}


@mcp.tool()
def inspect_genesis_instance_context(pid: int) -> dict[str, Any]:
    """Read Job/Step process-memory fields for a chosen Genesis PID; not proof of editor group identity."""
    with _genesis_lock:
        return genesis_setup.inspect_instance_context(pid)


@mcp.tool()
def compare_genesis_instance_context(pid: int, job_name: str, step_name: str) -> dict[str, Any]:
    """Compare selected PID's process-memory Job/Step against requested target; this does not prove group or layer state."""
    with _genesis_lock:
        return genesis_setup.compare_instance_context(pid, job_name, step_name)


def _verify_genesis_pid(pid: int, config: dict[str, str]) -> dict[str, Any]:
    verified = genesis_setup.verify_get_exe_pid(pid)
    return {'pid': pid, 'job': '', 'step': '',
            'source': 'verified get.exe process; Job/Step queried after connection',
            'verification': verified['source']}


@mcp.tool()
def select_genesis_instance(pid: int, transport: str = "gateway", target_job: str | None = None) -> dict[str, Any]:
    """Attach a Genesis PID using the Gateway base layer or Socket advanced layer."""
    global _root, _session_quarantined, _gateway_transport_state
    if isinstance(pid, bool) or not isinstance(pid, int) or not 1 <= pid <= 0xFFFFFFFF:
        raise ValueError('pid must be a positive process id')
    if not isinstance(transport, str) or transport.strip().lower() not in {'gateway', 'socket'}:
        raise ValueError("transport must be 'gateway' or 'socket'.")
    if target_job is not None and (not isinstance(target_job, str) or not re.fullmatch(r'[A-Za-z0-9_.+-]{1,128}', target_job)):
        raise ValueError('target_job contains unsupported characters')
    _require_visible_genesis()
    with _genesis_lock:
        if _session_quarantined:
            raise RuntimeError('Genesis cleanup is unverified; inspect Genesis and confirm the script has exited before restarting the MCP service. Manually restart Genesis only if needed.')
        config = genesis_setup.load_config()
        if not config:
            raise RuntimeError("请先运行 configure_genesis。")
        genesis_setup.apply_config(config)
        selected = _verify_genesis_pid(pid, config)

        transport = transport.strip().lower()
        if transport not in {"gateway", "socket"}:
            raise ValueError("transport must be 'gateway' or 'socket'.")
        if transport == 'socket' and (_root is None or getattr(getattr(_root, 'mode', None), 'name', '').lower() != 'gateway'):
            raise GatewayTransportError('Socket is a temporary advanced channel and requires an active Gateway base connection; connect using Gateway first.')
        if transport == 'socket' and _root is not None and getattr(getattr(_root, 'mode', None), 'name', '').lower() == 'gateway':
            gateway_root = _root
            socket_root = _switch_to_socket_locked()
            channel_state: dict[str, Any] = {}
            probe_error: Exception | None = None
            try:
                # Compatibility API: Socket selection is a temporary probe.
                # Never publish it as the session root or alter the Gateway.
                socket_root.target_job = target_job
            except Exception as exc:
                probe_error = exc
            finally:
                try:
                    _cleanup_temporary_socket(socket_root)
                except Exception:
                    _session_quarantined = True
                    raise
                channel_state = _restore_gateway_after_socket()
            if probe_error is not None:
                raise probe_error
            result = {"status": "connected", "transport": "socket", "instance": selected,
                      "target_job": target_job, "target_job_opened": False,
                      "temporary": True,
                      "gateway_preserved": channel_state.get('gateway_lost') is not True}
            result.update(channel_state)
            return result
        if _root is not None:
            disconnect_genesis()
        from GenesisInterface.GenesisClasses import Root
        from GenesisInterface.GenesisEnum import GenesisMode

        mode = GenesisMode.GATEWAY if transport == "gateway" else GenesisMode.SOCKET
        root = Root(mode)
        try:
            root.set_pid(pid)
            # PID attachment is the connection acceptance boundary. Persisting
            # the PID is intentionally not part of connection startup: a
            # locked/slow profile config must never block Gateway commands.
        except Exception as exc:
            try:
                root._CLEANUP_CLASS()
            except Exception as cleanup_exc:
                _root = root
                _session_quarantined = True
                raise RuntimeError(f"Genesis {transport} connection failed: {exc}; cleanup failed: {cleanup_exc}") from exc
            raise RuntimeError(f"Genesis {transport} connection verification failed: {exc}") from exc
        _root = root
        if transport == 'gateway':
            try:
                from GenesisInterface.GenesisClasses import Genesis
                _gateway_transport_state = {name: getattr(Genesis, name, None) for name in
                    ('mode', 'pid', 'tmp', 'tmp_file', 'gateway_open', 'gateway_proc', 'sf', 'sock',
                     'socket_open', 'socket_server', 'cleanup_uncertain')}
                _gateway_transport_state['_gateway_communication_lock'] = getattr(Genesis, '_gateway_communication_lock', None)
            except Exception:
                _gateway_transport_state = None
        try:
            root.target_job = target_job
        except Exception:
            pass
        return {
            "status": "connected",
            "transport": transport,
            "instance": selected,
            "target_job": target_job,
            "target_job_opened": False,
        }



def _json_value(value: Any) -> Any:
    """Convert wrapper values to JSON-compatible data for MCP responses."""
    if isinstance(value, dict):
        return {str(key): _json_value(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_value(item) for item in value]
    if hasattr(value, "__dict__"):
        return {
            key: _json_value(item)
            for key, item in vars(value).items()
            if not key.startswith("_") and not callable(item)
        }
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    return str(value)


def _validate_genesis_command(command: str) -> str:
    if not isinstance(command, str) or not command.strip():
        raise ValueError("Genesis command must be a non-empty string.")
    if len(command) > 16384:
        raise ValueError("Genesis command exceeds 16384 characters.")
    if "\n" in command or "\r" in command or "\x00" in command:
        raise ValueError("Genesis command must be a single line without NUL characters.")
    command = command.strip()
    if re.match(r"^(?:COM|AUX)\s+", command, re.IGNORECASE):
        raise ValueError("Pass only the native command, without the COM/AUX transport prefix.")
    return command


def _run_genesis_command(channel: str, command: str) -> dict[str, Any]:
    command = _validate_genesis_command(command)
    with _genesis_lock:
        if channel == 'AUX':
            root = _switch_to_socket_locked()
        else:
            root = _get_root()
        temporary_socket = root if channel == 'AUX' else None
        result: dict[str, Any] | None = None
        error: Exception | None = None
        try:
            result = _execute_genesis_command(root, channel, command)
        except Exception as exc:
            error = exc
        finally:
            if temporary_socket is not None:
                _cleanup_temporary_socket(temporary_socket)
                channel_state = _restore_gateway_after_socket()
                if result is not None:
                    result.update(channel_state)
        if error is not None:
            raise error
        return result if result is not None else {}


def _execute_genesis_command(root: Any, channel: str, command: str) -> dict[str, Any]:
    transport = getattr(getattr(root, 'mode', None), 'name', '').lower()
    root.STATUS = None
    error = None
    try:
        status = getattr(root, channel)(command)
    except Exception as exc:
        status = getattr(root, "STATUS", None)
        error = str(exc)
    valid_status = isinstance(status, int) and not isinstance(status, bool)
    if not valid_status and error is None:
        error = f'Invalid {channel} status response: {status!r}; Genesis status is unknown'
    error_description = None
    catalog_error = None
    if valid_status and status != 0:
        try:
            error_description = root.getErrStr(status)
        except Exception as exc:
            catalog_error = str(exc)
    result = {
        "channel": channel,
        "transport": transport,
        "command": command,
        "success": error is None and status == 0,
        "status": status,
        "error": error or error_description or (f'{channel} returned status {status}' if valid_status and status != 0 else None),
        "error_description": error_description,
        "error_catalog_error": catalog_error,
        "readans": _json_value(root.READANS) if error is None else None,
        "comans": _json_value(root.COMANS) if error is None else None,
    }
    _command_history.append(result.copy())
    return result


def _switch_to_socket_locked() -> Any:
    """Start a Socket session only while a live Gateway session exists."""
    global _root
    gateway_root = _root
    if gateway_root is None or getattr(getattr(gateway_root, 'mode', None), 'name', '').lower() != 'gateway':
        raise GatewayTransportError('Gateway is not connected; Socket cannot be used as a base connection.')
    if not getattr(gateway_root, 'gateway_open', True):
        raise GatewayTransportError('Gateway channel is closed; Socket fallback is not permitted.')
    pid = getattr(gateway_root, 'pid', None)
    if not pid:
        raise GatewayTransportError('Gateway PID is unavailable; Socket fallback is not permitted.')
    Root, GenesisMode = _load_genesis_api()
    from GenesisInterface.GenesisClasses import Genesis
    names = ('mode', 'pid', 'tmp', 'tmp_file', 'gateway_open', 'gateway_proc',
             'sf', 'sock', 'socket_open', 'socket_server', 'cleanup_uncertain')
    snapshot = {name: getattr(Genesis, name, None) for name in names}
    root = Root(GenesisMode.SOCKET)
    root._gateway_state_snapshot = (Genesis, snapshot)
    try:
        root.set_pid(pid)
    except Exception:
        try:
            _cleanup_temporary_socket(root)
        except Exception:
            _session_quarantined = True
        raise
    return root


def _gateway_process_alive(root: Any) -> bool | None:
    """Report whether the base Gateway subprocess is still running.

    Returns None when the process object is not a real subprocess handle (for
    example in tests), so callers can avoid inventing a liveness verdict.
    """
    proc = getattr(root, 'gateway_proc', None)
    if not isinstance(proc, subprocess.Popen):
        return None
    try:
        return proc.poll() is None
    except Exception:
        return None


def _restore_gateway_after_socket() -> dict[str, Any]:
    """Re-attach the base Gateway channel after a temporary Socket session.

    A temporary Socket bootstrap runs its own ``gateway.exe ... COM script_run``.
    Genesis accepts only one Gateway client per instance, so starting that helper
    can evict the base Gateway process. The class-level snapshot restored by
    ``_cleanup_temporary_socket`` then points at a dead process while
    ``gateway_open`` still reads True; every later Gateway call would fail with
    "Gateway process is not running". Here we either re-attach or drop the dead
    session, so callers never see a lying connection state.
    """
    global _root
    if _root is None:
        return {}
    if _gateway_process_alive(_root) is not False:
        return {}
    pid = getattr(_root, 'pid', None)
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:
        _root = None
        return {'gateway_reattached': False, 'gateway_lost': True,
                'gateway_error': 'base Gateway exited and its PID is unknown; reconnect explicitly'}
    try:
        from GenesisInterface.GenesisClasses import Genesis
        Genesis.init_gateway(pid)
    except Exception as exc:
        _root = None
        return {'gateway_reattached': False, 'gateway_lost': True,
                'gateway_error': f'base Gateway exited and re-attach failed: {exc}'}
    return {'gateway_reattached': True}


def _cleanup_temporary_socket(root: Any) -> None:
    global _session_quarantined
    cleanup_error = None
    try:
        root._CLEANUP_CLASS()
    except Exception as exc:
        cleanup_error = exc
        _session_quarantined = True
    finally:
        snapshot_data = getattr(root, '_gateway_state_snapshot', None)
        if isinstance(snapshot_data, tuple) and len(snapshot_data) == 2:
            cls, snapshot = snapshot_data
            if isinstance(snapshot, dict):
                for name, value in snapshot.items():
                    setattr(cls, name, value)
            try:
                delattr(root, '_gateway_state_snapshot')
            except Exception:
                pass
    if cleanup_error is not None:
        raise RuntimeError(f'Temporary Socket cleanup failed: {cleanup_error}') from cleanup_error


def _info_with_transport_fallback(args: str, unit: str) -> tuple[Any, list[str], str]:
    root = _get_root()
    mode_name = getattr(getattr(root, 'mode', None), 'name', None)
    transport = mode_name.lower() if isinstance(mode_name, str) else 'gateway'
    if transport != 'gateway':
        raise GatewayTransportError('INFO requires the established Gateway base connection.')
    if getattr(root, 'gateway_open', True) is False:
        raise GatewayTransportError('Gateway channel is closed; INFO was not sent.')
    try:
        return root, root.INFO(args, unit=unit), 'gateway'
    except (TimeoutError, BrokenPipeError, EOFError, OSError) as exc:
        try:
            root.gateway_open = False
        except Exception:
            pass
        raise GatewayTransportError(f'Gateway transport failed during INFO: {exc}') from exc
    except Exception as gateway_error:
        message = str(gateway_error).lower()
        if not any(token in message for token in ('unsupported', 'not support', 'unknown command')):
            raise GatewayCommandError(f'Gateway INFO command failed: {gateway_error}') from gateway_error
        socket_root = _switch_to_socket_locked()
        try:
            return socket_root, socket_root.INFO(args, unit=unit), 'socket'
        finally:
            _cleanup_temporary_socket(socket_root)


def _parse_info_lines(lines: list[str]) -> tuple[dict[str, Any], list[str]]:
    data: dict[str, Any] = {}
    warnings: list[str] = []
    for number, line in enumerate(lines, 1):
        text = line.strip()
        if not text:
            continue
        match = re.fullmatch(r"set\s+([A-Za-z_][\w]*)\s*=\s*(.*)", text)
        if not match:
            warnings.append(f"line {number}: unrecognized INFO record")
            continue
        key, value = match.groups()
        try:
            if value.startswith('(') and value.endswith(')'):
                parsed = shlex.split(value[1:-1], posix=True)
            else:
                parts = shlex.split(value, posix=True)
                if len(parts) > 1:
                    raise ValueError('multiple unquoted scalar values')
                parsed = parts[0] if parts else ''
            if key in data:
                warnings.append(f"line {number}: duplicate key {key}; last value retained")
            data[key] = parsed
        except ValueError as exc:
            warnings.append(f"line {number}: cannot parse {key}: {exc}")
    return data, warnings


def _require_socket_root_locked() -> Any:
    """Create a Socket root for a caller that will clean it up immediately."""
    return _switch_to_socket_locked()
@mcp.tool()
def read_current_info(args: str, unit: str = 'mm') -> dict[str, Any]:
    """Run INFO against the currently connected Genesis session; no PID is required."""
    if not isinstance(args, str) or not args.strip() or len(args) > 16384 or any(ch in args for ch in '\r\n\x00'):
        raise ValueError('INFO arguments must be a non-empty single line under 16384 characters')
    if unit not in ('mm', 'inch', ''):
        raise ValueError("unit must be 'mm', 'inch' or empty")
    args = args.strip()
    validation = gen_info.validate_args(args)
    with _genesis_lock:
        try:
            root, lines, transport = _info_with_transport_fallback(args, unit)
        except RuntimeError as exc:
            hint = gen_info.hint_for_failure(args)
            if not hint:
                raise
            raise RuntimeError(f'{exc}. 目录提示：{hint}') from exc
        if not isinstance(lines, list) or len(lines) > 100000 or any(not isinstance(line, str) or len(line) > 65536 for line in lines):
            raise RuntimeError('Genesis INFO response is malformed or exceeds safety limits')
        data, warnings = _parse_info_lines(lines)
        result = {'unit': unit or None, 'args': args, 'raw_lines': lines, 'data': data, 'warnings': warnings, 'transport': transport,
                  'warning': 'Reads the currently connected Genesis service; no PID or write operation is involved.'}
        annotation = _catalog_annotation(validation)
        if annotation:
            result['catalog'] = annotation
        return result


def _catalog_annotation(validation: dict[str, Any]) -> dict[str, Any] | None:
    """Attach catalog hints to an INFO result without changing its shape."""
    if validation.get('warnings') or validation.get('suggestions'):
        return {
            'catalog_hit': bool(validation.get('catalog_hit')),
            'warnings': validation['warnings'],
            'suggestions': list(dict.fromkeys(validation['suggestions'])),
            'hint': '用 info_catalog(entity=..., data_type=...) 查看该实体可用的数据类别、参数与选项。',
        }
    category = validation.get('category')
    if category and category.get('variables'):
        return {
            'catalog_hit': True,
            'expected_variables': category['variables'],
            'hint': '以上变量应出现在 data 中；缺失表示该字段未被 Genesis 返回。',
        }
    return None


@mcp.tool()
def info_catalog(query: str = '', entity: str = '', data_type: str = '') -> dict[str, Any]:
    """查询 Genesis INFO 目录（离线，不连接 Genesis）。

    用来回答"某个实体/数据类别是什么、参数与选项有哪些、会得到哪些 gVAR 变量、
    args 该怎么写"。三种用法：
    - info_catalog(query="钻头尺寸") / query="gTOOLdrill_size"：按中文说明或变量名搜索；
    - info_catalog(entity="layer")：列出该实体全部数据类别、参数、选项与示例；
    - info_catalog(entity="layer", data_type="TOOL")：查看单个类别。
    数据整理自《GENESIS2000 内定变量》(2008)，仅作提示：Genesis 10.05 可能有更多字段，
    目录未命中不代表命令无效。
    """
    if not isinstance(query, str) or not isinstance(entity, str) or not isinstance(data_type, str):
        raise ValueError('query/entity/data_type must be strings')
    if len(query) > 256 or len(entity) > 64 or len(data_type) > 64:
        raise ValueError('catalog query is too long')
    return gen_info.catalog_payload(query.strip(), entity.strip(), data_type.strip())


@mcp.tool()
def run_genesis_info(args: str, unit: str = 'mm') -> dict[str, Any]:
    """Run native Genesis INFO arguments; return raw lines and parsed assignments.

    执行前会用内置目录（info_catalog）对 -t/-e/-d/-p/-o 做仅提示性校验：命中失败时
    在结果里附 catalog 说明与建议，但不阻断调用（Genesis 10.05 可能有目录外字段）。
    """
    if not isinstance(args, str) or not args.strip():
        raise ValueError('INFO arguments must be a non-empty string')
    if len(args) > 16384:
        raise ValueError('INFO arguments exceed 16384 characters')
    if any(char in args for char in '\r\n\x00'):
        raise ValueError('INFO arguments must be a single line without NUL characters')
    if unit not in {'mm', 'inch', ''}:
        raise ValueError("unit must be 'mm', 'inch', or empty")
    args = args.strip()
    validation = gen_info.validate_args(args)
    with _genesis_lock:
        try:
            root, lines, transport = _info_with_transport_fallback(args, unit)
        except RuntimeError as exc:
            hint = gen_info.hint_for_failure(args)
            if not hint:
                raise
            raise RuntimeError(f'{exc}. 目录提示：{hint}') from exc
        if not isinstance(lines, list) or len(lines) > 100000 or any(not isinstance(line, str) or len(line) > 65536 for line in lines):
            raise RuntimeError('Genesis INFO response is malformed or exceeds safety limits')
        data, warnings = _parse_info_lines(lines)
        result = {'args': args, 'unit': unit or None, 'raw_lines': lines, 'data': data, 'warnings': warnings, 'transport': transport,
                  'unit_note': 'INFO units were omitted; output units are unspecified.' if not unit else 'Requested output unit; Genesis version compatibility must be verified.'}
        annotation = _catalog_annotation(validation)
        if annotation:
            result['catalog'] = annotation
        return result


@mcp.tool()
def run_genesis_com(command: str) -> dict[str, Any]:
    """Run a native Genesis COM command without the COM prefix. Commands may alter data; obtain user confirmation first."""
    return _run_genesis_command("COM", command)


@mcp.tool()
def run_genesis_aux(command: str) -> dict[str, Any]:
    """Run a native Genesis AUX command without the AUX prefix. Commands may alter data; obtain user confirmation first."""
    return _run_genesis_command("AUX", command)


def _require_socket_session() -> None:
    from GenesisInterface.GenesisClasses import Genesis
    from GenesisInterface.GenesisEnum import GenesisMode

    if Genesis.mode != GenesisMode.SOCKET or not Genesis.socket_open:
        raise RuntimeError(
            "This operation requires the third-party Socket server to be running inside Genesis. "
            "The current MCP session uses Gateway transport."
        )


def _validate_interactive_message(message: str) -> None:
    if not isinstance(message, str) or not message or len(message) > 4096:
        raise ValueError('message must be a non-empty string of at most 4096 characters')
    if any(char in message for char in '\r\n\x00'):
        raise ValueError('message must be a single line without NUL characters')


@mcp.tool()
def run_genesis_pause(message: str) -> dict[str, Any]:
    """Send a Genesis PAUSE prompt. Requires an active Socket server inside Genesis."""
    _validate_interactive_message(message)
    with _genesis_lock:
        _require_socket_session()
        root = _get_root()
        status = root.PAUSE(message)
        return {"status": status, "readans": root.READANS, "pauseans": root.PAUSANS}


@mcp.tool()
def run_genesis_mouse(message: str, mode: str = "p") -> dict[str, Any]:
    """Send a Genesis MOUSE prompt. Requires an active Socket server inside Genesis."""
    _validate_interactive_message(message)
    if not isinstance(mode, str) or not re.fullmatch(r'[A-Za-z]{1,16}', mode):
        raise ValueError('mode must contain 1 to 16 ASCII letters')
    with _genesis_lock:
        _require_socket_session()
        root = _get_root()
        status = root.MOUSE(message, mode)
        return {"status": status, "readans": root.READANS, "mouseans": root.MOUSEANS}


@mcp.tool()
def analyze_genesis_context(job_name: str | None = None, step_name: str | None = None) -> dict[str, Any]:
    """Collect a compact read-only Job/Step/Layer summary for script planning."""
    with _genesis_lock:
        root = _get_root()
        if not job_name or not step_name:
            process_context = genesis_setup.inspect_instance_context(getattr(root, 'pid', 0))
            job_name = job_name or process_context.get('job')
            step_name = step_name or process_context.get('step')
        if not job_name or not step_name:
            raise ValueError('Job and Step are required or must be readable from the selected Genesis process')
        job = _get_job(root, job_name)
        steps = job.steps
        if step_name not in steps:
            raise ValueError(f'Genesis 中不存在 Step: {step_name}')
        step = steps[step_name]
        layers = step.layers
        layer_summary = []
        for name, layer in layers.items():
            item: dict[str, Any] = {'name': name}
            for field, attr in (('context', 'context'), ('type', 'base_type'), ('polarity', 'polarity')):
                try:
                    item[field] = getattr(layer, attr)
                except Exception as exc:
                    item[field + '_error'] = str(exc)
            layer_summary.append(item)
        matrix_rows = []
        try:
            for row in job.matrix.rows:
                matrix_rows.append({'row': getattr(row, 'row', None), 'name': getattr(row, 'name', None), 'type': getattr(row, 'type', None), 'context': getattr(row, 'context', None), 'layer_type': getattr(row, 'layer_type', None), 'polarity': getattr(row, 'polarity', None)})
        except Exception as exc:
            matrix_error = str(exc)
        else:
            matrix_error = None
        result = {'job': job_name, 'step': step_name, 'layer_count': len(layer_summary), 'layers': layer_summary, 'matrix_row_count': len(matrix_rows), 'matrix_rows': matrix_rows, 'warning': 'Summary is read-only; process context does not prove editor group identity.'}
        if matrix_error:
            result['matrix_error'] = matrix_error
        return result


    """Return recent COM/AUX command responses, including status and Genesis error descriptions."""
    if not 1 <= limit <= 200:
        raise ValueError("limit must be between 1 and 200.")
    with _genesis_lock:
        return list(_command_history)[-limit:]


def _parse_genesis_error_catalog(text: str) -> dict[int, str]:
    errors = {}
    for line in text.splitlines():
        match = re.match(r"^(?:\$\S+\s+)?\$(-?\d+)\s+(.*)$", line.strip())
        if match:
            errors[int(match.group(1))] = match.group(2).strip()
    return errors


def _analyze_genesis_cmd_log(log_text: str, error_catalog: dict[int, str]) -> list[dict[str, Any]]:
    if len(log_text) > 200_000:
        raise ValueError("CMD log is too large; provide at most 200,000 characters.")
    lines = log_text.splitlines()
    failures = []
    for index, line in enumerate(lines):
        match = re.search(r"(?P<command>.+?)\s+\((?P<status>-?\d+)\)\s*$", line)
        if not match:
            continue
        status = int(match.group("status"))
        if status == 0:
            continue
        failures.append({
            "line": index + 1,
            "command": match.group("command").strip(),
            "status": status,
            "description": (error_catalog.get(status, f"Genesis error code {status} was not found in the loaded ALL_ERRS catalog.")
                            if error_catalog else "Error description unavailable: ALL_ERRS could not be loaded or parsed."),
            "context": lines[max(0, index - 2):min(len(lines), index + 3)],
        })
    return failures


@mcp.tool()
def analyze_genesis_cmd_log(log_text: str) -> dict[str, Any]:
    """Analyze pasted Genesis CMD output and explain nonzero command codes using the configured installation's ALL_ERRS catalog."""
    config = genesis_setup.apply_config()
    home = config.get("installation_path")
    catalog_path = Path(home) / "all" / "errs" / "ALL_ERRS" if home else None
    try:
        catalog = _parse_genesis_error_catalog(catalog_path.read_text(encoding="latin-1")) if catalog_path else {}
    except OSError:
        catalog = {}
    failures = _analyze_genesis_cmd_log(log_text, catalog)
    return {
        "failure_count": len(failures),
        "failures": failures,
        "catalog_loaded": bool(catalog),
        "catalog_path": str(catalog_path) if catalog_path and catalog_path.is_file() else None,
        "note": "Nonzero status is reported as a command failure; check Genesis documentation and surrounding CMD output to determine cause and recovery.",
    }


@mcp.tool()
def open_genesis_job(job_name: str, is_view_job: bool = False) -> dict[str, Any]:
    """Open an existing Genesis Job and verify that Genesis reports it as open."""
    with _genesis_lock:
        root = _get_root()
        job = _get_job(root, job_name)
        job.open(is_view_job=is_view_job)
        opened = job.is_opened
        return {
            "job_name": job_name,
            "opened": opened,
            "verified": True,
            "message": f"Genesis reports Job {job_name} as {'open' if opened else 'not open'}.",
        }


@mcp.tool()
def list_jobs() -> list[str]:
    """列出 Genesis 中的 Job 名称；直接读取 JOBS_LIST，避免逐 Job 初始化。"""
    with _genesis_lock:
        root, lines, _transport = _info_with_transport_fallback('-t root -d JOBS_LIST', '')
        data, _warnings = _parse_info_lines(lines)
        jobs = data.get('gJOBS_LIST', [])
        if isinstance(jobs, str):
            jobs = [jobs] if jobs else []
        if not isinstance(jobs, list) or any(not isinstance(job, str) for job in jobs):
            raise RuntimeError('Genesis JOBS_LIST returned an unexpected data shape')
        return sorted(set(jobs), key=str.casefold)


@mcp.tool()
def get_job_info(job_name: str) -> dict[str, Any]:
    """获取指定 Job 的打开状态、变更状态、Step 和 Matrix 图层信息。"""
    with _genesis_lock:
        root = _get_root()
        job = _get_job(root, job_name)
        matrix = job.matrix
        return {
            "job_name": job_name,
            "is_opened": job.is_opened,
            "is_changed": job.is_changed,
            "steps": sorted(job.steps.keys()),
            "total_layers": matrix.number_of_layers,
            "signal_layers": _json_value(matrix.getSignalLayers()),
            "drill_layers": _json_value(matrix.getDrillLayers()),
        }


@mcp.tool()
def get_step_info(job_name: str, step_name: str) -> dict[str, Any]:
    """获取 Step 图层、网络和 INFO 原生轮廓限界；不读取未绑定窗口的单位。"""
    with _genesis_lock:
        root = _get_root()
        job = _get_job(root, job_name)
        steps = job.steps
        if step_name not in steps:
            raise ValueError(f"Job {job_name} 中不存在 Step: {step_name}")
        step = steps[step_name]
        return {
            "job_name": job_name,
            "step_name": step_name,
            "layers": sorted(step.layers.keys()),
            "nets": _json_value(step.net_list),
            "unit": None,
            "profile_limits": _json_value(step.profile_limits_no_zero),
            "profile_limits_reference": "Genesis INFO PROF_LIMITS, requested units=mm; not adjusted by editor origin",
            "warning": "Editor unit requires a verified editor group and is not read from an unrelated active editor.",
        }


@mcp.tool()
def preview_feature_write(job_name: str, step_name: str, layer_name: str, features: list[dict[str, Any]]) -> dict[str, Any]:
    """Preview only, never write. Ask the user for Job, Step and layer; obtain explicit confirmation of target and shapes before any later write."""
    from feature_write_plan import plan_feature

    for name, value in [('job_name', job_name), ('step_name', step_name), ('layer_name', layer_name)]:
        if not isinstance(value, str) or not re.fullmatch(r'[A-Za-z0-9_.+-]{1,128}', value):
            raise ValueError(f'{name} contains unsupported characters')
    import copy
    if not isinstance(features, list) or not 1 <= len(features) <= 100:
        raise ValueError('features must contain between 1 and 100 items')
    features = copy.deepcopy(features)
    if not 1 <= len(features) <= 100:
        raise ValueError('features must contain between 1 and 100 items')
    plans = []
    total_commands = 0
    for feature in features:
        commands = plan_feature(feature)
        total_commands += len(commands)
        if total_commands > 10000:
            raise ValueError('feature plan exceeds 10000 commands; split into separately confirmed operations')
        plans.append({'kind': feature['kind'], 'commands': commands})
    return {'job_name': job_name, 'step_name': step_name, 'layer_name': layer_name,
            'unit': 'mm', 'executed': False, 'features': plans,
            'warning': 'Preview only; nothing executed. Show this exact plan and obtain explicit confirmation before calling write_bound_feature_plan. Commands affect all affected layers. INFO read-back is required after writing; Genesis version compatibility, arbitrary fonts/symbols, complex contours, multiple layers in live execution, failure recovery and concurrent clients remain operator-visible limitations.'}


@mcp.tool()
def preview_multi_layer_feature_write(job_name: str, step_name: str, layer_names: list[str], features: list[dict[str, Any]]) -> dict[str, Any]:
    """Preview identical features on the exact affected layer set; never connect or write."""
    if not isinstance(layer_names, list):
        raise ValueError('layer_names must contain 1 to 32 names')
    layer_names = tuple(layer_names)
    if not 1 <= len(layer_names) <= 32:
        raise ValueError('layer_names must contain 1 to 32 names')
    if any(not isinstance(name, str) or not re.fullmatch(r'[A-Za-z0-9_.+-]{1,128}', name) for name in layer_names):
        raise ValueError('layer_names contain unsupported names')
    if len(set(layer_names)) != len(layer_names):
        raise ValueError('layer_names must not contain duplicates')
    result = preview_feature_write(job_name, step_name, layer_names[0], features)
    result['layer_names'] = list(layer_names)
    result['work_layer'] = layer_names[0]
    result['warning'] += ' Every planned feature would be written to every listed affected layer; confirm the exact set with the user.'
    return result


def _canonical_feature_manifest(manifest: dict[str, Any]) -> bytes:
    import json
    return json.dumps(manifest, sort_keys=True, ensure_ascii=True, separators=(',', ':'), allow_nan=False).encode('utf-8')


def _build_feature_manifest(pid: int, job_name: str, step_name: str, layer_names: list[str], features: list[dict[str, Any]]) -> dict[str, Any]:
    """Build a non-authorizing offline manifest from validated inputs."""
    if isinstance(pid, bool) or not isinstance(pid, int) or not 1 <= pid <= 0xFFFFFFFF:
        raise ValueError('pid must be a positive process id')
    preview = preview_multi_layer_feature_write(job_name, step_name, layer_names, features)
    manifest = {
        'schema': 'genesis-feature-write-manifest-v2',
        'pid': pid, 'job_name': job_name, 'step_name': step_name,
        'layer_names': preview['layer_names'], 'work_layer': preview['work_layer'],
        'unit': 'mm', 'features': preview['features'],
        'setup_commands': [
            f'open_job,job={job_name}',
            f'open_entity,job={job_name},type=step,name={step_name},iconic=no',
            *[f'display_layer,name={layer},display=yes,number={index}' for index, layer in enumerate(preview['layer_names'], 1)],
            f'work_layer,name={preview["work_layer"]}',
            'affected_layer,mode=all,affected=no',
            *[f'affected_layer,name={layer},mode=single,affected=yes' for layer in preview['layer_names']],
            'units,type=mm',
        ],
        'runtime_checks': ['bind_returned_editor_group_via_aux', 'verify_editor_identity',
                           'verify_work_layer', 'verify_exact_affected_layers', 'verify_units_mm'],
        'effects': ['open_job', 'open_step', 'display_layers', 'set_work_layer',
                    'replace_affected_layers', 'set_units_mm', 'write_to_all_affected_layers'],
        'save_job': False, 'close_job': False, 'rollback': False,
        'limitations': [
            'PID may be reused; process identity, target existence and version are not verified by preview.',
            'Symbol and font existence, arc syntax and geometry compatibility must be verified on the target Genesis version.',
            'Command strings are authoritative; numeric inputs are rounded to 12 significant digits.',
            'The surface is constructed by multiple commands; failure can leave a partial or uncertain result.',
            'Other Genesis clients or manual edits may race with checks; this process lock is not global.',
            'Opening and preparing the editor can change its state even when a write fails; prior editor state is not restored.',
            'The following are not validated by this preview: Genesis-version compatibility, arbitrary fonts/symbols, complex contours, multiple affected layers in live execution, recovery after transport or COM failure, and races with other clients/manual edits.',
            'Acknowledged commands alone do not prove geometric read-back.',
        ],
    }
    return manifest


@mcp.tool()
def preview_bound_feature_write(pid: int, job_name: str, step_name: str, layer_names: list[str], features: list[dict[str, Any]]) -> dict[str, Any]:
    """Prepare a deterministic operation manifest for human review; never authorize or execute it."""
    import hashlib
    manifest = _build_feature_manifest(pid, job_name, step_name, layer_names, features)
    canonical = _canonical_feature_manifest(manifest)
    return {'manifest': manifest, 'sha256': hashlib.sha256(canonical).hexdigest(),
            'executed': False, 'authorized': False,
            'warning': 'Preview only; nothing executed. Show this exact manifest and obtain explicit confirmation before calling write_bound_feature_plan. Commands affect all affected layers. INFO read-back is required after writing; version compatibility, arbitrary fonts/symbols, complex contours, failure recovery and concurrent clients remain operator-visible limitations.'}


@mcp.tool()
def write_bound_feature_plan(pid: int, job_name: str, step_name: str, layer_names: list[str], features: list[dict[str, Any]],
                             reviewed_sha256: str, manual_confirmation: bool) -> dict[str, Any]:
    """Write a user-reviewed plan after live Gateway/Socket-state/OCR checks."""
    import hashlib
    from identity_evidence import evaluate_identity_evidence
    if manual_confirmation is not True:
        raise PermissionError('explicit confirmation of the exact displayed plan is required')
    manifest = _build_feature_manifest(pid, job_name, step_name, layer_names, features)
    canonical = _canonical_feature_manifest(manifest)
    if not isinstance(reviewed_sha256, str) or hashlib.sha256(canonical).hexdigest() != reviewed_sha256:
        raise ValueError('reviewed plan digest does not match current targets and geometry')
    with _genesis_lock:
        config = genesis_setup.apply_config()
        if str(config.get('pid', '')) != str(pid):
            raise RuntimeError('write PID does not match the selected Genesis session')
        root = _get_root()
        job = _get_job(root, job_name)
        if step_name not in job.steps:
            raise ValueError(f'Job {job_name} 中不存在 Step: {step_name}')
        step_obj = job.steps[step_name]
        step_obj.open(iconic='no', step_init=False, zoom_home=False)
        if not getattr(step_obj, 'group', None):
            raise RuntimeError('Genesis Step editor group was not returned')
        available_layers = set(step_obj.layers)
        if any(layer not in available_layers for layer in layer_names):
            raise ValueError('one or more write layers do not exist in the selected Step')
        gateway = genesis_setup.inspect_instance_context(pid)
        from screen_ocr import screen_ocr
        ocr_result = screen_ocr()
        ocr_text = ocr_result.get('text', '')
        ocr_fallback = not bool(ocr_text.strip())
        if ocr_fallback and manual_confirmation is not True:
            raise PermissionError('OCR unavailable; explicit local confirmation is required')
        if not ocr_fallback and (job_name not in ocr_text or step_name not in ocr_text):
            raise PermissionError('OCR does not show the confirmed Job and Step')
        def live_evidence(_pid, _job, _step, _layers, _artifact):
            def query(command):
                status = root.COM(command)
                if isinstance(status, bool) or not isinstance(status, int) or status != 0:
                    raise RuntimeError(f'Genesis state query failed: {command}')
                return str(root.COMANS).strip()
            work_layer = query('get_work_layer')
            affected_layers = query('get_affect_layer').split()
            units = query('get_units').lower()
            ocr = screen_ocr()
            return evaluate_identity_evidence(expected_job=job_name, expected_step=step_name,
                expected_layers=tuple(layer_names), gateway=gateway,
                socket={'job': gateway.get('job'), 'step': gateway.get('step'), 'work_layer': work_layer,
                        'affected_layers': affected_layers, 'units': units},
                ocr_text=ocr.get('text', ''), plan_sha256=reviewed_sha256, manual_confirmation=True,
                allow_ocr_fallback=ocr_fallback).get('approved_for_assistant_flow') is True
        def group_check(_root, group, job_name_value, step_name_value):
            if group != step_obj.group or job_name_value != job_name or step_name_value != step_name:
                return False
            current_gateway = genesis_setup.inspect_instance_context(pid)
            if current_gateway.get('job') != job_name or current_gateway.get('step') != step_name:
                return False
            current_work = root.COM('get_work_layer')
            if isinstance(current_work, bool) or not isinstance(current_work, int) or current_work != 0 or str(root.COMANS).strip() != layer_names[0]:
                return False
            current_affect = root.COM('get_affect_layer')
            if isinstance(current_affect, bool) or not isinstance(current_affect, int) or current_affect != 0 or set(str(root.COMANS).split()) != set(layer_names):
                return False
            current_unit = root.COM('get_units')
            if isinstance(current_unit, bool) or not isinstance(current_unit, int) or current_unit != 0 or str(root.COMANS).strip().lower() != 'mm':
                return False
            current_ocr = screen_ocr().get('text', '')
            if ocr_fallback:
                return True
            return job_name in current_ocr and step_name in current_ocr
        before_snapshots = {}
        before_errors = {}
        for layer in layer_names:
            try:
                before_snapshots[layer] = read_layer_features(job_name, step_name, layer, 'mm', 'all')['raw_lines']
            except Exception as exc:
                before_errors[layer] = str(exc)
        if before_errors:
            raise RuntimeError(f'pre-write INFO snapshot failed for layers {before_errors}; no feature commands were sent')
        from feature_write_execute import execute_reviewed_with_gate
        result = execute_reviewed_with_gate(root, pid, job_name, step_name, layer_names, features, canonical,
            group_check, live_evidence, build_manifest=_build_feature_manifest, canonicalize=_canonical_feature_manifest)
        readback = {}
        result['write_status'] = result.get('status', 'unknown')
        try:
            from feature_raw_diff import compare_raw_snapshots
            for layer in layer_names:
                try:
                    after_snapshot = read_layer_features(job_name, step_name, layer, 'mm', 'all')
                    delta = compare_raw_snapshots(before_snapshots[layer], after_snapshot['raw_lines'])
                    parsed = _analyze_feature_records(after_snapshot['raw_lines'])
                    readback[layer] = {'status': 'read', 'before_count': len(before_snapshots[layer]),
                                       'after_count': len(after_snapshot['raw_lines']), 'delta': delta,
                                       'raw_lines': after_snapshot['raw_lines'],
                                       'indexed_feature_counts': {kind: sum(1 for item in parsed['features'] if item.get('kind') == kind) for kind in ('line', 'arc', 'pad')},
                                       'analysis_warnings': parsed['warnings']}
                except Exception as exc:
                    readback[layer] = {'status': 'read_failed', 'before_count': len(before_snapshots[layer]),
                                       'error': str(exc)}
            result['info_readback'] = readback
            result['info_readback_status'] = ('all_layers_reviewed' if all(item.get('status') == 'read' and item['delta'].get('status') != 'indeterminate' for item in readback.values()) else 'partial_or_indeterminate')
        except Exception as exc:
            result['info_readback'] = readback
            result['info_readback_status'] = 'failed'
            result['info_readback_error'] = str(exc)
    result['readback_next_step'] = {'tool': 'analyze_layer_features', 'job_name': job_name, 'step_name': step_name,
                                    'layer_names': list(layer_names), 'unit': 'mm', 'mode': 'all'}
    result['warning'] = 'INFO read-back was collected automatically when possible; inspect each layer status and delta. Expected command strings are not INFO records. INFO raw-line changes are not provenance proof and concurrent edits can race. A failed post-write read-back does not undo commands already sent.'
    return result


@mcp.tool()
def read_layer_features(job_name: str, step_name: str, layer_name: str, unit: str = 'mm', mode: str = 'all') -> dict[str, Any]:
    """Read raw indexed layer FEATURES without discarding contour or unknown records."""
    for name, value in [('job_name', job_name), ('step_name', step_name), ('layer_name', layer_name)]:
        if not isinstance(value, str) or not re.fullmatch(r'[A-Za-z0-9_.+-]{1,128}', value):
            raise ValueError(f'{name} contains unsupported characters')
    if mode not in {'all', 'selected', 'break_sr'}:
        raise ValueError('mode must be all, selected, or break_sr')
    if unit not in {'mm', 'inch', ''}:
        raise ValueError("unit must be 'mm', 'inch', or empty")
    option = {'all': 'feat_index', 'selected': 'feat_index+select', 'break_sr': 'feat_index+break_sr'}[mode]
    args = f'-t layer -e {job_name}/{step_name}/{layer_name} -d FEATURES -o {option}'
    with _genesis_lock:
        lines = _get_root().INFO(args, unit=unit)
    counts: dict[str, int] = {}
    unknown_headers = 0
    for line in lines:
        match = re.match(r'^\s*#\d+\s+#([A-Za-z]+)(?:\s|$)', line)
        if match:
            code = match.group(1)
            kind = {'L': 'line', 'A': 'arc', 'P': 'pad', 'S': 'surface', 'T': 'text'}.get(code)
            if kind:
                counts[kind] = counts.get(kind, 0) + 1
            else:
                unknown_headers += 1
    return {'job_name': job_name, 'step_name': step_name, 'layer_name': layer_name,
            'unit': unit or None, 'mode': mode, 'info_args': args, 'raw_lines': lines, 'indexed_feature_counts': counts,
            'unknown_indexed_header_count': unknown_headers,
            'note': ('Counts cover recognized indexed headers only; surface contours and other records remain in raw_lines.'
                     + (' INFO units were omitted; output units are unspecified.' if not unit else ''))}


def _analyze_feature_records(lines: list[str]) -> dict[str, Any]:
    """Parse documented indexed primitive fields; retain raw data on any error."""
    features: list[dict[str, Any]] = []
    warnings: list[str] = []
    mapping = {'L': 'line', 'A': 'arc', 'P': 'pad', 'S': 'surface', 'T': 'text'}
    def finite(token: str) -> float:
        value = float(token)
        if not math.isfinite(value):
            raise ValueError('non-finite coordinate or angle')
        return value
    current = None
    seen_indices = set()
    for number, line in enumerate(lines, 1):
        match = re.match(r'^\s*#(\d+)\s+#([A-Za-z]+)(?:\s|$)', line)
        if not match:
            if current is not None:
                current['following_records'].append(line)
            elif line.strip() and not line.lstrip().startswith('###'):
                warnings.append(f'line {number}: record precedes first indexed feature; retained in raw_lines')
            continue
        code = match.group(2)
        index = int(match.group(1))
        duplicate_index = index in seen_indices
        if duplicate_index:
            warnings.append(f'line {number}: duplicate feature index {index}; identity is ambiguous')
        seen_indices.add(index)
        current = {'index': index, 'kind': mapping.get(code, 'unknown'),
                   'duplicate_index': duplicate_index, 'raw': line, 'following_records': []}
        features.append(current)
        if code not in {'L', 'A', 'P'}:
            if code not in mapping:
                warnings.append(f'line {number}: unsupported feature type {code}')
            continue
        try:
            fields = line[match.end():].split(';', 1)[0].split()
            if code == 'L':
                x1, y1, x2, y2 = map(finite, fields[:4])
                symbol, polarity, dcode = fields[4:7]
                current.update(start=[x1, y1], end=[x2, y2], symbol=symbol, polarity=polarity, dcode=int(dcode))
            elif code == 'P':
                x, y = map(finite, fields[:2])
                symbol, polarity, dcode, angle, mirror = fields[2:7]
                current.update(position=[x, y], symbol=symbol, polarity=polarity, dcode=int(dcode), angle=finite(angle), mirror=mirror)
            else:
                x1, y1, x2, y2, xc, yc = map(finite, fields[:6])
                symbol, polarity, dcode, clockwise = fields[6:10]
                current.update(start=[x1, y1], end=[x2, y2], center=[xc, yc], symbol=symbol,
                               polarity=polarity, dcode=int(dcode), clockwise=clockwise)
            expected = {'L': 7, 'P': 7, 'A': 10}[code]
            if len(fields) > expected:
                current['extra_fields'] = fields[expected:]
                warnings.append(f'line {number}: extra {current["kind"]} fields preserved')
            if current['polarity'] not in ('P', 'N'):
                warnings.append(f'line {number}: unrecognized polarity {current["polarity"]!r}')
            if code == 'P' and current['mirror'] not in ('Y', 'N'):
                warnings.append(f'line {number}: unrecognized mirror code {current["mirror"]!r}')
            if code == 'A' and current['clockwise'] not in ('Y', 'N'):
                warnings.append(f'line {number}: unrecognized arc direction {current["clockwise"]!r}')
        except (ValueError, IndexError) as exc:
            current['parse_error'] = str(exc)
            warnings.append(f'line {number}: cannot parse {current["kind"]}: {exc}')
    return {'features': features, 'warnings': warnings}


@mcp.tool()
def compare_single_primitive_readback(before: list[str], after: list[str], unit: str) -> dict[str, Any]:
    """Compare raw primitive snapshots offline; does not connect or write Genesis.

    Reports only an exact single-record addition when the limited parser accepts
    both snapshots. It does not prove geometry, completeness, provenance or user approval.
    """
    from feature_readback import compare_single_primitive
    if not isinstance(unit, str) or unit not in ('mm', 'inch'):
        raise ValueError("unit must be explicit 'mm' or 'inch'")
    if not isinstance(before, list) or not isinstance(after, list):
        raise ValueError('snapshots must be lists of strings')
    for snapshot in (before, after):
        if len(snapshot) > 100000 or any(not isinstance(line, str) or len(line) > 65536 for line in snapshot):
            raise ValueError('snapshot exceeds safety limits')
    return compare_single_primitive(before, after, unit)


@mcp.tool()
def compare_expected_info_additions(before: list[str], after: list[str], expected: list[str], unit: str) -> dict[str, Any]:
    """Compare exact expected raw INFO records, offline and without Genesis writes."""
    from feature_readback import compare_expected_raw_additions
    return compare_expected_raw_additions(before, after, expected, unit)


@mcp.tool()
def compare_layer_feature_snapshots(before: dict[str, Any], after: dict[str, Any]) -> dict[str, Any]:
    """Compare two previously captured layer FEATURES snapshots without connecting to Genesis.

    Equality describes normalized raw records only, not geometry, completeness or authorship.
    """
    from feature_raw_diff import compare_raw_snapshots

    if not isinstance(before, dict) or not isinstance(after, dict):
        raise ValueError('snapshots must be objects returned by read_layer_features')
    for field in ('job_name', 'step_name', 'layer_name'):
        for snapshot in (before, after):
            value = snapshot.get(field)
            if not isinstance(value, str) or not re.fullmatch(r'[A-Za-z0-9_.+-]{1,128}', value):
                raise ValueError(f'invalid snapshot {field}')
        if before[field] != after[field]:
            raise ValueError(f'snapshot {field} mismatch')
    for field, allowed in (('unit', ('mm', 'inch')), ('mode', ('all', 'selected', 'break_sr'))):
        if before.get(field) not in allowed or after.get(field) != before.get(field):
            raise ValueError(f'snapshot {field} must be explicit and identical')
    for snapshot in (before, after):
        raw = snapshot.get('raw_lines')
        if not isinstance(raw, list) or len(raw) > 100000 or any(not isinstance(line, str) or len(line) > 65536 for line in raw):
            raise ValueError('snapshot raw_lines are malformed or exceed safety limits')
    result = compare_raw_snapshots(before.get('raw_lines'), after.get('raw_lines'))
    result['target'] = {key: before[key] for key in ('job_name', 'step_name', 'layer_name', 'unit', 'mode')}
    return result


@mcp.tool()
def inspect_current_geometry(unit: str = 'mm') -> dict[str, Any]:
    """Inspect the currently connected Genesis Job/Step and all its layer geometry."""
    with _genesis_lock:
        root = _get_root()
        jobs = root.jobs
        from GenesisInterface.GenesisClasses import Genesis
        current_job = Genesis.get_current_job()
        current_step = Genesis.get_current_step()
        if not current_job or current_job not in jobs:
            raise RuntimeError('current Genesis Job is not available from the active session')
        if current_step not in jobs[current_job].steps:
            raise RuntimeError('current Genesis Step is not available from the active session')
    return query_step_geometry(current_job, current_step, None, unit)
@mcp.tool()
def query_step_geometry(job_name: str, step_name: str, layer_names: list[str] | None = None, unit: str = 'mm') -> dict[str, Any]:
    """Query and analyze every requested Step layer in one MCP call."""
    if not isinstance(job_name, str) or not re.fullmatch(r'[A-Za-z0-9_.+-]{1,128}', job_name):
        raise ValueError('job_name contains unsupported characters')
    if not isinstance(step_name, str) or not re.fullmatch(r'[A-Za-z0-9_.+-]{1,128}', step_name):
        raise ValueError('step_name contains unsupported characters')
    if unit not in ('mm', 'inch', ''):
        raise ValueError("unit must be 'mm', 'inch', or empty")
    if layer_names is None:
        info = get_step_info(job_name, step_name)
        layer_names = list(info.get('layers', []))
        if any(not isinstance(layer, str) for layer in layer_names):
            raise ValueError('Step info returned malformed layer names')
    if not isinstance(layer_names, list) or not 1 <= len(layer_names) <= 100:
        raise ValueError('layer_names must contain 1 to 100 names')
    if any(not isinstance(layer, str) or not re.fullmatch(r'[A-Za-z0-9_.+-]{1,128}', layer) for layer in layer_names) or len(set(layer_names)) != len(layer_names):
        raise ValueError('layer_names must be supported and unique')
    analyses = []
    for layer in layer_names:
        try:
            analysis = analyze_layer_features(job_name, step_name, layer, unit, 'all')
            analyses.append({'layer': layer, 'success': True, 'analysis': analysis,
                             'geometry_summary': {'indexed_feature_counts': analysis.get('indexed_feature_counts', {}),
                                                  'texts': len(analysis.get('text_records', [])),
                                                  'surfaces': len(analysis.get('surface_records', [])),
                                                  'warnings': analysis.get('warnings', []) + analysis.get('detail_warnings', [])}})
        except Exception as exc:
            analyses.append({'layer': layer, 'success': False, 'error': str(exc)})
    aggregate_counts: dict[str, int] = {}
    aggregate_texts = 0
    aggregate_surfaces = 0
    for item in analyses:
        if not item['success']:
            continue
        summary = item['geometry_summary']
        for kind, count in summary['indexed_feature_counts'].items():
            aggregate_counts[kind] = aggregate_counts.get(kind, 0) + count
        aggregate_texts += summary['texts']
        aggregate_surfaces += summary['surfaces']
    return {'job_name': job_name, 'step_name': step_name, 'unit': unit, 'layers': analyses,
            'successful_layers': sum(item['success'] for item in analyses),
            'failed_layers': sum(not item['success'] for item in analyses),
            'aggregate_geometry_summary': {'indexed_feature_counts': aggregate_counts,
                                           'texts': aggregate_texts, 'surfaces': aggregate_surfaces},
            'warning': 'Per-layer INFO reads are not one atomic snapshot; layers may change during the query.'}


@mcp.tool()
def analyze_layer_features(job_name: str, step_name: str, layer_name: str, unit: str = 'mm', mode: str = 'all') -> dict[str, Any]:
    """Read and conservatively analyze indexed layer geometry; raw records are preserved."""
    result = read_layer_features(job_name, step_name, layer_name, unit, mode)
    result.update(_analyze_feature_records(result['raw_lines']))
    from feature_analysis import parse_feature_info
    details = parse_feature_info(result['raw_lines'])
    result['text_records'] = details['texts']
    result['surface_records'] = details['surfaces']
    result['surface_summaries'] = details['surface_summaries']
    result['detail_warnings'] = details['warnings']
    result['note'] += ' Coordinates and angles use native INFO output; unsupported contour records are preserved raw. Parsing is not a lossless reconstruction.'
    return result


@mcp.tool()
def analyze_selected_layers(job_name: str, step_name: str, layer_names: list[str], unit: str = 'mm') -> dict[str, Any]:
    """Read and analyze a caller-specified batch of layers, stopping on first failure."""
    if not isinstance(layer_names, list):
        raise ValueError('layer_names must contain 1 to 100 names')
    layers = tuple(layer_names)
    if not 1 <= len(layers) <= 100:
        raise ValueError('layer_names must contain 1 to 100 names')
    if any(not isinstance(name, str) or not re.fullmatch(r'[A-Za-z0-9_.+-]{1,128}', name) for name in layers):
        raise ValueError('layer_names contain unsupported names')
    if len(set(layers)) != len(layers):
        raise ValueError('layer_names must not contain duplicates')
    for name, value in [('job_name', job_name), ('step_name', step_name)]:
        if not isinstance(value, str) or not re.fullmatch(r'[A-Za-z0-9_.+-]{1,128}', value):
            raise ValueError(f'{name} contains unsupported characters')
    if unit not in ('mm', 'inch', ''):
        raise ValueError("unit must be 'mm', 'inch', or empty")
    with _genesis_lock:
        root = _get_root()
        job = _get_job(root, job_name)
        steps = job.steps
        if step_name not in steps:
            raise ValueError(f'Step not found: {step_name}')
        available = set(steps[step_name].layers.keys())
        missing = [name for name in layers if name not in available]
        if missing:
            raise ValueError(f'Layers not found in Step: {missing}')
        results = []
        for name in layers:
            try:
                results.append({'layer': name, 'success': True,
                                'analysis': analyze_layer_features(job_name, step_name, name, unit, 'all')})
            except Exception as exc:
                results.append({'layer': name, 'success': False, 'error': str(exc)})
                break
    return {'job_name': job_name, 'step_name': step_name, 'unit': unit or None,
            'requested_layers': list(layers), 'layers': results,
            'complete': len(results) == len(layers) and all(item['success'] for item in results),
            'warning': 'Only requested layers are covered. Reads are not atomic, and success does not prove all geometry was parsed. INFO may create temporary files.'}


@mcp.tool()
def analyze_step_layers(job_name: str, step_name: str, unit: str = 'mm', max_layers: int = 100) -> dict[str, Any]:
    """Analyze each layer of a Step with INFO; stop on error and retain completed results.

    This may generate large responses and INFO temporary files. Analysis is not
    an atomic snapshot against manual edits or other Genesis clients.
    """
    for name, value in [('job_name', job_name), ('step_name', step_name)]:
        if not isinstance(value, str) or not re.fullmatch(r'[A-Za-z0-9_.+-]{1,128}', value):
            raise ValueError(f'{name} contains unsupported characters')
    if unit not in {'mm', 'inch', ''}:
        raise ValueError("unit must be 'mm', 'inch', or empty")
    if isinstance(max_layers, bool) or not isinstance(max_layers, int) or not 1 <= max_layers <= 100:
        raise ValueError('max_layers must be between 1 and 100')
    with _genesis_lock:
        root = _get_root()
        job = _get_job(root, job_name)
        steps = job.steps
        if step_name not in steps:
            raise ValueError(f'Step not found: {step_name}')
        names = sorted(steps[step_name].layers.keys())
        if len(names) > max_layers:
            raise ValueError(f'Step has {len(names)} layers; exceeds max_layers={max_layers}; use analyze_selected_layers in batches')
        results = []
        for name in names:
            try:
                data = analyze_layer_features(job_name, step_name, name, unit, 'all')
                results.append({'layer': name, 'success': True, 'analysis': data})
            except Exception as exc:
                results.append({'layer': name, 'success': False, 'error': str(exc)})
                break
        totals: dict[str, int] = {}
        unknown_total = 0
        for item in results:
            if item['success']:
                unknown_total += item['analysis']['unknown_indexed_header_count']
                for kind, count in item['analysis']['indexed_feature_counts'].items():
                    totals[kind] = totals.get(kind, 0) + count
        return {'job_name': job_name, 'step_name': step_name, 'unit': unit or None,
                'layers': results, 'completed_layer_count': sum(item['success'] for item in results),
                'total_layer_count': len(names), 'indexed_feature_counts': totals,
                'unknown_indexed_header_count': unknown_total,
                'complete': len(results) == len(names) and all(item['success'] for item in results),
                'warning': 'Counts include recognized indexed headers in completed layers only, not all possible features. Not atomic against other clients or manual Genesis edits; INFO may create temporary files. complete and success indicate reads completed, not that every geometry record was parsed or verified; inspect warnings and raw lines.'}


@mcp.tool()
def get_layer_info(job_name: str, step_name: str, layer_name: str) -> dict[str, Any]:
    """获取指定图层的类型、上下文、极性、属性和 Feature 统计。"""
    with _genesis_lock:
        root = _get_root()
        job = _get_job(root, job_name)
        steps = job.steps
        if step_name not in steps:
            raise ValueError(f"Job {job_name} 中不存在 Step: {step_name}")
        layers = steps[step_name].layers
        if layer_name not in layers:
            raise ValueError(f"Step {step_name} 中不存在图层: {layer_name}")
        layer = layers[layer_name]
        return {
            "job_name": job_name,
            "step_name": step_name,
            "layer_name": layer_name,
            "type": layer.type,
            "base_type": layer.base_type,
            "context": layer.context,
            "polarity": layer.polarity,
            "side": layer.side,
            "attributes": _json_value(layer.attributes),
            "feature_histogram": _json_value(layer.feature_hist),
            "is_empty": layer.isLayerEmpty,
        }


@mcp.tool()
def get_copper_area(
    job_name: str,
    step_name: str,
    top_layer: str = "",
    bottom_layer: str = "",
    drill_layers: list[str] | None = None,
    thickness: float = 0,
) -> dict[str, Any]:
    """计算 Step 铜面积；计算在 Genesis 中执行，可能写入临时文件。"""
    if not top_layer and not bottom_layer:
        raise ValueError("top_layer 和 bottom_layer 至少提供一个。")
    with _genesis_lock:
        root = _get_root()
        job = _get_job(root, job_name)
        steps = job.steps
        if step_name not in steps:
            raise ValueError(f"Job {job_name} 中不存在 Step: {step_name}")
        step = steps[step_name]
        step.open()
        try:
            return _json_value(
                step.getCopperArea(
                    topLayer=top_layer,
                    botLayer=bottom_layer,
                    drlList=drill_layers or [],
                    thickness=thickness,
                )
            )
        finally:
            step.clear_all()


@mcp.tool()
def get_exposed_copper_area(
    job_name: str,
    step_name: str,
    top_layer: str = "",
    bottom_layer: str = "",
    top_mask: str = "",
    bottom_mask: str = "",
    drill_layers: list[str] | None = None,
    thickness: float = 0,
    mask_mode: str = "or",
) -> dict[str, Any]:
    """计算指定防焊开窗下的暴露铜面积。"""
    if not top_layer and not bottom_layer:
        raise ValueError("top_layer 和 bottom_layer 至少提供一个。")
    if top_layer and not top_mask:
        raise ValueError("提供 top_layer 时必须同时提供 top_mask。")
    if bottom_layer and not bottom_mask:
        raise ValueError("提供 bottom_layer 时必须同时提供 bottom_mask。")
    if mask_mode not in {"or", "and"}:
        raise ValueError("mask_mode 仅支持 or 或 and。")

    with _genesis_lock:
        root = _get_root()
        job = _get_job(root, job_name)
        steps = job.steps
        if step_name not in steps:
            raise ValueError(f"Job {job_name} 中不存在 Step: {step_name}")
        step = steps[step_name]
        step.open()
        try:
            return _json_value(
                step.getExposedCopperArea(
                    topLayer=top_layer,
                    botLayer=bottom_layer,
                    topMask=top_mask,
                    botMask=bottom_mask,
                    drlList=drill_layers or [],
                    thickness=thickness,
                    mask_mode=mask_mode,
                )
            )
        finally:
            step.clear_all()


@mcp.tool()
def export_job_archive(job_name: str, target_tgz_path: str, overwrite: bool = False) -> dict[str, Any]:
    """将 Job 导出为 TGZ；覆盖已有文件必须显式设置 overwrite=true。

    Genesis 10.05 的 `export_job` 只接受已存在的**目录**作为 path 参数，并在其中
    自行生成 `<job>.tgz`；直接传文件路径会返回 112111（目录不存在或不可写）。
    这里把目标文件的父目录交给 Genesis，再把产物改成调用方指定的文件名。
    """
    target = Path(target_tgz_path).expanduser().resolve()
    export_dir = target.parent
    if not export_dir.is_dir():
        raise FileNotFoundError(f"目标目录不存在: {export_dir}")
    if target.exists() and not overwrite:
        raise FileExistsError(f"目标文件已存在；如确认覆盖，请设置 overwrite=true: {target}")
    produced = export_dir / f"{job_name}.tgz"
    if produced != target and produced.exists() and not overwrite:
        raise FileExistsError(
            f"Genesis 会在该目录生成 {produced.name}，该文件已存在；如确认覆盖，请设置 overwrite=true")

    with _genesis_lock:
        success = _get_root().export_job(job_name=job_name, export_path=str(export_dir))
    if not success:
        raise RuntimeError(f"Genesis 导出失败或 Job 不存在: {job_name}")
    if not produced.is_file():
        raise RuntimeError(f"Genesis 报告导出成功，但未在 {export_dir} 找到 {produced.name}")
    if produced != target:
        if target.exists():
            target.unlink()
        produced.replace(target)
    return {"status": "success", "path": str(target), "size": target.stat().st_size}


def main() -> None:
    """Run the MCP server over stdio for local MCP clients."""
    try:
        mcp.run(transport="stdio")
    finally:
        _shutdown_genesis()


if __name__ == "__main__":
    main()
