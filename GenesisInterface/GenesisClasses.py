from __future__ import annotations

import re, sys, time, os, math, copy
import subprocess
from datetime import datetime

from Public import PublicFuncs
import weakref
import socket
import threading
from typing import *
from GenesisInterface.GenesisEnum import *
import shlex
from asq import query
try:
    from Xlib import display, X
except:
    pass
import ctypes

# psutil is imported lazily on purpose: on the customer Windows host, a process that
# has imported psutil is denied PROCESS_VM_READ on unrelated processes such as
# get.exe (measured: OpenProcess(0x0410, get.exe) -> WinError 5 after
# `import psutil`, while a psutil-free process reads the field fine, and the
# denial is inherited by child processes). The Job/Step read path therefore
# must not load psutil; liveness uses OpenProcess/GetExitCodeProcess instead.

#region 自动调试的root获取
def getGenesisRoot() -> 'Root':
    """获取genesis root对象，用于自动调试"""
    pidList = PublicFuncs.get_pid_list()
    if PublicFuncs.is_dev_mode() and PublicFuncs.IS_WINDOWS() and len(pidList) == 1 and 'JOB' not in os.environ:
        root = Root(GenesisMode.SOCKET)
        root.set_pid(pidList[0])
        return root
    else:
        print('进入调试模式失败')
        return Root()
#endregion
def _area_float_tokens(comans: str) -> List[float]:
    values: List[float] = []
    for token in (comans or '').split():
        try:
            values.append(float(token))
        except ValueError:
            continue
    return values


def _parse_area_report(text: str, comans: str, label: str, want_top: bool, want_bot: bool) -> Dict[str, Any]:
    """Parse a copper/exposed-area report across Genesis output variants.

    Genesis 10.05 returns only the total area on COMANS and prints per-layer
    values in the out_file ("1st layer copper : 41.369 sq/mm (2%)"); other builds
    also print "Total copper" and "Percentage" lines and return two COMANS
    values. Both shapes are accepted; missing numbers are reported instead of
    raising IndexError.
    """
    tokens = _area_float_tokens(comans)
    warnings: List[str] = []

    def search(pattern: str):
        return re.search(pattern, text, re.MULTILINE)

    total_match = search(rf'Total\s+{label}\s*:\s*(\d+\.?\d*)')
    percent_match = search(r'Percentage\s*:\s*(\d+\.?\d*)')
    top_match = search(rf'1st\s+layer\s+{label}\s*:\s*(\d+\.?\d*)\s+sq/mm\s+\((\d+\.?\d*)%\)')
    bot_match = search(rf'2nd\s+layer\s+{label}\s*:\s*(\d+\.?\d*)\s+sq/mm\s+\((\d+\.?\d*)%\)')

    top_copper = float(top_match.group(1)) if top_match else 0.0
    top_percent = float(top_match.group(2)) if top_match else 0.0
    bot_copper = float(bot_match.group(1)) if bot_match else 0.0
    bot_percent = float(bot_match.group(2)) if bot_match else 0.0

    if len(tokens) >= 1:
        total_copper = tokens[0]
    elif total_match:
        total_copper = float(total_match.group(1))
    elif want_top and want_bot and (top_match or bot_match):
        total_copper = top_copper + bot_copper
    else:
        total_copper = 0.0
        warnings.append(f'total {label} area was not reported by Genesis')

    if len(tokens) >= 2:
        percentage = tokens[1]
    elif percent_match:
        percentage = float(percent_match.group(1))
    else:
        percentage = 0.0
        warnings.append(f'{label} percentage was not reported by Genesis')

    if want_top and not top_match:
        warnings.append('1st layer value was not reported')
    if want_bot and not bot_match:
        warnings.append('2nd layer value was not reported')

    return {
        'totalCopper': total_copper,
        'percentage': percentage,
        'topCopper': top_copper if want_top else 0.0,
        'topPercentage': top_percent if want_top else 0.0,
        'botCopper': bot_copper if want_bot else 0.0,
        'botPercentage': bot_percent if want_bot else 0.0,
        'rawComans': (comans or '').strip(),
        'warnings': warnings,
    }


class Genesis:
    #region genesis基础设置
    prefix = '@%#%@'  # genesis命令的标准前缀
    mode = GenesisMode.PIPE  # genesis的模式 1.PIPE命令行的管道模式，内部运行 2.GATEWAY网关，用于外部运行 3.SOCKET套接字，主要用于外部调试
    pid = os.getpid()  # genesis的进程号
    tmp = 'python_script.' + str(time.time()) + f".{pid}"
    tmp_dir = PublicFuncs.TMP_DIR()
    tmp_file = os.path.join(tmp_dir, tmp).replace('\\', '/')
    vof = False
    errs = PublicFuncs.getGenesisErrs()
    # errs = ''
    #endregion
    #region 套接字字段
    socket_open = False  # 检测是否已存在一个套接字连接
    sf = None
    sock = None
    port = 56753
    remote = '127.0.0.1'
    socket_server = None  # 套接字服务进程
    cleanup_uncertain = False  # failure evidence survives resource-handle cleanup
    #endregion
    #region gateway字段
    gateway_open = False  # 检测是否已存在一个网关连接
    gateway_proc = None  # gateway连接子线程
    _gateway_communication_lock = threading.RLock()
    #endregion
    #region 进程级 Job/Step 读取状态
    last_context_error = ''  # 上一次读取失败的原因；空字符串表示最近一次读取没有失败
    last_context_state = ''  # 'open'（有值）/ 'empty'（可读但为空，即未打开）/ 'unreadable'（读不到）
    #endregion
    #region 类析构函数 释放资源
    @classmethod
    def _CLEANUP_CLASS(cls):
        errors = []
        if Genesis.cleanup_uncertain:
            errors.append('Previous cleanup remains unverified; inspect Genesis and decide whether a manual restart is needed')
        stream, sock = Genesis.sf, Genesis.sock
        proc, worker = Genesis.gateway_proc, Genesis.socket_server
        if stream is not None:
            try:
                stream.write('@%#%@CLOSEDOWN\n')
                stream.flush()
            except Exception as exc:
                errors.append(f'Socket CLOSEDOWN: {exc}')
            try:
                stream.close()
            except Exception as exc:
                errors.append(f'Socket stream close: {exc}')
        if sock is not None:
            try:
                sock.close()
            except Exception as exc:
                errors.append(f'Socket close: {exc}')
        if worker is not None and stream is None:
            errors.append('Socket startup did not establish a control stream; script exit cannot be verified. Check Genesis and decide whether to restart it manually.')
        if worker is not None:
            try:
                worker.join(timeout=5)
                if worker.is_alive():
                    errors.append('Genesis Socket script did not exit within 5 seconds. Stop further commands; check Genesis and decide whether to restart it manually (unsaved work may be lost).')
                else:
                    Genesis.socket_server = None
            except Exception as exc:
                errors.append(f'Socket worker exit cannot be verified: {exc}; check Genesis and decide whether to restart it manually')
        elif stream is not None:
            errors.append('Socket script exit cannot be verified (not started by this process)')
        socket_cleanup_errors = bool(errors)
        if socket_cleanup_errors:
            Genesis.cleanup_uncertain = True
        if proc is not None:
            try:
                if proc.poll() is None:
                    # Gateway accepts a dot on stdin as a graceful close.  Do
                    # this before killing the process so the target session is
                    # not left with a half-processed command.
                    if proc.stdin is not None:
                        try:
                            proc.stdin.write('.\n')
                            proc.stdin.flush()
                        except (BrokenPipeError, OSError):
                            pass
                    try:
                        proc.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        proc.kill()
                        proc.wait(timeout=5)
                else:
                    proc.wait(timeout=5)
                for pipe in (proc.stdin, proc.stdout, proc.stderr):
                    if pipe is not None:
                        pipe.close()
            except Exception as exc:
                errors.append(f'Gateway cleanup: {exc}')
            else:
                Genesis.gateway_proc = None
        Genesis.sf = None
        Genesis.sock = None
        Genesis.socket_open = False
        Genesis.gateway_open = False
        try:
            if os.path.isfile(Genesis.tmp_file):
                os.unlink(Genesis.tmp_file)
        except OSError as exc:
            errors.append(f'Temporary file cleanup: {exc}')
        if errors:
            Genesis.cleanup_uncertain = True
            raise RuntimeError('; '.join(errors))
        Genesis.cleanup_uncertain = False
    #endregion
    #region 改变genesis模式
    @classmethod
    def changeMode(cls,mode:GenesisMode):
        if not PublicFuncs.IS_WINDOWS() and mode == GenesisMode.SOCKET:
            raise Exception('套接字模式只能运行在windows上')
        Genesis.mode = mode
    #endregion
    #region 改变pid
    @classmethod
    def set_pid(cls, pid):
        if Genesis.mode == GenesisMode.GATEWAY:
            Genesis.init_gateway(pid)
        elif Genesis.mode == GenesisMode.SOCKET:
            Genesis.init_socket(pid)
        else:
            raise Exception('当前处于pipe模式，不需要改变pid')
    #endregion
    #region 初始化套接字
    @classmethod
    def init_socket(cls, pid):
        # Never replace an existing or uncertain worker without verified cleanup.
        if Genesis.cleanup_uncertain or Genesis.socket_open or Genesis.socket_server is not None or Genesis.sf is not None or Genesis.sock is not None:
            raise RuntimeError('Socket session already exists or cleanup is unverified; disconnect and inspect Genesis before reconnecting')
        # 设置pid
        Genesis.pid = pid
        # 启动套接字服务
        if Genesis.is_service_running(Genesis.remote, Genesis.port):
            raise RuntimeError('Socket port is already in use; refusing to attach to an unverified Genesis service')
        Genesis.socket_server = threading.Thread(target=Genesis.run_socket_server, args=(sys.executable, os.path.join(PublicFuncs.PROJECT_ROOT_DIRECTORY(), 'GenesisInterface/server.py').replace('\\', '/'), Genesis.__get_job(), Genesis.__get_step()), daemon=True)
        Genesis.socket_server.start()
        # Gateway script startup time varies considerably by Genesis version and
        # machine load. Poll for readiness instead of relying on a fixed sleep.
        deadline = time.monotonic() + 15
        last_error = None
        while time.monotonic() < deadline:
            if not Genesis.socket_server.is_alive():
                raise RuntimeError('Genesis Socket startup script exited before the service became ready')
            candidate = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            candidate.settimeout(min(1.0, max(0.1, deadline - time.monotonic())))
            try:
                candidate.connect((Genesis.remote, Genesis.port))
                Genesis.sock = candidate
                break
            except OSError as exc:
                last_error = exc
                candidate.close()
                time.sleep(0.1)
        else:
            raise TimeoutError(f'Genesis Socket service did not become ready within 15 seconds: {last_error}')
        try:
            Genesis.sf = Genesis.sock.makefile('rw')
            Genesis.socket_open = True
            Genesis.inherit_environment()
        except Exception:
            # Do not leave a partially initialized transport behind; the owner
            # can then use the usual cleanup/quarantine path safely.
            try:
                Genesis._CLEANUP_CLASS()
            except Exception:
                pass
            raise
    #endregion
    #region 检查服务是否运行（单次检测）
    @staticmethod
    def is_service_running(host, port, timeout=1):
        try:
            with socket.create_connection((host, port), timeout=timeout):
                return True
        except (socket.timeout, ConnectionRefusedError, OSError):
            return False
    #endregion
    #region 启动套接字服务
    @staticmethod
    def run_socket_server(name: str, parameter: str, job: str, step: str):
        # Socket is intentionally bootstrapped by Gateway's script_run service;
        # unlike Gateway attachment, it cannot connect by PID alone.
        subprocess.run(
            f'"{PublicFuncs.GATEWAY(True)}" %{Genesis.pid:d}@{socket.gethostname()}.{socket.gethostname()} '
            f'"COM script_run,name={name:s},dirmode=global,params={parameter:s},env1=JOB={job},env2=STEP={step}"',
            shell=True)
    #endregion
    #region 套接字获取链接的genesis的环境变量
    @classmethod
    def inherit_environment(cls):
        Genesis.send_cmd("GETENVIRONMENT", "")
        environment = {}
        for _ in range(4096):
            reply = Genesis.get_reply().rstrip('\r\n')
            if reply == 'END':
                # The peer is not authenticated. Never let it replace process
                # configuration, PATH, Python settings or OCR consent flags.
                for key in ('JOB', 'STEP'):
                    if key in environment:
                        os.environ[key] = environment[key]
                    else:
                        os.environ.pop(key, None)
                return
            if len(reply) > 65536 or '=' not in reply:
                raise RuntimeError('Malformed or oversized Socket environment response')
            var, value = reply.split('=', 1)
            if not var or '\x00' in var or '\x00' in value:
                raise RuntimeError('Malformed Socket environment variable')
            if var in ('JOB', 'STEP') and var in environment:
                raise RuntimeError(f'Duplicate Socket environment variable: {var}')
            environment[var] = value
        raise RuntimeError('Socket environment response exceeded 4096 entries')
    #endregion
    #region 套接字发送指令
    @classmethod
    def send_command_to_socket(cls, cmd, args=''):
        if not Genesis.socket_open:
            raise Exception("没有设置pid")
        wsp = ' ' * (len(args) > 0)
        cmd = Genesis.prefix + cmd + wsp + args + '\n'
        Genesis.sf.write(cmd)
        Genesis.sf.flush()
    #endregion
    #region 初始化gateway
    @staticmethod
    def _verify_target_process(pid) -> None:
        """确认 PID 是运行中的 Genesis 进程（只读探针，不导入 psutil）。

        psutil/WMI 枚举在受限沙箱里可能看不到 get.exe，而且在本机导入 psutil
        还会让子进程失去读 get.exe 内存的权限，所以这里只用
        OpenProcess+GetExitCodeProcess：既能区分“在运行”和“已退出”，也不会
        影响后续 Job/Step 读取。崩溃的进程对象在别的进程仍持有句柄时可
        OpenProcess 成功，因此不能只凭句柄有效就认为进程活着。
        """
        if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0:
            raise RuntimeError(f'Genesis PID {pid!r} is not a positive process id')
        probe = PublicFuncs.probe_process(pid)
        if probe.get('alive') is True:
            return
        if probe.get('alive') is False:
            code = probe.get('exit_code')
            detail = f' (exit code {code})' if code is not None else ''
            raise RuntimeError(f'Genesis PID {pid} has already exited{detail}; start Genesis and reconnect '
                               'with the current get.exe PID')
        raise RuntimeError(f'Genesis PID {pid} is unavailable: process liveness could not be verified')

    @classmethod
    def init_gateway(cls, pid):
        cls._verify_target_process(pid)
        if Genesis.cleanup_uncertain:
            raise RuntimeError('Gateway cleanup is unverified; disconnect and inspect Genesis before reconnecting')
        if Genesis.gateway_proc is not None:
            if Genesis.gateway_proc.poll() is None:
                raise RuntimeError('Gateway session already exists; disconnect before reconnecting')
            # A previous failed startup must not be silently reused.
            Genesis.gateway_proc = None
        gateway_executable = os.path.abspath(PublicFuncs.GATEWAY(not PublicFuncs.is_incampro(pid)))
        if not os.path.isfile(gateway_executable):
            raise FileNotFoundError(f'Genesis Gateway not found: {gateway_executable}')
        if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:
            raise ValueError('Genesis PID must be a positive integer')
        cls._verify_target_process(pid)
        hostname = socket.gethostname()
        gateway_target = f'%{pid}@{hostname}.{hostname}'
        try:
            # Do not use shell=True: it makes startup depend on the caller's
            # current directory and introduces an unnecessary command parser.
            Genesis.gateway_proc = subprocess.Popen(
                [gateway_executable, gateway_target],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=None,
                text=True,
                bufsize=1,
                cwd=os.path.dirname(gateway_executable),
                shell=False,
            )
        except OSError as exc:
            Genesis.gateway_proc = None
            raise RuntimeError(f'Cannot start Genesis Gateway {gateway_executable}: {exc}') from exc
        if Genesis.gateway_proc.poll() is not None:
            code = Genesis.gateway_proc.returncode
            try:
                Genesis.gateway_proc.wait(timeout=2)
            except Exception:
                pass
            Genesis.gateway_proc = None
            raise RuntimeError(f'Genesis Gateway exited during startup (exit code {code}); target={gateway_target}')
        Genesis.pid = pid
        Genesis.gateway_open = True
    #endregion
    #region 网关发送指令
    @classmethod
    def send_command_to_gateway(cls, cmd, args=''):
        with Genesis._gateway_communication_lock:
            if not Genesis.gateway_open:
                raise RuntimeError("Genesis Gateway is not connected")
            proc = Genesis.gateway_proc
            if proc is None or proc.poll() is not None or proc.stdin is None:
                Genesis.gateway_open = False
                raise RuntimeError("Genesis Gateway process is not running")
            wsp = ' ' * (len(args) > 0)
            command = cmd + wsp + args + '\n'
            try:
                proc.stdin.write(command)
                proc.stdin.flush()
            except (BrokenPipeError, OSError) as exc:
                Genesis.gateway_open = False
                raise RuntimeError(f'Genesis Gateway write failed: {exc}') from exc
    #endregion
    #region 管道发送指令
    @classmethod
    def send_command_to_pipe(cls, cmd, args=''):
        wsp = ' ' * (len(args) > 0)
        cmd = Genesis.prefix + cmd + wsp + args + '\n'
        sys.stdout.write(cmd)
        sys.stdout.flush()
    #endregion
    #region 发送指令
    @classmethod
    def send_cmd(cls, cmd, args=''):
        if Genesis.mode == GenesisMode.PIPE:
            Genesis.send_command_to_pipe(cmd, args)
        elif Genesis.mode == GenesisMode.SOCKET:
            Genesis.send_command_to_socket(cmd, args)
        elif Genesis.mode == GenesisMode.GATEWAY:
            Genesis.send_command_to_gateway(cmd, args)
    #endregion
    #region 获取返回值
    @classmethod
    def get_reply(cls):
        reply = ''
        if Genesis.mode == GenesisMode.PIPE:
            reply = input()
        elif Genesis.mode == GenesisMode.SOCKET:
            reply = Genesis.sf.readline()
        elif Genesis.mode == GenesisMode.GATEWAY:
            with Genesis._gateway_communication_lock:
                if not Genesis.gateway_open:
                    raise RuntimeError('Genesis Gateway channel is closed or unusable; disconnect before reconnecting')
                proc = Genesis.gateway_proc
                if proc is None or proc.poll() is not None or proc.stdout is None:
                    Genesis.gateway_open = False
                    code = None if proc is None else proc.returncode
                    raise RuntimeError(f'Genesis Gateway is not running (exit code {code})')
                result = []
                reader = threading.Thread(target=lambda: result.append(proc.stdout.readline()), daemon=True)
                reader.start()
                reader.join(timeout=10)
                if reader.is_alive():
                    Genesis.gateway_open = False
                    raise TimeoutError('Genesis Gateway response timed out after 10 seconds; channel is unusable, disconnect before reconnecting')
                if not result or result[0] == '':
                    Genesis.gateway_open = False
                    code = proc.poll()
                    raise RuntimeError(f'Genesis Gateway closed stdout without a response (exit code {code})')
                reply = result[0]
        return reply
    #endregion
    #region 获取comans返回值
    @classmethod
    def get_comans(cls):
        if Genesis.mode == GenesisMode.GATEWAY:
            Genesis.send_cmd('COMANS')
        return Genesis.get_reply()
    #endregion
    #region 当前料号
    @classmethod
    def get_current_job(cls) -> str:
        _current_job = ''
        if Genesis.mode == GenesisMode.GATEWAY:
            return Genesis.__get_job()
        else:
            if 'JOB' in os.environ.keys():
                _current_job = os.environ['JOB']
            return _current_job

    @classmethod
    def __get_job(cls):
        if PublicFuncs.is_incampro(Genesis.pid):
            return Genesis.__get_top_window('JOB')
        else:
            if PublicFuncs.IS_WINDOWS():
                return Genesis.__read(PublicFuncs.JOB_ADDRESS())
            else:
                return Genesis.__search_linux('JOB')
    #endregion
    #region 当前step
    @classmethod
    def get_current_step(cls) -> str:
        """当前step"""
        _current_step = ''
        if Genesis.mode == GenesisMode.GATEWAY:
            return Genesis.__get_step()
        else:
            if 'STEP' in os.environ.keys():
                _current_step = os.environ['STEP']
            return _current_step

    @classmethod
    def __get_step(cls):
        if PublicFuncs.is_incampro(Genesis.pid):
            return Genesis.__get_top_window('STEP')
        else:
            if PublicFuncs.IS_WINDOWS():
                return Genesis.__read(PublicFuncs.STEP_ADDRESS())
            else:
                return Genesis.__search_linux('STEP')
    #endregion
    #region 读取进程地址数据
    @classmethod
    def __read(cls, address: int):
        """读取进程地址数据（权限逐级降级，失败时改用隔离进程读取）

        PROCESS_ALL_ACCESS 在受限令牌下常被拒绝（WinError 5），只读 Job/Step
        只需要 PROCESS_QUERY_INFORMATION|PROCESS_VM_READ，因此逐级降级。
        旧实现直接使用 0x1F0FFF 且忽略 OpenProcess/ReadProcessMemory 的返回值，
        于是“读不到”表现为空字符串，调用方分不清“没有打开 Job”和“没有权限读”。

        本机实测：进程一旦 import 过 psutil，系统就拒绝对 get.exe 的
        PROCESS_VM_READ（且子进程继承该限制）。所以直接读失败时，再让一个
        只导入标准库的新解释器去读（process_context_reader.py）。

        结果分三态：'open'（读到值）、'empty'（读得到但字段为空 = 没打开
        Job/Step）、'unreadable'（没权限/地址不符）。失败原因写入
        Genesis.last_context_error，状态写入 Genesis.last_context_state。
        """
        value, error = cls.__read_direct(address)
        if error is None:
            Genesis.last_context_error = ''
            Genesis.last_context_state = 'open' if value else 'empty'
            return value
        helper_value, helper_error = cls.__read_isolated(address)
        if helper_error is None:
            Genesis.last_context_error = ''
            Genesis.last_context_state = 'open' if helper_value else 'empty'
            return helper_value
        Genesis.last_context_state = 'unreadable'
        Genesis.last_context_error = error or ''
        if helper_error:
            Genesis.last_context_error += (f'; isolated read also failed: {helper_error}'
                                           if Genesis.last_context_error else helper_error)
        return ''

    @classmethod
    def __read_direct(cls, address: int) -> tuple:
        try:
            kernel32, handle, _access = PublicFuncs.open_process_for_read(Genesis.pid)
        except (ValueError, OSError, TypeError) as exc:
            return '', f'OpenProcess({Genesis.pid}) failed: {exc}'
        if not handle:
            return '', (f'OpenProcess({Genesis.pid}) was denied at every access level; '
                        'Job/Step cannot be read with the current token')
        try:
            buffer = ctypes.create_string_buffer(256)
            read = ctypes.c_size_t()
            if not kernel32.ReadProcessMemory(handle, ctypes.c_void_p(int(address)), buffer, 256,
                                              ctypes.byref(read)):
                return '', (f'ReadProcessMemory(0x{int(address):X}) failed '
                            f'(WinError {ctypes.get_last_error()}); the configured '
                            'Genesis version address mapping may not match the running build')
            if not read.value:
                return '', f'ReadProcessMemory(0x{int(address):X}) returned no bytes'
            raw = buffer.raw[:read.value]
            if b'\x00' not in raw:
                return '', f'no NUL-terminated text at 0x{int(address):X}'
            try:
                value = raw.split(b'\x00', 1)[0].decode('utf-8').strip()
            except UnicodeDecodeError:
                return '', f'memory at 0x{int(address):X} is not a text field'
            if value and not value.isprintable():
                return '', f'memory at 0x{int(address):X} is not a Job/Step name'
            # Empty with no error = readable, nothing open.
            return value, None
        finally:
            try:
                kernel32.CloseHandle(handle)
            except Exception:
                pass

    @classmethod
    def __read_isolated(cls, address: int) -> tuple:
        try:
            from process_context_reader import read_via_helper
        except Exception:
            return '', 'isolated reader module is unavailable'
        return read_via_helper(Genesis.pid, int(address))
    #endregion

    @classmethod
    def __search_linux(cls, strType: str) -> str:
        """搜索linux的step"""
        maps_path = f"/proc/{Genesis.pid}/maps"
        mem_path = f"/proc/{Genesis.pid}/mem"
        try:
            # 1. 读取内存映射，找到可读段
            with open(maps_path, "r") as f:
                for line in f:
                    lines = line.split()
                    if 'r' in lines[1]:  # 检查堆
                        start, end = map(lambda x: int(x, 16), lines[0].split("-"))
                        # 2. 读取内存段并搜索模式
                        with open(mem_path, "rb") as mem:
                            mem.seek(start)
                            data = mem.read(end - start)
                            if strType == 'JOB':
                                jobMatch = re.search(f"JOB=([0-9a-z+_-]+)".encode(), data)
                                if jobMatch:
                                    return jobMatch.group(1).decode('utf-8') or ''
                            elif strType == 'STEP':
                                stepMatch = re.search(f"STEP=([0-9a-z+_-]+)".encode(), data)
                                if stepMatch:
                                    return stepMatch.group(1).decode('utf-8') or ''
                else:
                    return ''
        except:
            return ''

    @classmethod
    def __get_top_window(cls, strType: str):
        d = display.Display()
        root = d.screen().root
        stack = root.get_full_property(
            d.intern_atom('_NET_CLIENT_LIST_STACKING'),
            X.AnyPropertyType
        ).value
        for window_id in reversed(stack):
            window = d.create_resource_object('window', window_id)
            window_pid = window.get_full_property(
                d.intern_atom('_NET_WM_PID'),
                X.AnyPropertyType
            )
            if window_pid and window_pid.value[0] == Genesis.pid:
                windowTitle = window.get_wm_name()
                if strType == 'JOB':
                    jobMatch = re.search(f"Job: ([0-9a-z+_-]+)", windowTitle)
                    if jobMatch:
                        return jobMatch.group(1)
                elif strType == 'STEP':
                    stepMatch = re.search(f"Step: ([0-9a-z+_-]+)", windowTitle)
                    if stepMatch:
                        return stepMatch.group(1)
        return ''
    #endregion
    #region 获取错误描述字符
    @staticmethod
    def getErrStr(state:int):
        errStr = f'错误代码:{state}'
        if match:= re.search(fr'^(\$\S+\s+)?\${state}\s+(.*)$', Genesis.errs, re.MULTILINE):
            errStr += f';错误描述:{match.group(2)}'
        return errStr
    #endregion
    #region 初始化
    def __init__(self):
        # 程序运行结束时结束一些资源
        if not hasattr(Genesis, '_CLASS_FINALIZER'):
            Genesis._CLASS_FINALIZER = weakref.finalize(Genesis, Genesis._CLEANUP_CLASS)
        # 初始化Genesis对象返回值
        self.blank()
    #endregion
    #region 重置参数
    def blank(self):
        self.STATUS:int = 0
        self.READANS = ''
        self.COMANS = ''
        self.PAUSANS = ''
        self.MOUSEANS = ''
    #endregion
    #region genesis指令
    def SU_ON(self):
        return Genesis.send_cmd('SU_ON')

    def SU_OFF(self):
        return Genesis.send_cmd('SU_OFF')

    def VON(self):
        Genesis.vof = False
        return Genesis.send_cmd('VON')

    def VOF(self):
        Genesis.vof = True
        return Genesis.send_cmd('VOF')

    def PAUSE(self, msg):
        if Genesis.mode == GenesisMode.GATEWAY:
            raise Exception('GATEWAY mode do not support this command')
        Genesis.send_cmd('PAUSE', msg)
        self.blank()
        reply = Genesis.get_reply()
        try:
            self.STATUS = int(reply)
        except (TypeError, ValueError) as exc:
            self.STATUS = None
            raise RuntimeError(f'Invalid PAUSE status response: {reply!r}; Genesis status is unknown') from exc
        self.READANS = Genesis.get_comans()
        self.PAUSANS = Genesis.get_reply()
        return self.STATUS

    def MOUSE(self, msg, mode='p'):
        if Genesis.mode == GenesisMode.GATEWAY:
            raise Exception('GATEWAY mode do not support this command')
        Genesis.send_cmd('MOUSE ' + mode, msg)
        self.blank()
        reply = Genesis.get_reply()
        try:
            self.STATUS = int(reply)
        except (TypeError, ValueError) as exc:
            self.STATUS = None
            raise RuntimeError(f'Invalid MOUSE status response: {reply!r}; Genesis status is unknown') from exc
        self.READANS = Genesis.get_comans()
        self.MOUSEANS = Genesis.get_reply()
        return self.STATUS

    def COM(self, args):
        with Genesis._gateway_communication_lock:
            Genesis.send_cmd('COM', args)
            self.blank()
            self.STATUS = int(Genesis.get_reply())
            if not Genesis.vof and self.STATUS != 0:
                if Genesis.mode == GenesisMode.SOCKET:
                    self.READANS = Genesis.get_comans()
                    self.COMANS = self.READANS[:]
                if not PublicFuncs.IS_WINDOWS():
                    sys.stdout = open('/dev/null', 'w')
                raise Exception(f'错误指令:{args};{self.getErrStr(self.STATUS)}')
            self.READANS = Genesis.get_comans()
            self.COMANS = self.READANS[:]
            return self.STATUS

    def AUX(self, args):
        with Genesis._gateway_communication_lock:
            Genesis.send_cmd('AUX', args)
            self.blank()
            reply = Genesis.get_reply()
            try:
                self.STATUS = int(reply)
            except (TypeError, ValueError) as exc:
                self.STATUS = None
                raise RuntimeError(f'Invalid AUX status response: {reply!r}; Genesis status is unknown') from exc
            self.READANS = Genesis.get_comans()
            self.COMANS = self.READANS[:]
            return self.STATUS

    @staticmethod
    def _parse_info_lines(lines: List[str]) -> Dict[str, Any]:
        parsed: Dict[str, Any] = {}
        for line in lines:
            match = re.match(r'^set\s+(\S+)\s+=\s+(.*?)\s*$', line.rstrip('\r\n'))
            if not match:
                continue
            key, raw = match.groups()
            if raw == '()':
                parsed[key] = ''
                continue
            values = re.findall(r"'([^']*)'|\"([^\"]*)\"", raw)
            if values:
                items = [a if a else b for a, b in values]
                parsed[key] = items if raw.lstrip().startswith('(') else items[0]
            else:
                parsed[key] = raw
        return parsed

    def INFO(self, args: str | None = None, unit: str = 'mm', **kwargs) -> List[str]:
        # Gateway exchanges can span several request/reply pairs.  Hold the
        # same re-entrant lock as COM so concurrent Root objects cannot steal
        # each other's status or COMANS lines.
        with Genesis._gateway_communication_lock:
            return self._INFO_LOCKED(args=args, unit=unit, **kwargs)

    def _INFO_LOCKED(self, args: str | None = None, unit: str = 'mm', **kwargs) -> List[str]:
        """Run Genesis INFO in raw-string or GenesisPy3 keyword form.

        Keyword form accepts entity_type/entity_path/data_type/parameters/
        serial_number/options/help and optional out_file. Results are retained
        in ``self.doinfo`` while raw lines are returned for contour analysis.
        """
        unit_dict = {'inch': 'units=inch,', 'mm': 'units=mm,', '': ''}
        if unit not in unit_dict:
            raise ValueError("INFO unit must be 'mm', 'inch' or empty")
        if args is not None and kwargs:
            raise ValueError('INFO accepts either args or keyword parameters, not both')
        out_file = kwargs.pop('out_file', None)
        if args is None:
            mapping = {'entity_type': ' -t ', 'entity_path': ' -e ', 'data_type': ' -d ',
                       'parameters': ' -p ', 'serial_number': ' -s ', 'options': ' -o '}
            parts = [prefix + str(kwargs.pop(key)) for key, prefix in mapping.items() if key in kwargs]
            if kwargs.pop('help', None):
                parts.append(' -help ')
            if not parts:
                raise ValueError('INFO keyword parameters are empty')
            args = ''.join(parts)
        if not isinstance(args, str) or not args.strip() or any(ch in args for ch in '\r\n\x00'):
            raise ValueError('INFO arguments must be a non-empty single line')
        if kwargs:
            raise ValueError(f'unsupported INFO parameters: {sorted(kwargs)}')
        target = str(out_file) if out_file else Genesis.tmp_file
        if os.path.exists(Genesis.tmp_file):
            os.unlink(Genesis.tmp_file)
        command = 'info,out_file=%s,write_mode=replace,%sargs=%s' % (Genesis.tmp_file, unit_dict[unit], args.strip())
        if Genesis.mode == GenesisMode.GATEWAY:
            Genesis.send_cmd('COM', command)
            self.blank()
            try:
                status = int(Genesis.get_reply())
            except (TypeError, ValueError) as exc:
                raise RuntimeError('Genesis Gateway returned an invalid INFO status') from exc
            Genesis.STATUS = status
            if status != 0:
                raise RuntimeError(f'Genesis INFO failed with status {status}; output may be incomplete')
            if not os.path.isfile(Genesis.tmp_file):
                direct_reply = Genesis.get_comans()
                direct_lines = direct_reply.splitlines(keepends=True) if direct_reply else []
                direct_parsed = self._parse_info_lines(direct_lines)
                if direct_parsed:
                    self.doinfo = direct_parsed
                    if out_file:
                        with open(target, 'w', encoding='utf-8') as file:
                            file.writelines(direct_lines)
                    return direct_lines
        else:
            status = self.COM(command)
            if status != 0:
                raise RuntimeError(f'Genesis INFO failed with status {status}; output may be incomplete')
        if not os.path.isfile(Genesis.tmp_file):
            raise FileNotFoundError(f'Genesis INFO output file was not created: {Genesis.tmp_file}')
        with open(Genesis.tmp_file, 'r', errors='replace') as file:
            info_list = file.readlines()
        self.doinfo = self._parse_info_lines(info_list)
        if out_file:
            import shutil
            shutil.copyfile(Genesis.tmp_file, target)
        return info_list

    def DICT_INFO(self, args: str, unit: str = 'mm') -> Dict[str, Union[str, List[str]]]:
        self.INFO(args=args, unit=unit)
        if isinstance(self.doinfo, dict):
            return dict(self.doinfo)
        return {}

    @staticmethod
    def INFO_PARSE(info_list:List[str]) -> Dict[str, Union[str, Dict[str, str]]]:
        dict_assist = {}
        for line in info_list:
            ss = line.split(' = ', 1)
            if len(ss) == 2:
                key:str = ss[0].strip()[4:]
                val = ss[1].strip()
                if '(' in val:
                    dict_assist[key] = shlex.split(val[1:-1], posix=True)
                else:
                    dict_assist[key] = shlex.split(val, posix=True)[0]
        return dict_assist
    #endregion
class Root(Genesis):
    #region 初始化
    def __init__(self, mode:GenesisMode = GenesisMode.PIPE):
        Genesis.__init__(self)
        Genesis.changeMode(mode)
    #endregion
    #region 所有的料号
    @property
    def jobs(self) -> Dict[str, 'Job']:
        info_assist = self.DICT_INFO('-t root -d JOBS_LIST')
        _jobs = {}
        for job in info_assist['gJOBS_LIST']:
            _jobs[job] = Job(self, job)
        return _jobs
    #endregion
    #region 用户名
    @property
    def user_name(self) -> str:
        self.COM('get_user_name')
        return self.COMANS
    #endregion
    #region 当前料号
    @property
    def current_job(self) -> str:
        return Genesis.get_current_job()
    #endregion
    #region 当前step
    @property
    def current_step(self) -> str:
        return Genesis.get_current_step()
    #endregion
    # region dubtil可执行路径地址
    @property
    def dbutilPath(self) -> str:
        home = os.environ.get("GENESIS_HOME")
        if not home:
            raise RuntimeError("Genesis installation path is not configured.")
        executable = "dbutil.exe" if PublicFuncs.IS_WINDOWS() else "dbutil"
        return os.path.join(home, "misc", executable)
    # endregion
    """⬇⬇⬇⬇⬇⬇⬇⬇⬇⬇⬇⬇⬇⬇⬇以下为方法⬇⬇⬇⬇⬇⬇⬇⬇⬇⬇⬇⬇⬇⬇⬇"""
    #region 导出tgz
    def export_job(self, job_name: str, export_path: str) -> bool:
        """"""
        if job_name in self.jobs:
            self.COM(f'export_job,job={job_name:s},path={export_path:s},mode=tar_gzip,submode=full,overwrite=yes{",job_changed=export_last_saved,format=genesis" if PublicFuncs.is_incampro(Genesis.pid) else ""}')
            return True
        else:
            return False
    #endregion
    #region 导出tgz(部分，尽量不要用这个方法)
    def export_job_partial(self, job_name: str, export_path: str, steps:List[str]=None, layers:List[str]=None) -> bool:
        if steps is None: steps = []
        if layers is None: layers = []
        stepsStr = r'\;'.join(steps)
        layersStr = r'\;'.join(layers)
        if job_name in self.jobs:
            self.COM(f'export_job,job={job_name:s},path={export_path:s},mode=tar_gzip,submode=partial,steps_mode=include,steps={stepsStr},lyrs_mode=include,lyrs={layersStr},overwrite=yes{",job_changed=export_last_saved,format=genesis" if PublicFuncs.is_incampro(Genesis.pid) else ""}')
            return True
        else:
            return False
    #endregion
    #region 导入tgz
    def import_tgz(self, job_name: str, import_path: str):
        self.COM(f'import_job,db=genesis,path={import_path:s},name={job_name:s},analyze_surfaces=no,verify_tgz=yes')
        self.COM(f'clipb_open_job,job={job_name:s},update_clipboard=view_job')
        self.COM(f'open_job,job={job_name:s}')
        self.COM(f'check_inout,mode=out,type=job,job={job_name:s}')
    #endregion
    #region 导入tgz
    def import_gerber(self, job_name: str, import_path: str):
        self.COM(f'input_show_page')
        self.COM(f'create_entity,job=,is_fw=no,type=job,name={job_name:s},db=genesis,fw_type=form')
        self.COM(f'create_entity,job={job_name:s},is_fw=no,type=step,name=orig,db=genesis,fw_type=form')
        self.COM(f'input_set_params,path={import_path:s},job={job_name:s},step=orig,exclude=*tar;*zip;*tgz;*exe;*gz;*rar;*eml;*pdf,force=yes')
    #endregion
    #region 执行脚本
    def run_script(self, name: str, parameter: str = '', env3: str = '', env4: str = ''):
        self.COM(f'script_run,name={name:s},dirmode=global,params={parameter:s},env1={"JOB=" + self.current_job:s},env2={"STEP=" + self.current_step:s},env3={env3:s},env4={env4:s}')
    #endregion
    #region 设置当前属性
    def current_attribute_set(self, attributes: List[str] = None):
        if attributes is None: attributes = []
        self.COM('cur_atr_reset')
        if len(attributes) > 0:
            for attribute in attributes:
                attribute_list = attribute.split('=')
                if len(attribute_list) == 1:
                    self.COM('cur_atr_set,attribute=%s' % attribute_list[0])
                else:
                    self.COM('cur_atr_set,attribute=%s,text=%s,option=%s' % (attribute_list[0], attribute_list[1], attribute_list[1]))
    #endregion
    #region 定义features属性
    def define_features_attribute(self, attributes: List[str] = None):
        if attributes is None: attributes = []
        self.current_attribute_set(attributes=attributes)
        self.COM('sel_change_atr,mode=add')
        self.current_attribute_set()
    #endregion
    #region 跳过当前指令（hook中使用）
    def skip_current_command(self):
        self.COM('skip_current_command')
    #endregion
    #region 复制料号
    def copyJob(self, sourceName, destName, destDataBase = ""):
            self.COM(f"copy_entity,type=job,source_job={sourceName},source_name={sourceName},dest_job={destName},dest_name={destName},dest_database={destDataBase}")
    #endregion
    #region 保存日志到指定目录
    def saveLog(self, dir:str, prefix:str='', clear:str='no'):
        self.COM(f'save_log_file,dir={dir},prefix={prefix},clear={clear}')
    #endregion
class Job(Genesis):
    #region 初始化
    def __init__(self, root: Root, name: str):
        Genesis.__init__(self)
        self.root: Root = root
        self.name: str = name
        self.matrix: Matrix = Matrix(self.root, self)
    #endregion
    #region 属性
    @property
    def attrs(self) -> Dict[str, str]:
        info_assist = self.DICT_INFO(args=f'-t job -e {self.name} -d ATTR')
        _attrs = {}
        for i in range(len(info_assist['gATTRname'])):
            _attrs[info_assist['gATTRname'][i]] = info_assist['gATTRval'][i]
        return _attrs
    #endregion
    #region symbols
    @property
    def symbols(self) -> List[str]:
        info_assist = self.DICT_INFO(args=f'-t job -e {self.name} -d SYMBOLS_LIST')
        return info_assist['gSYMBOLS_LIST']
    #endregion
    #region steps
    @property
    def steps(self) -> Dict[str, 'Step']:
        """steps"""
        info_assist = self.DICT_INFO(args='-t job -e %s -d STEPS_LIST' % self.name)
        _steps = {}
        for step in info_assist['gSTEPS_LIST']:
            _steps[step] = Step(self.root, self, step)
        return _steps
    #endregion
    #region 料号是否改变
    @property
    def is_changed(self) -> bool:
        value = self.DICT_INFO(args='-t job -e %s -d IS_CHANGED' % self.name)['gIS_CHANGED']
        if value not in ('yes', 'no'):
            raise RuntimeError(f'Unexpected IS_CHANGED response {value!r}; job change state is unknown')
        return value == 'yes'
    #endregion
    #region 料号是否被打开
    @property
    def is_opened(self) -> bool:
        status = self.COM(f'is_job_open,job={self.name:s}')
        if isinstance(status, bool) or not isinstance(status, int) or status != 0:
            raise RuntimeError(f'is_job_open failed with status {status!r}; job open state is unknown')
        if not isinstance(self.COMANS, str) or self.COMANS.strip() not in ('yes', 'no'):
            raise RuntimeError(f'Unexpected is_job_open response {self.COMANS!r}; job open state is unknown')
        return self.COMANS.strip() == 'yes'
    #endregion
    # region 料号是否被checkout
    @property
    def is_checkOuted(self) -> str:
        self.COM(f'check_inout,job={self.name:s},mode=test,type=job')
        ret = self.COMANS.split()
        if ret.__len__() == 1:
            if PublicFuncs.is_incampro():
                self.COM(f'check_inout,job={self.name:s},mode=test_partial,type=job')
                ret = self.COMANS.split()
                if ret.__len__() == 1:
                    return ''
                else:
                    return ";".join(ret[1:])
            else:
                return ''
        else:
            return ret[1]
    # endregion
    #region 被改变的层
    @property
    def changed_layers(self) -> List[str]:
        info_assist = self.INFO(f'-t job -e {self.name} -d CHANGES')
        list_change_layer = []
        for line in info_assist:
            line = line.replace(' ', '')
            if line.startswith('step') and 'ent_attributes' not in line and 'notes' not in line:
                if 'layer' in line:
                    list_line = line.split(',')
                    for item in list_line:
                        list_ss = item.split('=', 1)
                        key = list_ss[0].strip()
                        value = list_ss[1].strip()
                        if key == 'layer' and value not in list_change_layer:
                            list_change_layer.append(value)
        return list_change_layer
    #endregion
    #region 获取未经处理的changes信息
    @property
    def changes(self) -> List[str]:
        return self.INFO(f'-t job -e {self.name} -d CHANGES')
    #endregion
    #region 最后保存日期
    @property
    def lastSaveDate(self) -> datetime:
        ret = None
        try:
            save_log = f"{self.getSavePath()}/misc/last_save"
            with open(save_log, 'r', encoding='utf-8') as f:
                save_logs = f.readlines()
                dateStr = save_logs[0]
            if dateStr:
                date_part, time_part = dateStr.split('.')
                standard_str = f"{date_part} {time_part[:2]}:{time_part[2:4]}:{time_part[4:6]}"
                ret = datetime.strptime(standard_str, "%Y%m%d %H:%M:%S")
        except:
            pass
        return ret
    #endregion
    """⬇⬇⬇⬇⬇⬇⬇⬇⬇⬇⬇⬇⬇⬇⬇以下为方法⬇⬇⬇⬇⬇⬇⬇⬇⬇⬇⬇⬇⬇⬇⬇"""
    #region 打开料号
    def open(self, is_view_job: bool = False):
        if is_view_job:
            self.COM(f'clipb_open_job,job={self.name:s},update_clipboard=view_job')
        self.COM(f'open_job,job={self.name:s}')
    #endregion
    # region 关闭料号
    def close(self):
        self.COM(f'close_job,job={self.name:s}')
    # endregion
    #region 检入
    def checkIn(self):
        self.COM(f'check_inout,mode=in,type=job,job={self.name:s}')
    #endregion
    # region 检出
    def checkOut(self):
        self.COM(f'check_inout,mode=out,type=job,job={self.name:s}')
    # endregion
    #region 删除料号
    def delete(self):
        self.COM(f'delete_entity,job=,type=job,name={self.name:s}')
    #endregion
    #region 删除料号(dbutil)
    def deleteByDbutil(self):
        subprocess.run([self.root.dbutilPath, 'delete', self.name], shell=False)
    #endregion
    #region 添加step
    def add_step(self, name: str):
        self.COM('create_entity,job=%s,is_fw=no,type=step,name=%s,fw_type=form' % (self.name, name))
    #endregion
    #region 移除step
    def remove_step(self, name):
        self.COM('delete_entity,job=%s,type=step,name=%s' % (self.name, name))
    #endregion
    #region 保存料号
    def save_job(self):
        if self.is_changed:
            self.COM('save_job,job=%s,override=no' % self.name)
    #endregion
    #region step是否存在
    def is_step_exist(self, step:str) -> bool:
        if step in self.steps:
            return True
        else:
            return False
    #endregion
    #region 解锁阴阳steps
    def unlockSteps(self):
        for i in query(self.steps.values()).where(lambda x: x.isFlipOrRotateStep).to_list():
            i.matrix_suspend_symmetry_check_off()
            i.unlockStep()
    #endregion
    #region 刷新阴阳steps
    def updateSteps(self):
        for i in query(self.steps.values()).where(lambda x: x.isFlipOrRotateStep).to_list():
            i.updateStep()
    #endregion
    #region 获取料号的存档路径
    def getSavePath(self) -> str:
        try:
            result = subprocess.run([self.root.dbutilPath, 'path', 'jobs', self.name], capture_output=True, text=True, shell=False)
            return result.stdout.strip()
        except:
            return ''
    #endregion
    #region 删除不用的symbol
    def deleteUnusedSymbol(self):
        self.COM(f"delete_unused_sym,job={self.name:s}")
    #endregion
class Matrix:
    #region 初始化
    def __init__(self, root: Root, job: Job):
        self.root: Root = root
        self.job: Job = job
        self.name: str = 'matrix'
    #endregion
    #region 属性
    @property
    def attrs(self) -> Dict[str, str]:
        info_assist = self.job.DICT_INFO(args=f'-t matrix -e {self.job.name}/matrix -d ATTR')
        _attrs = {}
        for i in range(len(info_assist['gATTRname'])):
            _attrs[info_assist['gATTRname'][i]] = info_assist['gATTRval'][i]
        return _attrs
    #endregion
    #region 行
    @property
    def rows(self) -> List['MatrixRow']:
        info_assist = self.job.DICT_INFO(f'-t matrix -e {self.job.name:s}/matrix -d ROW')
        _rows = []
        for i in range(len(info_assist['gROWrow'])):
            assist = MatrixRow()
            assist.row = int(info_assist['gROWrow'][i])
            assist.type = info_assist['gROWtype'][i]
            assist.name = info_assist['gROWname'][i]
            assist.context = info_assist['gROWcontext'][i]
            assist.layer_type = info_assist['gROWlayer_type'][i]
            assist.layer_base_type = info_assist['gROWlayer_base_type'][i]
            assist.polarity = info_assist['gROWpolarity'][i]
            assist.side = info_assist['gROWside'][i]
            assist.drl_start = info_assist['gROWdrl_start'][i]
            assist.drl_end = info_assist['gROWdrl_end'][i]
            assist.foil_side = info_assist['gROWfoil_side'][i]
            assist.sheet_side = info_assist['gROWsheet_side'][i]
            _rows.append(assist)
        return _rows
    #endregion
    #region 列
    @property
    def columns(self) -> List['MatrixColumn']:
        info_assist = self.job.DICT_INFO('-t matrix -e %s/matrix -m script -d COL' % self.job.name)
        _columns = []
        for i in range(len(info_assist['gCOLcol'])):
            assist = MatrixColumn()
            assist.column = int(info_assist['gCOLcol'][i])
            assist.type = info_assist['gCOLtype'][i]
            assist.name = info_assist['gCOLstep_name'][i]
            _columns.append(assist)
        return _columns
    #endregion
    #region 行数
    @property
    def number_of_rows(self) -> int:
        """行数"""
        info_assist = self.job.DICT_INFO('-t matrix -e %s/matrix -d NUM_ROWS' % self.job.name)
        return int(info_assist['gNUM_ROWS'])
    #endregion
    #region 列数
    @property
    def number_of_columns(self) -> int:
        """列数"""
        info_assist = self.job.DICT_INFO('-t matrix -e %s/matrix -d NUM_COLS' % self.job.name)
        return int(info_assist['gNUM_COLS'])
    #endregion
    #region 层数
    @property
    def number_of_layers(self) -> int:
        """层数"""
        info_assist = self.job.DICT_INFO('-t matrix -e %s/matrix -d NUM_LAYERS' % self.job.name)
        return int(info_assist['gNUM_LAYERS'])
    #endregion
    #region step数
    @property
    def number_of_steps(self) -> int:
        info_assist = self.job.DICT_INFO('-t matrix -e %s/matrix -d NUM_STEPS' % self.job.name)
        return int(info_assist['gNUM_STEPS'])
    #endregion
    """⬇⬇⬇⬇⬇⬇⬇⬇⬇⬇⬇⬇⬇⬇⬇以下为方法⬇⬇⬇⬇⬇⬇⬇⬇⬇⬇⬇⬇⬇⬇⬇"""
    #region 通过序号获取层名
    def get_row_name(self, row_number: int) -> Union[str, None]:
        for item in self.rows:
            if item.row == row_number:
                return item.name
        return None
    #endregion
    #region 通过层名获取序号
    def get_row_number(self, row_name: str) -> Union[int, None]:
        for item in self.rows:
            if item.name == row_name:
                return item.row
        return None
    #endregion
    #region 通过层名判断层是否存在
    def is_row_exist_by_name(self, name: str) -> bool:
        if self.get_row_number(row_name=name) == None:
            return False
        else:
            return True
    #endregion
    #region 通过层序号获取层是否存在
    def is_row_exist_by_number(self, number: int) -> bool:
        if self.get_row_name(row_number=number) == None:
            return False
        else:
            return True
    #endregion
    #region 通过层名删除层
    def delete_row_by_name(self, name: str):
        if self.is_row_exist_by_name(name):
            self.job.COM('matrix_delete_row,job=%s,row=%d,matrix=matrix' % (self.job.name, self.get_row_number(name)))
    #endregion
    #region 通过层序号删除层
    def delete_row_by_number(self, number: int):
        if self.is_row_exist_by_number(number):
            self.job.COM('matrix_delete_row,job=%s,row=%d,matrix=matrix' % (self.job.name, number))
    #endregion
    #region 复制单层到指定行通过层名
    def copy_row_by_name(self, row_name:str, new_name:str, insert_row_number:int, context:str= 'misc', row_type:str= 'document'):
        if self.is_row_exist_by_name(row_name):
            self.job.COM('matrix_copy_row,job=%s,row=%d,matrix=matrix,ins_row=%d' % (self.job.name, self.get_row_number(row_name), insert_row_number))
            row_name_assist = self.get_row_name(insert_row_number)
            if row_name_assist != new_name:
                self.delete_row_by_name(new_name)
            self.job.COM('matrix_layer_context,job=%s,matrix=matrix,layer=%s,context=%s' % (self.job.name, row_name_assist, context))
            self.job.COM('matrix_layer_type,job=%s,matrix=matrix,layer=%s,type=%s' % (self.job.name, row_name_assist, row_type))
            self.job.COM('matrix_rename_layer,job=%s,matrix=matrix,layer=%s,new_name=%s' % (self.job.name, row_name_assist, new_name))
    #endregion
    #region 复制单层到指定行通过序号
    def copy_row_by_number(self, row_number:int, new_name:str, insert_row_number:int, context:str= 'misc', row_type:str= 'document'):
        if self.is_row_exist_by_number(row_number):
            self.job.COM('matrix_copy_row,job=%s,row=%d,matrix=matrix,ins_row=%d' % (self.job.name, row_number, insert_row_number))
            row_name_assist = self.get_row_name(insert_row_number)
            if row_name_assist != new_name:
                self.delete_row_by_name(new_name)
            self.job.COM('matrix_layer_context,job=%s,matrix=matrix,layer=%s,context=%s' % (self.job.name, row_name_assist, context))
            self.job.COM('matrix_layer_type,job=%s,matrix=matrix,layer=%s,type=%s' % (self.job.name, row_name_assist, row_type))
            self.job.COM('matrix_rename_layer,job=%s,matrix=matrix,layer=%s,new_name=%s' % (self.job.name, row_name_assist, new_name))
    #endregion
    #region 获取线路层列表(一次)
    def getSignalLayers(self) -> List[str]:
        rows = self.rows
        return (query(rows).
                where(lambda x: x.type == 'layer' and x.name != '').
                where(lambda x: x.layer_type in ['signal', 'power_ground']).
                where(lambda x: x.context == 'board').
                where(lambda x: re.search(r'^(g[tb]l|[ls]\d+-[tb])$', x.name)).
                select(lambda x: x.name).
                to_list())
    #endregion
    #region 获取线路层内层列表
    def getInnerSignalLayers(self) -> List[str]:
        rows = self.rows
        return (query(rows).
                where(lambda x: x.type == 'layer' and x.name != '').
                where(lambda x: x.layer_type in ['signal', 'power_ground']).
                where(lambda x: x.context == 'board').
                where(lambda x: re.search(r'^([ls]\d+-[tb])$', x.name)).
                select(lambda x: x.name).
                to_list())
    #endregion
    #region 修改层信息
    def modifyRowByName(self, currentName:str = '', newName: str = '', insertRowNumber: int = 0, context: str = '', rowType: str = '', polarity: str = ''):
        if currentName:
            if insertRowNumber:
                self.job.COM('matrix_move_row,job=%s,matrix=matrix,row=%d,ins_row=%d' % (self.job.name, self.get_row_number(currentName), insertRowNumber))
            if context:
                self.job.COM('matrix_layer_context,job=%s,matrix=matrix,layer=%s,context=%s' % (self.job.name, currentName, context))
            if rowType:
                self.job.COM('matrix_layer_type,job=%s,matrix=matrix,layer=%s,type=%s' % (self.job.name, currentName, rowType))
            if polarity:
                self.job.COM('matrix_layer_polar,job=%s,matrix=matrix,layer=%s,polarity=%s' % (self.job.name, currentName, polarity))
            if newName:
                if currentName != newName:
                    self.delete_row_by_name(newName)
                self.job.COM('matrix_rename_layer,job=%s,matrix=matrix,layer=%s,new_name=%s' % (self.job.name, currentName, newName))
    #endregion
    #region 根据过滤条件返回行对象
    def getRowsByFilter(self, context:List[str]=None, layer_type:List[str]=None, polarity:List[str]=None, side:List[str]=None) -> List['MatrixRow']:
        if context is None: context = []
        if layer_type is None: layer_type = []
        if polarity is None: polarity = []
        if side is None: side = []
        ret = []
        rows = self.rows
        for row in rows:
            if row.name == '':
                continue
            if row.type != 'layer':
                continue
            if context:
                if row.context not in context:
                    continue
            if layer_type:
                if row.layer_type not in layer_type:
                    continue
            if polarity:
                if row.polarity not in polarity:
                    continue
            if side:
                if row.side not in side:
                    continue
            ret.append(row)
        return ret
    #endregion
    #region 清除空行
    def remove_empty_rows(self):
        while True:
            for item in self.rows:
                if item.type == 'empty':
                    self.job.COM('matrix_delete_row,job=%s,row=%d,matrix=matrix' % (self.job.name, item.row))
                    break
            else:
                break
    #endregion
    #region 获取列名
    def get_column_name(self,number:int):
        for item in self.columns:
            if item.column == number:
                return item.name
        return None
    #endregion
    #region 获取列序号
    def get_column_number(self,name:str):
        for item in self.columns:
            if item.name == name:
                return item.column
        return None
    #endregion
    #region 通过列名判断列是否存在
    def is_column_exist_by_name(self, name:str):
        if self.get_column_number(name) == None:
            return False
        else:
            return True
    #endregion
    #region 通过列序号判断列是否存在
    def is_column_exist_by_number(self, number:int):
        if self.get_column_name(number) == None:
            return False
        else:
            return True
    #endregion
    #region 删除单列通过列名
    def delete_column_by_name(self, name:str):
        if self.is_column_exist_by_name(name):
            self.job.COM('matrix_delete_col,job=%s,matrix=matrix,col=%d' % (self.job.name, self.get_column_number(name)))
    #endregion
    #region 删除单列通过列序
    def delete_column_by_number(self, number:int):
        if self.is_column_exist_by_number(number):
            self.job.COM('matrix_delete_col,job=%s,matrix=matrix,col=%d' % (self.job.name, number))
    #endregion
    #region 拉钻带
    def matrix_layer_drill(self, row_name: str = '', start_name: str = '', end_name: str = ''):
        self.job.COM(f'matrix_layer_drill,job={self.job.name},matrix=matrix,layer={row_name},start={start_name},end={end_name}')
    #endregion
    #region 复制step
    def copy_step(self, column_name: str, to_name: str, insert_column: int):
        if self.is_column_exist_by_name(column_name):
            self.job.COM('matrix_copy_col,job=%s,matrix=matrix,col=%d,ins_col=%d' % (self.job.name, self.get_column_number(column_name), insert_column))
            column_assist = self.get_column_name(insert_column)
            if column_assist != to_name:
                self.delete_column_by_name(to_name)
            self.job.COM('matrix_rename_step,job=%s,matrix=matrix,step=%s,new_name=%s' % (self.job.name, column_assist, to_name))
    #endregion
    #region 获取Board层列表
    def getBoardLayers(self) -> List[str]:
        rows = self.rows
        return (query(rows).
                where(lambda x: x.type == 'layer' and x.name != '').
                where(lambda x: x.context == 'board').
                select(lambda x: x.name).
                to_list())
    #endregion
    #region 获取钻孔层列表(context = board, layer_type= drill)
    def getDrillLayers(self) -> List[str]:
        rows = self.rows
        return (query(rows).
                where(lambda x: x.type == 'layer' and x.name != '').
                where(lambda x: x.layer_type in ['drill']).
                where(lambda x: x.context == 'board').
                select(lambda x: x.name).
                to_list())

    #endregion
    #region 获取字符层列表
    def getSilkScreenLayers(self) -> List[str]:
        rows = self.rows
        return (query(rows).
                where(lambda x: x.type == 'layer' and x.name != '').
                where(lambda x: x.layer_type in ['silk_screen']).
                where(lambda x: x.context == 'board').
                select(lambda x: x.name).
                to_list())

    #endregion
    #region 获取所有层列表
    def getLayers(self) -> List[str]:
        rows = self.rows
        return (query(rows).
                where(lambda x: x.type == 'layer' and x.name != '').
                select(lambda x: x.name).
                to_list())
    #endregion
    #region 通过线路层序号获取对应的层名
    def getSignalLayerNameByIndex(self, index:int) -> str:
        try:
            return self.getSignalLayers()[index-1]
        except:
            return ''
    #endregion
    # region 通过线路层名获取对应的序号
    def getSignalIndexByLayerName(self, layerName: str) -> int:
        try:
            return self.getSignalLayers().index(layerName) + 1
        except:
            return 0
    # endregion
    # region 通过行序号获取中间的层名列表
    def getLayersNameByIndexs(self, start:int, end:int) -> List[str]:
        rows = self.rows
        return (query(rows).
                where(lambda x: x.type == 'layer' and x.name != '').
                where(lambda x: x.row > start and x.row < end).
                select(lambda x: x.name).
                to_list())
    # endregion
    # region 通过行序号获取中间的层名列表(包含起始层和终止层)
    def getLayersNameByIndexsHaveStartAndEnd(self, start:int, end:int) -> List[str]:
        rows = self.rows
        return (query(rows).
                where(lambda x: x.type == 'layer' and x.name != '').
                where(lambda x: x.row >= start and x.row <= end).
                select(lambda x: x.name).
                to_list())
    # endregion
class Step(Genesis):
    #region 初始化
    def __init__(self, root: Root, job: Job, name: str):
        Genesis.__init__(self)
        self.root: Root = root
        self.job: Job = job
        self.name: str = name
        self.group = None
    #endregion
    #region 设置能影响到当前窗口的COM
    def COM(self, args) -> int:
        """设置能影响到当前窗口的COM"""
        if self.group:
            # Gateway 通道对 AUX 的应答不可靠（Genesis 10.05 现场返回 -1），
            # 而 COM set_group,group=<n> 在同一会话返回 0；Socket 模式继续用 AUX。
            if Genesis.mode == GenesisMode.GATEWAY:
                Genesis.send_cmd('COM', 'set_group,group=' + self.group)
                self.blank()
                try:
                    status = int(Genesis.get_reply())
                except (TypeError, ValueError):
                    status = -1
                if status != 0:
                    raise RuntimeError(
                        f'Unable to bind editor group {self.group!r}: COM status {status}; COM not sent')
            else:
                status = self.AUX('set_group,group=' + self.group)
                if status != 0:
                    raise RuntimeError(f'Unable to bind editor group {self.group!r}: AUX status {status}; COM not sent')
        Genesis.send_cmd('COM', args)
        self.blank()
        try:
            self.STATUS = int(Genesis.get_reply())
        except:
            self.STATUS = -1
        if not Genesis.vof and self.STATUS != 0:
            if Genesis.mode == GenesisMode.SOCKET:
                self.READANS = Genesis.get_comans()
                self.COMANS = self.READANS[:]
            if not PublicFuncs.IS_WINDOWS():
                sys.stdout = open('/dev/null', 'w')
            raise Exception(f'错误指令:{args};{self.getErrStr(self.STATUS)}')
        self.READANS = Genesis.get_comans()
        self.COMANS = self.READANS[:]
        return self.STATUS
    #endregion
    #region 属性
    @property
    def attrs(self) -> Dict[str, str]:
        info_assist = self.DICT_INFO(args=f'-t step -e {self.job.name}/{self.name} -d ATTR')
        _attrs = {}
        for i in range(len(info_assist['gATTRname'])):
            _attrs[info_assist['gATTRname'][i]] = info_assist['gATTRval'][i]
        return _attrs
    #endregion
    #region 活动区域
    @property
    def active_area(self) -> 'ActiveArea':
        info_assist = self.DICT_INFO(args=f'-t step -e {self.job.name}/{self.name} -d ACTIVE_AREA')
        _active_area = ActiveArea()
        _active_area.xmin = info_assist['gACTIVE_AREAxmin']
        _active_area.xmax = info_assist['gACTIVE_AREAxmax']
        _active_area.ymin = info_assist['gACTIVE_AREAymin']
        _active_area.ymax = info_assist['gACTIVE_AREAymax']
        return _active_area
    #endregion
    #region 原点
    @property
    def origin(self):
        """获取原点坐标,相对于初始原点，返回的是公制单位"""
        try:
            self.COM('get_origin')
            assist_list = self.COMANS.split()
            if self.current_unit == 'mm':
                return Point(x=float(assist_list[0]), y=float(assist_list[1]))
            else:
                return Point(x=float(assist_list[0]) * 25.4, y=float(assist_list[1]) * 25.4)
        except:
            raise Exception(f'step <{self.name}> do not open!')
    #endregion
    #region 挂板点
    @property
    def datum(self):
        """获取挂板点坐标,相对于原点"""
        info_assist = self.DICT_INFO('-t step -e %s/%s -d DATUM' % (self.job.name, self.name))
        origin_assist = self.origin
        return Point(x=float(info_assist['gDATUMx']) - origin_assist.x, y=float(info_assist['gDATUMy']) - origin_assist.y)
    #endregion
    #region profile范围
    @property
    def profile_limits(self) -> 'StepProfileLimits':
        """profile范围"""
        info_assist = self.DICT_INFO('-t step -e %s/%s -d PROF_LIMITS' % (self.job.name, self.name))
        _profile_limits = StepProfileLimits()
        origin_assist = self.origin
        _profile_limits.x_min = float(info_assist['gPROF_LIMITSxmin']) - origin_assist.x
        _profile_limits.y_min = float(info_assist['gPROF_LIMITSymin']) - origin_assist.y
        _profile_limits.x_max = float(info_assist['gPROF_LIMITSxmax']) - origin_assist.x
        _profile_limits.y_max = float(info_assist['gPROF_LIMITSymax']) - origin_assist.y
        _profile_limits.x_size = _profile_limits.x_max - _profile_limits.x_min
        _profile_limits.y_size = _profile_limits.y_max - _profile_limits.y_min
        _profile_limits.x_center = (_profile_limits.x_min + _profile_limits.x_max) / 2
        _profile_limits.y_center = (_profile_limits.y_min + _profile_limits.y_max) / 2
        return _profile_limits
    #endregion
    #region profile范围(未归零)
    @property
    def profile_limits_no_zero(self) -> 'StepProfileLimits':
        """profile范围"""
        info_assist = self.DICT_INFO('-t step -e %s/%s -d PROF_LIMITS' % (self.job.name, self.name))
        _profile_limits = StepProfileLimits()
        _profile_limits.x_min = float(info_assist['gPROF_LIMITSxmin'])
        _profile_limits.y_min = float(info_assist['gPROF_LIMITSymin'])
        _profile_limits.x_max = float(info_assist['gPROF_LIMITSxmax'])
        _profile_limits.y_max = float(info_assist['gPROF_LIMITSymax'])
        _profile_limits.x_size = _profile_limits.x_max - _profile_limits.x_min
        _profile_limits.y_size = _profile_limits.y_max - _profile_limits.y_min
        _profile_limits.x_center = (_profile_limits.x_min + _profile_limits.x_max) / 2
        _profile_limits.y_center = (_profile_limits.y_min + _profile_limits.y_max) / 2
        return _profile_limits
    #endregion
    #region profile长度
    @property
    def profile_length(self) -> float:
        """profile长度"""
        info_assist = self.DICT_INFO('-t step -e %s/%s -d PROF_LENGTH' % (self.job.name, self.name))
        return float(info_assist['gPROF_LENGTH'])
    #endregion
    #region sr范围
    @property
    def sr_limits(self) -> 'StepSrLimits':
        """SR范围"""
        info_assist = self.DICT_INFO('-t step -e %s/%s -d SR_LIMITS' % (self.job.name, self.name))
        _sr_limits = StepSrLimits()
        origin_assist = self.origin
        _sr_limits.x_min = float(info_assist['gSR_LIMITSxmin']) - origin_assist.x
        _sr_limits.y_min = float(info_assist['gSR_LIMITSymin']) - origin_assist.y
        _sr_limits.x_max = float(info_assist['gSR_LIMITSxmax']) - origin_assist.x
        _sr_limits.y_max = float(info_assist['gSR_LIMITSymax']) - origin_assist.y
        _sr_limits.right_border = self.profile_limits.x_max - _sr_limits.x_max
        _sr_limits.left_border = _sr_limits.x_min - self.profile_limits.x_min
        _sr_limits.up_border = self.profile_limits.y_max - _sr_limits.y_max
        _sr_limits.down_border = _sr_limits.y_min - self.profile_limits.y_min
        return _sr_limits
    #endregion
    #region SR信息
    @property
    def sr(self) -> List['StepSr']:
        """SR信息"""
        info_assist = self.DICT_INFO('-t step -e %s/%s -d SR' % (self.job.name, self.name))
        _sr = []
        origin_assist = self.origin
        for i in range(len(info_assist['gSRstep'])):
            assist = StepSr()
            assist.step = info_assist['gSRstep'][i]
            assist.anchor_Point = Point(x=float(info_assist['gSRxa'][i]) - origin_assist.x, y=float(info_assist['gSRya'][i]) - origin_assist.y)
            assist.d_x = float(info_assist['gSRdx'][i])
            assist.d_y = float(info_assist['gSRdy'][i])
            assist.n_x = int(info_assist['gSRnx'][i])
            assist.n_y = int(info_assist['gSRny'][i])
            assist.angle = 360 - float(info_assist['gSRangle'][i])
            assist.mirror = info_assist['gSRmirror'][i]
            assist.x_min = float(info_assist['gSRxmin'][i])
            assist.y_min = float(info_assist['gSRymin'][i])
            assist.x_max = float(info_assist['gSRxmax'][i])
            assist.y_max = float(info_assist['gSRymax'][i])
            _sr.append(assist)
        return _sr
    #endregion
    # region SR信息(无归零)
    @property
    def srWithoutZero(self) -> List['StepSr']:
        """SR信息"""
        info_assist = self.DICT_INFO('-t step -e %s/%s -d SR' % (self.job.name, self.name))
        _sr = []
        for i in range(len(info_assist['gSRstep'])):
            assist = StepSr()
            assist.step = info_assist['gSRstep'][i]
            assist.anchor_Point = Point(x=float(info_assist['gSRxa'][i]), y=float(info_assist['gSRya'][i]))
            assist.d_x = float(info_assist['gSRdx'][i])
            assist.d_y = float(info_assist['gSRdy'][i])
            assist.n_x = int(info_assist['gSRnx'][i])
            assist.n_y = int(info_assist['gSRny'][i])
            assist.angle = 360 - float(info_assist['gSRangle'][i])
            assist.mirror = info_assist['gSRmirror'][i]
            assist.x_min = float(info_assist['gSRxmin'][i])
            assist.y_min = float(info_assist['gSRymin'][i])
            assist.x_max = float(info_assist['gSRxmax'][i])
            assist.y_max = float(info_assist['gSRymax'][i])
            _sr.append(assist)
        return _sr
    # endregion
    #region repeat信息
    @property
    def repeat(self) -> List['StepRepeat']:
        info_assist = self.DICT_INFO('-t step -e %s/%s -d REPEAT' % (self.job.name, self.name))
        _repeat = []
        origin_assist = self.origin
        for i in range(len(info_assist['gREPEATstep'])):
            assist = StepRepeat()
            assist.step = info_assist['gREPEATstep'][i]
            assist.anchor_Point = Point(x=float(info_assist['gREPEATxa'][i]) - origin_assist.x, y=float(info_assist['gREPEATya'][i]) - origin_assist.y)
            assist.angle = 360 - float(info_assist['gREPEATangle'][i])
            assist.mirror = info_assist['gREPEATmirror'][i]
            assist.x_min = float(info_assist['gREPEATxmin'][i])
            assist.y_min = float(info_assist['gREPEATymin'][i])
            assist.x_max = float(info_assist['gREPEATxmax'][i])
            assist.y_max = float(info_assist['gREPEATymax'][i])
            _repeat.append(assist)
        return _repeat
    #endregion
    # region repeat信息(无归零)
    @property
    def repeatWithoutZero(self) -> List['StepRepeat']:
        info_assist = self.DICT_INFO('-t step -e %s/%s -d REPEAT' % (self.job.name, self.name))
        _repeat = []
        for i in range(len(info_assist['gREPEATstep'])):
            assist = StepRepeat()
            assist.step = info_assist['gREPEATstep'][i]
            assist.anchor_Point = Point(x=float(info_assist['gREPEATxa'][i]), y=float(info_assist['gREPEATya'][i]))
            assist.angle = 360 - float(info_assist['gREPEATangle'][i])
            assist.mirror = info_assist['gREPEATmirror'][i]
            assist.x_min = float(info_assist['gREPEATxmin'][i])
            assist.y_min = float(info_assist['gREPEATymin'][i])
            assist.x_max = float(info_assist['gREPEATxmax'][i])
            assist.y_max = float(info_assist['gREPEATymax'][i])
            _repeat.append(assist)
        return _repeat
    # endregion
    #region 层对象
    @property
    def layers(self) -> Dict[str, 'Layer']:
        """层对象"""
        info_assist = self.DICT_INFO('-t step -e %s/%s -d LAYERS_LIST' % (self.job.name, self.name))
        _layers = {}
        for layer_name in info_assist['gLAYERS_LIST']:
            _layers[layer_name] = Layer(self.root, self.job, self, layer_name)
        return _layers
    #endregion
    #region 工作层
    @property
    def work_layer(self) -> str:
        """工作层"""
        self.COM('get_work_layer')
        return self.COMANS
    #endregion
    #region 影响层
    @property
    def affected_layers(self) -> List[str]:
        """影响层"""
        self.COM('get_affect_layer')
        return self.COMANS.split()
    #endregion
    #region 选中的数量
    @property
    def selected_count(self) -> int:
        """选中的数量"""
        self.COM('get_select_count')
        return int(self.COMANS)
    #endregion
    #region 当前单位
    @property
    def current_unit(self) -> str:
        """当前单位"""
        self.COM('get_units')
        return self.COMANS
    #endregion
    #region 是否为阴阳拼版或者旋转拼版
    @property
    def isFlipOrRotateStep(self):
        """判断是否为阴阳拼版或者旋转拼版"""
        attrList = [".flipped_of", ".rotated_of", ".released_from"]
        return query(self.attrs.items()).any(lambda x: query(attrList).contains(x[0]) and x[1] != '')
    #endregion
    #region 当前step的所有sr step名列表(包含多级子step,包含自己)
    @property
    def srStepNameList(self) -> List[str]:
        ret = []
        steps = self.job.steps
        def getSrSteps(step):
            if step not in ret:
                ret.append(step)
                stepObj = steps[step]
                for i in stepObj.srWithoutZero:
                    getSrSteps(i.step)
        getSrSteps(self.name)
        return ret
    #endregion
    # region 获取网络列表
    @property
    def net_list(self) -> list:
        info_assist = self.DICT_INFO(args=f'-t step -e {self.job.name}/{self.name} -d NETS_LIST')
        net_list = []
        for net_name in info_assist['gNETS_LIST']:
            net_list.append(net_name)
        return net_list
    # endregion
    # region 获取CheckList列表
    @property
    def checklists(self) -> List['Checklist']:
        info_assist = self.DICT_INFO(args=f'-t step -e {self.job.name}/{self.name} -d CHECKS_LIST')
        checks_list = []
        for check_name in info_assist['gCHECKS_LIST']:
            checks_list.append(Checklist(self.root, self.job, self, check_name))
        return checks_list
    # endregion
    """⬇⬇⬇⬇⬇⬇⬇⬇⬇⬇⬇⬇⬇⬇⬇以下为方法⬇⬇⬇⬇⬇⬇⬇⬇⬇⬇⬇⬇⬇⬇⬇"""
    #region 打开step
    def open(self, iconic: str = 'no', step_init: bool = True, zoom_home: bool = True):
        self.COM('open_entity,job=%s,type=step,name=%s,iconic=%s' % (self.job.name, self.name, iconic))
        self.group = self.COMANS.strip()
        if not self.group:
            self.group = None
            raise RuntimeError('open_entity returned no editor group; initialization stopped')
        if step_init:
            self.stepInit(zoom_home=zoom_home)
    #endregion
    #region 关闭窗口
    def closeWindow(self):
        self.COM('editor_page_close')
    #endregion
    #region 视图归中
    def zoom_home(self):
        self.COM('zoom_home')
    #endregion
    #region 切换视图
    def zoom_area(self, point1: 'Point', point2: 'Point'):
        self.COM(f'zoom_area,x1={str(point1.x):s},y1={str(point1.y):s},x2={str(point2.x):s},y2={str(point2.y):s}')
    #endregion
    #region 显示虚影
    def display_sr(self, display: bool = True):
        assist_dict = {True: 'yes', False: 'no'}
        self.COM('display_sr,display=%s' % assist_dict[display])
    #endregion
    #region 创建轮廓
    def create_profile(self, point1: 'Point' = None, point2: 'Point' = None):
        if point1 and point2:
            self.COM(f'profile_rect,x1={str(point1.x):s},y1={str(point1.y):s},x2={str(point2.x):s},y2={str(point2.y):s}')
        else:
            self.COM('sel_create_profile')
    #endregion
    #region 显示profile
    def display_profile(self, display: bool = True):
        assist_dict = {True: 'yes', False: 'no'}
        self.COM('display_profile,display=%s' % assist_dict[display])
    #endregion
    #region 显示负性
    def display_negative(self, mode: str = 'dim'):
        """
        @param mode: 模式<str>/dim:暗淡，clear:清除
        @return:
        """
        self.COM(f'negative_data,mode={mode:s}')
    #endregion
    #region 改变单位
    def change_unit(self, unit: str):
        self.COM(f'units,type={unit:s}')
    #endregion
    #region 获取鼠标坐标
    def get_mouse_coordinate(self, mode: str = 'p', msg: str = ''):
        """
        @param mode: 模式<str>/p:一点/r:两点
        @param msg: 提示信息
        @return: 单点：点/双点：线段
        """
        if mode == 'p':
            self.MOUSE(mode=mode, msg=msg)
            string_list = self.MOUSEANS.split()
            return Point(x=float(string_list[0]), y=float(string_list[1]))
        elif mode == 'r':
            self.MOUSE(mode=mode, msg=msg)
            string_list = self.MOUSEANS.split()
            return Segment(start_point=Point(x=float(string_list[0]), y=float(string_list[1])), end_point=Point(x=float(string_list[2]), y=float(string_list[3])))
    #endregion
    #region 设置工作层
    def set_work_layer(self, layer_name: str):
        self.clear_all()
        self.display_layer(layer_name=layer_name, number=1, work=False)
    #endregion
    #region 设置工作层(不清除其他影响层)
    def set_work_layer_no_clear(self, layer_name: str):
        self.display_layer(layer_name=layer_name, number=1, work=False)
    #endregion
    #region 影响单个的层
    def setAffectLayer(self, layerName: str):
        self.clear_all()
        self.COM(f'affected_layer,name={layerName},mode=single,affected=yes')
    #endregion
    #region 取消影响单个的层
    def concelAffectLayer(self, layerName: str):
        self.COM(f'affected_layer,name={layerName},mode=single,affected=no')
    #endregion
    #region 显示层
    def display_layer(self, layer_name: str, number: int, display: str = 'yes', work: bool = False):
        """"""
        self.COM('display_layer,name=%s,display=%s,number=%s' % (layer_name, display, str(number)))
        if work:
            self.COM('work_layer,name=%s' % layer_name)
    #endregion
    #region 判断层是否存在
    def is_layers_exist(self, layers:List[str], logic:str = 'and'):
        layers_real = list(self.layers.keys())
        if logic == 'and':
            return query(layers).all(lambda x: query(layers_real).contains(x))
        elif logic == 'or':
            return query(layers_real).intersect(layers).to_list()
        else:
            raise Exception(f'错误的参数:{logic}')
    #endregion
    #region 影响所有层
    def affect_all_layers(self, affect: bool = True):
        assist_dict = {True: 'yes', False: 'no'}
        self.COM('affected_layer,mode=all,affected=%s' % assist_dict[affect])
    #endregion
    #region 影响多层
    def affect_layers(self, layers: List[str], affect: bool = True):
        assist_dict = {True: 'yes', False: 'no'}
        for layer in self.is_layers_exist(layers=layers, logic='or'):
            self.COM('affected_layer,name=%s,mode=single,affected=%s' % (layer, assist_dict[affect]))
    #endregion
    # region 影响Board层
    def affect_board_layers(self, affect: bool = True):
        assist_dict = {True: 'yes', False: 'no'}
        self.COM("affected_layer,mode=board,affected=%s" % (assist_dict[affect]))
    # endregion
    #region 清除影响层，显示层和高亮
    def clear_all(self):
        self.COM('clear_layers')
        self.COM('clear_highlight')
        self.affect_all_layers(affect=False)
    #endregion
    # region 通过过滤影响层
    def affect_layers_by_filter(self, type:str = '',context:str = '',side:str = ''):
        if side == '':
            self.COM('affected_filter,filter=(type=%s&context=%s)' % (type, context) )
        else:
            self.COM('affected_filter,filter=(type=%s&context=%s&side=%s)' % (type, context,side))
    # endregion
    #region 复制选中的物件复制到影响层
    def copySelectedFeaturesToOtherLayerByAffectedLayers(self,  invert:str='no', size:float=0):
        self.COM(f'sel_copy_other,dest=affected_layers,target_layer=,invert={invert:s},dx=0,dy=0,size={str(size)},x_anchor=0,y_anchor=0,rotation=0,mirror=none')
    #endregion
    #region step初始化
    def stepInit(self, zoom_home: bool = True, change_unit: bool = True):
        self.clear_all()
        self.setFilter()
        if change_unit:
            self.change_unit(unit='mm')
        self.current_attribute_set()
        if zoom_home:
            self.zoom_home()
    #endregion
    #region 设置参选器参数
    def setFilter(self, features_types:List[str] = None, polarity:List[str] = None, symbols:List[str] = None, excludeSymbols:List[str] = None, dcode: int = None, profile:str = '', text:str = '', attributes: List[str] = None, logic: str = 'and'):
        if features_types is None: features_types = []
        if polarity is None: polarity = []
        if symbols is None: symbols = []
        if excludeSymbols is None: excludeSymbols = []
        if attributes is None: attributes = []
        self.COM('filter_reset,filter_name=popup')
        if len(features_types) > 0:
            features_types = r'\;'.join(features_types)
            self.COM('filter_set,filter_name=popup,update_popup=yes,feat_types=%s' % features_types)
        if len(polarity) > 0:
            polarity = r'\;'.join(polarity)
            self.COM('filter_set,filter_name=popup,update_popup=yes,polarity=%s' % polarity)
        if len(symbols) > 0:
            symbols = r'\;'.join(symbols)
            self.COM('filter_set,filter_name=popup,update_popup=yes,include_syms=%s' % symbols)
        if len(excludeSymbols) > 0:
            excludeSymbols = r'\;'.join(excludeSymbols)
            self.COM('filter_set,filter_name=popup,update_popup=yes,exclude_syms=%s' % excludeSymbols)
        if dcode:
            self.COM(f'filter_set,filter_name=popup,update_popup=no,dcode={dcode}')
        if profile:
            self.COM(f'filter_set,filter_name=popup,update_popup=no,profile={profile}')
        if text:
            self.COM(f"filter_set,filter_name=popup,update_popup=no,text={text}")
        if len(attributes) > 0:
            for attribute in attributes:
                attribute_list = attribute.split('=')
                if len(attribute_list) == 1:
                    self.COM('filter_atr_set,filter_name=popup,condition=no,attribute=%s' % attribute_list[0])
                else:
                    if attribute_list[0] == 'id':
                        self.COM('filter_atr_set,filter_name=popup,condition=yes,attribute=%s,text=%s,option=%s,min_int_val=%s,max_int_val=%s' % (attribute_list[0], attribute_list[1], attribute_list[1], attribute_list[1], attribute_list[1]))
                    else:
                        self.COM('filter_atr_set,filter_name=popup,condition=yes,attribute=%s,text=%s,option=%s' % (attribute_list[0], attribute_list[1], attribute_list[1]))
            self.COM('filter_atr_logic,filter_name=popup,logic=%s' % logic)
    #endregion
    #region 选择单一物件,select,unselect
    def select_single_feature(self, point:'Point', operation:str = 'select'):
        self.COM(f'sel_single_feat,operation={operation:s},x={str(point.x):s},y={str(point.y):s}')
    #endregion
    #region 选择同层网络物件,select,unselect
    def select_net_feature(self, point:'Point', operation:str='select'):
        self.COM(f'sel_net_feat,operation={operation:s},x={str(point.x):s},y={str(point.y):s}')
    #endregion
    #region 选择同board网络物件,select,unselect
    def select_board_net_feature(self, point:'Point', operation: str = 'select'):
        self.COM(f'sel_board_net_feat,operation={operation:s},x={str(point.x):s},y={str(point.y):s}')
    #endregion
    #region 选择相连线,select,unselect
    def select_polyline_feature(self, point:'Point', operation: str = 'select'):
        self.COM(f'sel_polyline_feat,operation={operation:s},x={str(point.x):s},y={str(point.y):s}')
    #endregion
    #region 选择矩形区域
    def select_features_by_rectangle(self, anchor_point:'Point', anchor_mode: str = 'center', x_size: float = 0, y_size: float = 0, intersect: str = 'no'):
        if anchor_mode == 'center':
            start_point = anchor_point.copy()
            end_point = anchor_point.copy()
            start_point.move(x=-x_size / 2, y=-y_size / 2)
            end_point.move(x=x_size / 2, y=y_size / 2)
        elif anchor_mode == 'left_down':
            start_point = anchor_point.copy()
            end_point = anchor_point.copy()
            end_point.move(x=x_size, y=y_size)
        elif anchor_mode == 'left_up':
            start_point = anchor_point.copy()
            end_point = anchor_point.copy()
            end_point.move(x=x_size, y=-y_size)
        elif anchor_mode == 'right_down':
            start_point = anchor_point.copy()
            end_point = anchor_point.copy()
            end_point.move(x=-x_size, y=y_size)
        elif anchor_mode == 'right_up':
            start_point = anchor_point.copy()
            end_point = anchor_point.copy()
            end_point.move(x=-x_size, y=-y_size)

        self.COM('filter_area_strt')
        self.COM(f'filter_area_xy,x={str(start_point.x):s},y={str(start_point.y):s}')
        self.COM(f'filter_area_xy,x={str(end_point.x):s},y={str(end_point.y):s}')
        self.COM('filter_area_end,layer=,filter_name=popup,operation=select,area_type=rectangle,inside_area=yes,intersect_area=' + intersect)
    #endregion
    #region 取消所有选择
    def select_none_feature(self):
        self.COM('sel_clear_feat')
    #endregion
    #region 选择所有物件(筛选)
    def select_all_features(self):
        self.COM('filter_area_strt')
        self.COM('filter_area_end,layer=,filter_name=popup,operation=select,area_type=none,inside_area=no,intersect_area=no')
    #endregion
    # region 不选择所有物件(筛选)
    def unselect_all_features(self):
        self.COM('filter_area_strt')
        self.COM('filter_area_end,layer=,filter_name=popup,operation=unselect,area_type=none,inside_area=no,intersect_area=no')
    # endregion
    # region 高亮所有物件(筛选)
    def highlight_all_features(self):
        self.COM('filter_highlight,layer=,filter_name=popup')
    # endregion
    #region 反选
    def reverse_selected_features(self):
        self.COM('sel_reverse')
    #endregion
    #region 参考选择
    def select_features_by_reference(self, layer_name: str, mode: str = 'cover', features_types: List[str] = None, polarity: List[str] = None, attributes: List[str] = None, logic: str = 'and', pads_as:str = 'shape'):
        if features_types is None: features_types = ['line', 'pad', 'surface', 'arc', 'text']
        if polarity is None: polarity = ['positive', 'negative']
        if attributes is None: attributes = []
        features_types = r'\;'.join(features_types)
        polarity = r'\;'.join(polarity)
        self.COM('filter_atr_reset,filter_name=ref_select')
        if attributes:
            for attribute in attributes:
                attribute_list = attribute.split('=')
                if len(attribute_list) == 1:
                    self.COM(f'filter_atr_set,filter_name=ref_select,condition=no,attribute={attribute_list[0]:s}')
                else:
                    self.COM(f'filter_atr_set,filter_name=ref_select,condition=yes,attribute={attribute_list[0]:s},text={attribute_list[1]:s},option={attribute_list[1]:s}')
            self.COM(f'filter_atr_logic,filter_name=ref_select,logic={logic:s}')
        self.COM('sel_ref_feat,layers=%s,use=filter,mode=%s,pads_as=%s,f_types=%s,polarity=%s,include_syms=,exclude_syms=,on_multiple=all' % (layer_name, mode, pads_as, features_types, polarity))
        self.COM('filter_atr_reset,filter_name=ref_select')
    #endregion
    #region 参考选择(排除symbol)
    def select_features_by_reference_symbol(self, layer_name: str, mode: str = 'cover', features_types: List[str] = None, polarity: List[str] = None, attributes: List[str] = None, logic: str = 'and', include_symbol: List[str] = None, exclude_symbol: List[str] = None):
        if features_types is None: features_types = ['line', 'pad', 'surface', 'arc', 'text']
        if polarity is None: polarity = ['positive', 'negative']
        if attributes is None: attributes = []
        if include_symbol is None: include_symbol = []
        if exclude_symbol is None: exclude_symbol = []
        features_types = r'\;'.join(features_types)
        polarity = r'\;'.join(polarity)
        exclude_symbol = r'\;'.join(exclude_symbol)
        include_symbol = r'\;'.join(include_symbol)
        self.COM('filter_atr_reset,filter_name=ref_select')
        if attributes:
            for attribute in attributes:
                attribute_list = attribute.split('=')
                if len(attribute_list) == 1:
                    self.COM(f'filter_atr_set,filter_name=ref_select,condition=no,attribute={attribute_list[0]:s}')
                else:
                    self.COM(f'filter_atr_set,filter_name=ref_select,condition=yes,attribute={attribute_list[0]:s},text={attribute_list[1]:s},option={attribute_list[1]:s}')
            self.COM(f'filter_atr_logic,filter_name=ref_select,logic={logic:s}')
        self.COM('sel_ref_feat,layers=%s,use=filter,mode=%s,pads_as=shape,f_types=%s,polarity=%s,include_syms=%s,exclude_syms=%s,on_multiple=all' % (layer_name, mode, features_types, polarity, include_symbol, exclude_symbol))
        self.COM('filter_atr_reset,filter_name=ref_select')
    #endregion
    # region 参考选择(多层)
    def select_features_by_reference_for_layers(self, layers:List[str], mode: str = 'cover', features_types: List[str] = None, polarity: List[str] = None, attributes: List[str] = None, logic: str = 'and'):
        if features_types is None: features_types = ['line', 'pad', 'surface', 'arc', 'text']
        if polarity is None: polarity = ['positive', 'negative']
        if attributes is None: attributes = []
        features_types = r'\;'.join(features_types)
        polarity = r'\;'.join(polarity)
        self.COM('filter_atr_reset,filter_name=ref_select')
        if attributes:
            for attribute in attributes:
                attribute_list = attribute.split('=')
                if len(attribute_list) == 1:
                    self.COM(f'filter_atr_set,filter_name=ref_select,condition=no,attribute={attribute_list[0]:s}')
                else:
                    self.COM(f'filter_atr_set,filter_name=ref_select,condition=yes,attribute={attribute_list[0]:s},text={attribute_list[1]:s},option={attribute_list[1]:s}')
            self.COM(f'filter_atr_logic,filter_name=ref_select,logic={logic:s}')
        self.COM('sel_ref_feat,layers=%s,use=filter,mode=%s,pads_as=shape,f_types=%s,polarity=%s,include_syms=,exclude_syms=,on_multiple=all' % (r'\;'.join(layers), mode, features_types, polarity))
        self.COM('filter_atr_reset,filter_name=ref_select')
    # endregion
    #region 选择指定序号的物件
    def select_features_by_index(self, layer_name: str, index: int):
        """
        :param layer_name: 层名
        :param index: 序号
        """
        self.COM(f'sel_layer_feat,operation=select,layer={layer_name:s},index={str(index):s}')
    #endregion
    #region 选择via pad
    def select_via_pad(self):
        self.select_none_feature()
        self.setFilter(features_types=['pad'], polarity=['positive'], attributes=['.drill=via'])
        self.select_all_features()
        self.setFilter()
    #endregion
    #region 选择npt pad
    def select_npt_pad(self):
        self.select_none_feature()
        self.setFilter(features_types=['pad', 'line'], polarity=['positive'], attributes=['.drill=non_plated'])
        self.select_all_features()
        self.setFilter()
    #endregion
    #region 选择pth pad
    def select_pth_pad(self):
        self.select_none_feature()
        self.setFilter(features_types=['pad', 'line'], polarity=['positive'], attributes=['.drill=plated'])
        self.select_all_features()
        self.setFilter()
    #endregion
    #region 选择pth孔pad(不选槽)
    def select_pth_drill_pad(self):
        self.select_none_feature()
        self.setFilter(features_types=['pad'], polarity=['positive'], attributes=['.drill=plated'])
        self.select_all_features()
        self.setFilter()
    #endregion
    #region 选择smd pad
    def select_smd_pad(self):
        self.select_none_feature()
        self.setFilter(features_types=['pad'], polarity=['positive'], attributes=['.smd'])
        self.select_all_features()
        self.setFilter()
    #endregion
    #region 设置当前属性
    def current_attribute_set(self, attributes: List[str] = None):
        if attributes is None: attributes = []
        self.COM('cur_atr_reset')
        if len(attributes) > 0:
            for attribute in attributes:
                attribute_list = attribute.split('=')
                if len(attribute_list) == 1:
                    self.COM('cur_atr_set,attribute=%s' % attribute_list[0])
                else:
                    self.COM('cur_atr_set,attribute=%s,text=%s,option=%s' % (attribute_list[0], attribute_list[1], attribute_list[1]))
    #endregion
    #region 定义features属性
    def define_features_attribute(self, attributes: List[str] = None):
        if attributes is None: attributes = []
        self.current_attribute_set(attributes=attributes)
        self.COM('sel_change_atr,mode=add')
        self.current_attribute_set()
    #endregion
    #region 删除所有Attributes
    def delete_all_attributes(self):
        self.COM(r'sel_delete_atr,attributes=.area\;.dummy_pin\;.avoid_pattern_fill\;.avoid_shave\;.clear_dont_opt\;.tapering_feature\;.detch_comp\;.detch_smooth\;.detch_tapering\;'
                 r'.force_galv_etch\;.osp_pad\;.bonding_pad_comp\;.brk_point\;.canned_text\;.critical_net\;.critical_tp\;.deferred\;.dont_repair\;.drill_noopt\;'
                 r'.dxf_dimension\;.et_align\;.et_stamp\;.etch_comp_addition\;.foot_down\;.full_plane\;.gold_plating\;.hatch\;.hatch_border\;.ignore_action\;.imp_line\;'
                 r'.is_capped\;.lpol_surf\;.mount_hole\;.n_electric\;.net_point\;.nfp\;.nfl\;.nomenclature\;.non_tp\;.non_np\;.notest_req\;.orbotech_plot_stamp\;.out_nc_ignore\;'
                 r'.out_nc_verif\;.out_orig\;.patch\;.pattern_fill\;.plating_bar\;.rout_plated\;.shave\;.sliver_fill\;.smd\;.bga\;.via_pad\;.laser_via_pad\;.pth_pad\;.npth_pad\;.copper_defined\;'
                 r'.solder_defined\;.embedded\;.partially_embedded\;.covered\;.partially_covered\;.smooth\;.tear_drop\;.test_point\;.test_req\;.tie\;.tie_plane\;.tiedown\;.tooling_hole\;.drawing_outline\;'
                 r'.drawing_template\;.drawing_profile\;.orig_tooling_holes_set\;.out_break\;.out_scale\;.out_drill_optional\;.out_rout_optional\;.critical_trace\;.non_critical_trace\;.non_functional_trace\;'
                 r'.hatch_serrated_border\;.string_mirrored\;.bump_pad\;.ball_pad\;.area_name\;.bit\;.cdr14_zone_type\;.cdr14_stages\;.color\;.etm_pin_name\;.fiducial_name\;.geometry\;.inp_net_name\;.orig_features\;'
                 r'.dfm_added_shave\;.orig_size_mm\;.orig_size_inch\;.source_llayer\;.step_numbering\;.imp_info\;.string\;.rout_message\;.tooling_holes_purpose\;.pnl_place\;.spo_shape\;.hp3070_probe_access\;.net_name\;'
                 r'.net_physical_type\;.net_spacing_type\;.detch_orig_type\;.comp\;.drill\;.drill_sr_zero\;.drill_stage\;.drill_first_last\;.etm_constant_drill_usage\;.generated_net_point\;.orbotech_barcode_string\;.pad_usage\;'
                 r'.plated_type\;.rout_plunge_mode\;.rout_pocket_direction\;.rout_snake_direction\;.rout_pocket_mode\;.rout_type\;.via_type_pad\;.via_type\;.pressure_foot\;.spo_w_mode\;.spo_h_mode\;.spo_s_mode\;.spo_p_mode\;.test_potential\;'
                 r'.sip\;.aoi_cpbm\;.aoi_cpcu\;.aoi_drbm\;.aoi_drcu\;.aoi_value\;.detch_orig_nf\;.cdr_val\;.connection_id\;.cut_line\;.drill_flag\;.extended\;.feed\;.imp_line_candidate\;.jtag_component_id\;.orig_surf\;.out_flag\;.pilot_hole\;'
                 r'.rout_chain\;.rout_cutoff_feed\;.rout_flag\;.rout_plunge_feed\;.rout_plunge_val_v1\;.rout_plunge_val_v2\;.rout_pocket_feed\;.side_proximity\;.speed\;.infeed_speed\;.retract_speed\;.tooling_holes_set\;'
                 r'.tooling_holes_relation\;.tooling_holes_index\;.lyr_prf_ref\;.feature_fill_margin\;.combined_size\;.pilot_hole_offset_along\;.pilot_hole_offset_perpend\;.pitch\;.rout_plunge_val_a\;.rout_plunge_val_b\;'
                 r'.rout_plunge_val_c\;.rout_plunge_val_d\;.rout_plunge_val_e\;.rout_plunge_val_f\;.rout_pocket_overlap\;.rout_grid_x_offset\;.rout_grid_y_offset\;.rout_tool\;.rout_tool2\;.spacing_req\;.surface_outline_widths\;'
                 r'.drawing_magnify\;.depth\;.spo_move_center\;.spo_w_val\;.spo_w_fact\;.spo_h_val\;.spo_h_fact\;.spo_s_val\;.spo_s_fact\;.string_angle')
    #endregion
    #region 解锁料号
    def unlockStep(self):
        self.VOF()
        self.COM(f'change_step_dependency,job={self.job.name},step={self.name},operation=release')
        self.VON()
    #endregion
    #region 关闭对称性检查
    def matrix_suspend_symmetry_check_off(self):
        self.VOF()
        self.COM(f'matrix_suspend_symmetry_check,job={self.job.name},matrix=matrix,suspend=yes')
        self.VON()
    #endregion
    #region 打开对称性检查
    def matrix_suspend_symmetry_check_on(self):
        self.VOF()
        self.COM(f'matrix_suspend_symmetry_check,job={self.job.name},matrix=matrix,suspend=no')
        self.VON()
    #endregion
    #region 刷新step
    def updateStep(self):
        self.VOF()
        self.COM(f'change_step_dependency,job={self.job.name},step={self.name},operation=release')
        self.COM(f'change_step_dependency,job={self.job.name},step={self.name},operation=restore')
        self.COM(f'update_dependent_step,job={self.job.name},step={self.name}')
        self.VON()
    #endregion
    #region 添加中文字符
    def add_chinese_text(self, geometry:'Point', text:str, x_size:float, y_size:float, font_name:str, width_factor:float, angle:float = 0, mirror:str = 'no', polarity:str = 'positive', attributes:List[str]=None):
        if attributes is None: attributes = []
        self.current_attribute_set(attributes)
        self.COM(f'add_text,mirror={mirror:s},bar_char_set=full_ascii,fontname={font_name:s},x={str(geometry.x):s},'
                 f'bar_type=UPC39,bar_height=0.178,y={str(geometry.y):s},text={text:s},bar_width=0.008,y_size={y_size / 1000:f},ver=1,x_size={x_size / 1000:f},'
                 f'angle={(360 - angle) % 360:f},bar_add_string_pos=top,bar_add_string=yes,w_factor={str(width_factor)},bar_background=yes,polarity={polarity:s},type=string,attributes={ "yes" if attributes else "no":s}')
        self.current_attribute_set()
    #endregion
    #region 添加字符
    def add_text(self, geometry:'Point', text:str, x_size:float, y_size:float, font_name:str, width_factor:float, angle:float = 0, mirror:str = 'no', polarity:str = 'positive', attributes:List[str]=None):
        if attributes is None: attributes = []
        self.current_attribute_set(attributes)
        self.COM(f'add_text,attributes={"yes" if attributes else "no":s},type=string,x={str(geometry.x):s},y={str(geometry.y):s},text={text:s},x_size={str(x_size / 1000):s},y_size={str(y_size / 1000):s},'
                 f'w_factor={str(width_factor):s},polarity={polarity:s},angle={str((360 - angle) % 360):s},mirror={mirror:s},fontname={font_name:s},ver=1')
        self.current_attribute_set()
    #endregion
    #region 修改字符
    def change_text(self, text:str, x_size:float, y_size:float, font_name:str, width_factor:float, angle:float = 0, mirror:str = 'no', polarity:str = 'positive'):
        self.COM(f'sel_change_txt,text={text:s},x_size={str(x_size / 1000):s},x_space=0,y_size={str(y_size / 1000):s},w_factor={str(width_factor):s},polarity={polarity:s},angle={str((360 - angle) % 360):s},mirror={mirror:s},fontname={font_name:s}')
    #endregion
    #region 只修改字
    def change_text_only(self, text:str):
        self.COM(f'sel_change_txt,text={text:s}')
    #endregion
    #region 添加canned字符
    def add_canned_text(self, geometry:'Point', text:str, x_size:float, y_size:float, font_name:str, width_factor:float, angle:float = 0, mirror:str = 'no', polarity:str = 'positive', attributes:List[str]=None):
        if attributes is None: attributes = []
        self.current_attribute_set(attributes)
        self.COM(f'add_text,attributes={"yes" if attributes else "no":s},type=canned_text,x={str(geometry.x):s},y={str(geometry.y):s},text={text:s},x_size={str(x_size / 1000):s},y_size={str(y_size / 1000):s},'
                 f'w_factor={str(width_factor):s},polarity={polarity:s},angle={str((360 - angle) % 360):s},mirror={mirror:s},fontname={font_name:s},ver=1')
        self.current_attribute_set()
    #endregion
    #region 添加矩形的铜皮
    def add_rect_surface(self, start_point: 'Point', end_point: 'Point', polarity: str = 'positive', attributes: List[str] = None):
        if attributes is None: attributes = []
        self.current_attribute_set(attributes)
        self.COM(f'add_surf_strt,surf_type=feature')
        self.COM(f'add_surf_poly_strt,x={str(start_point.x):s},y={str(start_point.y):s}')
        self.COM(f'add_surf_poly_seg,x={str(start_point.x):s},y={str(end_point.y):s}')
        self.COM(f'add_surf_poly_seg,x={str(end_point.x):s},y={str(end_point.y):s}')
        self.COM(f'add_surf_poly_seg,x={str(end_point.x):s},y={str(start_point.y):s}')
        self.COM(f'add_surf_poly_seg,x={str(start_point.x):s},y={str(start_point.y):s}')
        self.COM(f'add_surf_poly_end')
        self.COM(f'add_surf_end,attributes={"yes" if attributes else "no"},polarity={polarity:s}')
        self.current_attribute_set()
    #endregion
    #region 以中心和宽高的方式添加铜皮
    def add_rect_surface_by_center(self, center_point: 'Point', width:float, height:float, polarity: str = 'positive', attributes: List[str] = None):
        if attributes is None: attributes = []
        start_point = center_point.copy()
        start_point.move(-width / 2, -height / 2)
        end_point = center_point.copy()
        end_point.move(width / 2, height / 2)
        self.add_rect_surface(start_point, end_point, polarity=polarity, attributes=attributes)
    #endregion
    #region 复制选中的物件复制到另一层
    def copySelectedFeaturesToOtherLayerByLayerName(self, targetLayer:str, invert:str='no', size:float=0, replace:bool=False):
        if replace:
            self.removeLayers([targetLayer])
        self.COM(f'sel_copy_other,dest=layer_name,target_layer={targetLayer:s},invert={invert:s},dx=0,dy=0,size={str(size)},x_anchor=0,y_anchor=0,rotation=0,mirror=none')
    #endregion
    #region 移动选中的物件复制到另一层
    def moveSelectedFeaturesToOtherLayerByLayerName(self, targetLayer:str, invert:str ='no', size:float=0, replace:bool=False):
        if replace:
            self.removeLayers([targetLayer])
        self.COM(f'sel_move_other,target_layer={targetLayer:s},invert={invert:s},dx=0,dy=0,size={str(size):s},x_anchor=0,y_anchor=0,rotation=0,mirror=none')
    #endregion
    #region 移除层
    def removeLayers(self, layers:List[str]):
        self.VOF()
        for layer in layers:
            self.COM('delete_layer,layer=%s' % layer)
        self.VON()
    #endregion
    #region转成铜皮
    def selectedFeaturesContourize(self, mode:str='x_and_y', clear_hole:float = 76.2, accuracy:float = 10):
        """
        @param mode: area/x_and_y/x_or_y
        @return:
        """
        self.COM(f'sel_contourize,accuracy={accuracy},break_to_islands=yes,clean_hole_size={clear_hole},clean_hole_mode={mode:s},validate_result=no')
    #endregion
    #region 改变symbol
    def change_symbol(self, symbol: str):
        self.COM(f'sel_change_sym,symbol={symbol:s},reset_angle=no')
    #endregion
    #region 删除选中物
    def delete_selected_features(self):
        self.COM('sel_delete')
    #endregion
    #region 创建层
    def create_layer(self, layer_name: str, context: str = 'misc', layer_type: str = 'document', polarity: str = 'positive', ins_layer: str = '', replace: bool = True):
        if replace:
            self.removeLayers([layer_name])
        self.COM('create_layer,layer=%s,context=%s,type=%s,polarity=%s,ins_layer=%s' % (layer_name, context, layer_type, polarity, ins_layer))
    #endregion
    #region 增大减小尺寸
    def selected_features_resize(self, size: float):
        self.COM(f'sel_resize,size={size:f},corner_ctl=no')
    #endregion
    #region 删除较小的重孔
    def removeDupToolCovered(self,layers:List[str]):
        layers = r'\;'.join(layers)
        self.COM(f'chklist_single,action=valor_dfm_nfpr,show=no')
        self.COM(rf'chklist_cupd,chklist=valor_dfm_nfpr,nact=1,params=((pp_layer={layers})(pp_delete=Duplicate\;Covered)(pp_work=Features)(pp_drill=PTH\;NPTH\;Via\;PTH - Pressfit\;Via - Laser\;Via - Photo)(pp_non_drilled=No)(pp_in_selected=All)(pp_remove_mark=Remove)),mode=regular')
        self.COM('chklist_run,chklist=valor_dfm_nfpr,nact=1,area=profile')
    #endregion
    #region 实体化
    def flatten_layer(self, source_layer: str, target_layer: str):
        self.COM('flatten_layer,source_layer=%s,target_layer=%s' % (source_layer, target_layer))
    #endregion
    #region optimize_level层
    def optimize_level(self, source_layer: str, target_layer: str, levels:int = 1):
        self.COM(f'optimize_levels,layer={source_layer},opt_layer={target_layer},levels={levels}')
    #endregion
    #region 添加table row
    def add_sr_table_row(self, line:str, step:str, point:'Point', nx:str = '1', ny: str = '1', dx: str = '0', dy: str = '0', angle: str = '0', mirror: str = 'no'):
        self.COM('sr_tab_add,line=%s,step=%s,x=%s,y=%s,nx=%s,ny=%s,dx=%s,dy=%s,angle=%s,mirror=%s' % (line, step, str(point.x), str(point.y), nx, ny, dx, dy, angle, mirror))
    #endregion
    #region 改变table row
    def change_sr_table_row(self, line: str, step: str, point: 'Point', nx: str = '1', ny: str = '1', dx: str = '0', dy: str = '0', angle: str = '0', mirror: str = 'no'):
        self.COM('sr_tab_change,line=%s,step=%s,x=%s,y=%s,nx=%s,ny=%s,dx=%s,dy=%s,angle=%s,mirror=%s' % (line, step, str(point.x), str(point.y), nx, ny, dx, dy, angle, mirror))
    #endregion
    #region 删除table row
    def delete_sr_table_row(self, index:int):
        self.COM(f'sr_tab_del,line={index}')
    #endregion
    # region sr编辑器打开/关闭
    def sr_edit(self,display:bool):
        if display:
            self.COM('sredit_popup')
        else:
            self.COM('sredit_close')
    # endregion
    # region 倒角
    def chamfer(self, radius:int):
        self.COM('sel_intersect_best,function=find_connect,mode=round,radius=%s,length_x=0,length_y=0,type_x=length,type_y=length,show_all=no,keep_remainder1=no,keep_remainder2=no,ang_x=0,ang_y=0' %(radius))
    # endregion
    #region 跨job step复制
    def copy_layer_features(self, source_job: str, source_step: str, source_layer: str, dest_layer: str, mode: str = 'replace', invert: str = 'no', copy_notes='no', copy_attrs='new_layers_only', copy_sr_feat='no', copy_lpd='new_layers_only'):
        self.COM(f'copy_layer,source_job={source_job:s},source_step={source_step:s},source_layer={source_layer:s},dest=layer_name,dest_layer={dest_layer:s},mode={mode:s},invert={invert:s},copy_notes={copy_notes},copy_attrs={copy_attrs},copy_sr_feat={copy_sr_feat},copy_lpd={copy_lpd}')
    #endregion
    #region 设置fill参数为solid surface
    def set_fill_param_solid_surface(self):
        self.COM(f'fill_params,type=solid,solid_type=surface')
    #endregion
    # region 设置fill参数为pattern
    def set_fill_param_pattern(self, symbol:str, dx:float, dy:float, x_off:float=0, y_off:float=0, origin_type:str='limits', break_partial:str='no', cut_prims:str='no',outline_draw:str='no',outline_width:float=0,outline_invert:str='no'):
        self.COM(f'fill_params,type=pattern,origin_type={origin_type},solid_type=surface,std_type=line,min_brush=25.4,'
                 f'use_arcs=yes,symbol={symbol},dx={dx},dy={dy},x_off={x_off},y_off={y_off},std_angle=45,std_line_width=254,std_step_dist=1270,'
                 f'std_indent=odd,break_partial={break_partial},cut_prims={cut_prims},outline_draw={outline_draw},outline_width={outline_width},outline_invert={outline_invert}')
    # endregion
    # region 设置fill参数为solid
    def set_fill_param_solid(self, type:str ,min_brush:float):
        self.COM(f'fill_params, type = {type}, origin_type = datum, solid_type = fill, std_type = line, min_brush = {min_brush}, use_arcs = yes, symbol =, dx = 2.54, dy = 2.54, x_off = 0, y_off = 0, std_angle = 45, std_line_width = 254, std_step_dist = 1270, std_indent = odd, break_partial = yes, cut_prims = no, outline_draw = no, outline_width = 0, outline_invert = no')
    # endregion
    #region 选择的feature fill
    def sel_fill(self):
        self.COM('sel_fill')
    #endregion
    #region 线转pad
    def line2pad(self):
        self.COM('sel_line2pad')
    #endregion
    #region break
    def sel_break(self):
        self.COM('sel_break')
    #endregion
    #region 剪切区域通过层名，参考feature
    def clip_area_by_name_ref_for_all(self, layer:str, ref_layer:str, margin:float, contour_cut:str= 'yes'):
        self.COM("clip_area_strt")
        self.COM(rf'clip_area_end,layers_mode=layer_name,layer={layer},area=reference,area_type=rectangle,inout=inside,contour_cut={contour_cut},margin={margin},ref_layer={ref_layer},feat_types=line\;pad\;surface\;arc\;text')
    #endregion
    #region input钻带
    def inputDrill(self, path, unit, zeroesOmitted, nf1, nf2, toolUnits, name):
        self.COM('input_manual_reset')
        self.COM(f"input_manual_set,path={path},job={self.job.name},step={self.name},format=Excellon2,data_type=ascii,units={unit},coordinates=absolute,zeroes={zeroesOmitted},nf1={nf1},nf2={nf2},decimal=no,separator=nl,tool_units={toolUnits},layer={name},wheel=,wheel_template=,nf_comp=0,multiplier=1,text_line_width=0.0024,signed_coords=no,break_sr=yes,drill_only=no,merge_by_rule=no,threshold=200,resolution=3")
        self.COM('input_manual,script_path=')
    #endregion
    #region 转化
    def sel_transform(self, anchor_point:'Point', x_scale:float = 1, y_scale:float = 1, x_offset:float = 0, y_offset: float = 0, angle: float = 0, mode: str = 'anchor', oper: str = 'scale', duplicate: str = 'no'):
        cmd = ",direction=cw" if PublicFuncs.is_incampro(Genesis.pid) else ''
        self.COM(f'sel_transform,mode={mode:s},oper={oper:s},duplicate={duplicate:s},x_anchor={str(anchor_point.x):s},y_anchor={str(anchor_point.y)},angle={str((360 - angle) % 360):s},'
                 f'x_scale={str(x_scale):s},y_scale={str(y_scale):s},x_offset={str(x_offset)},y_offset={str(y_offset)}{cmd}')
    #endregion
    #region 对比层
    def compareLayer(self, layer1:str, job2:str, step2:str, layer2:str, mapLayer:str, considerSr:str = 'yes', tol:float = 25.4, mapLayerRes:float = 2000):
        self.COM(f'compare_layers,layer1={layer1},job2={job2},step2={step2},layer2={layer2},layer2_ext=,tol={tol},area=global,ignore_attr=,map_layer={mapLayer},map_layer_res={mapLayerRes},consider_sr={considerSr}')
        return int(self.COMANS)
    #endregion
    #region 设置极性为正性
    def sel_polarity_positive(self):
        self.COM('sel_polarity,polarity=positive')
    #endregion
    # region 设置极性为负性
    def sel_polarity_negative(self):
        self.COM('sel_polarity,polarity=negative')
    # endregion
    # region 设置极性翻转
    def sel_polarity_invert(self):
        self.COM('sel_invert')
    # endregion
    #region 切去(clip)物体
    def clip_features(self, layers_mode:str = "affected_layers", layer: str="", area: str ="profile", inout: str = "outside", contour_cut: str = 'no', margin: float = 0, features_types: List[str] = None):
        if features_types is None: features_types = ['line', 'pad', 'surface', 'arc', 'text']
        features_types = r'\;'.join(features_types)
        self.COM("clip_area_strt")
        self.COM("clip_area_end,layers_mode=%s,layer=%s,area=%s,area_type=rectangle,inout=%s,contour_cut=%s,margin=%s,feat_types=%s" %(layers_mode, layer, area, inout, contour_cut, margin, features_types ) )
    #endregion
    # region 选中profile外
    def select_outside_profile(self):
        self.COM("sel_clear_feat")
        self.COM("filter_reset,filter_name=popup")
        self.COM("filter_set,filter_name=popup,update_popup=no,profile=out")
        self.COM("filter_area_strt")
        self.COM("filter_area_end,layer=,filter_name=popup,operation=select,area_type=none,inside_area=no,intersect_area=no")
        self.COM("filter_reset,filter_name=popup")
        self.COM('get_select_count')
        if self.COMANS != "0":
            return "yes"
        else:
            return "no"
    # endregion
    # region 选中profile内
    def select_inside_profile(self):
        self.COM("sel_clear_feat")
        self.COM("filter_reset,filter_name=popup")
        self.COM("filter_set,filter_name=popup,update_popup=no,profile=in")
        self.COM("filter_area_strt")
        self.COM("filter_area_end,layer=,filter_name=popup,operation=select,area_type=none,inside_area=no,intersect_area=no")
        self.COM("filter_reset,filter_name=popup")
        self.COM('get_select_count')
        if self.COMANS != "0":
            return "yes"
        else:
            return "no"
    # endregion
    # region 通过属性选择
    def select_serveral_diff_attr(self,list_attr_):
        self.COM("sel_clear_feat")
        self.COM("filter_reset,filter_name=popup")
        for attr_ in list_attr_:
            self.COM("filter_atr_set,filter_name=popup,condition=yes,attribute={},text={},option={}".format(attr_[0],attr_[1],attr_[2]))
        self.COM("filter_atr_logic,filter_name=popup,logic=or")
        self.COM("filter_area_strt")
        self.COM(
            "filter_area_end,layer=,filter_name=popup,operation=select,area_type=none,inside_area=no,intersect_area=no")
        self.COM('get_select_count')
        if self.COMANS != "0":
            return "yes"
        else:
            return "no"
    # endregion
    # region 打散外形(cut_data)
    def selected_features_cut_data(self):
            self.COM('sel_cut_data,det_tol=25.4,con_tol=25.4,rad_tol=2.54,filter_overlaps=no,delete_doubles=no,use_order=yes,ignore_width=yes,ignore_holes=none,start_positive=yes,polarity_of_touching=same')
    # endregion
    # region 铜皮转pad
    def surface_to_pad(self):
        if self.current_unit == 'inch':
            self.COM('sel_cont2pad,match_tol=1,restriction=,min_size=5,max_size=100000,suffix=+++')
        elif self.current_unit == 'mm':
            self.COM('sel_cont2pad,match_tol=25.4,restriction=,min_size=127,max_size=2540000,suffix=+++')
    # endregion
    # region pad转line
    def pad2line(self):
        self.COM('sel_pad2line')
    # endregion
    # region 把profile变成线
    def profile2rout(self, layer:str, width:float ):
        self.COM('profile_to_rout,layer={},width={}'.format(layer, width))
    # endregion
    # region 同层移动选中
    def move_selected(self, x: float, y: float):
        self.COM('sel_move,dx={},dy={}'.format(x,y))
    # endregion
    # region ipc网络分析
    def ipc_net_analyze(self, is_close=False, exportFile=""):
        self.COM('netlist_page_open,set=check,job1=%s,step1=%s,type1=ref,job2=%s,step2=%s,type2=cur' % (self.job.name, self.name, self.job.name, self.name))
        self.COM('netlist_auto_reg,job=%s,step=%s' % (self.job.name, self.name))
        self.COM('cadnet_reduce_points_to_center,job=%s,step=%s,radius=2' % (self.job.name, self.name))
        self.COM('netlist_recalc,job=%s,step=%s,type=cad,display=top' % (self.job.name, self.name))
        self.COM('netlist_recalc,job=%s,step=%s,type=cur,display=bottom' % (self.job.name, self.name))
        self.COM('netlist_compare,job1=%s,step1=%s,type1=cad,job2=%s,step2=%s,type2=cur,display=yes,filter_ignore_net_names=no,filter_cad_problem=no,filter_nfp=no,filter_attr_diff=no,filter_extra_on_pad=no,filter_backdrill=no' % (self.job.name, self.name, self.job.name, self.name))
        if is_close:
            self.COM('netlist_page_close')
        if exportFile != "":
            self.COM("netlist_save_compare_results,out_file=%s" % exportFile)
    # endregion
    # region 从数据库获取checklist
    def get_checklist_from_lib(self,checklist: str):
        self.VOF()
        self.COM("chklist_from_lib,chklist=%s" % checklist)
        self.VON()
    # endregion
    #region 创建checklist
    def create_checklist(self, checklist: str):
        checklistObj = query(self.checklists).first_or_default(None, lambda x: x.name == checklist)
        if checklistObj:
            checklistObj.delete()
        self.COM(f'chklist_create,chklist={checklist:s}')
    #endregion
    #region 层备份
    def layers_backups(self, layers: list, prefix: str = '', suffix: str = '++++', mode: str = 'append'):
        if mode == 'replace':
            for layer in layers:
                if self.is_layers_exist(layers=[f'{prefix:s}{layer:s}{suffix:s}']):
                    self.copy_layer_features(source_job=self.job.name, source_step=self.name,source_layer=f'{prefix:s}{layer:s}{suffix:s}', dest_layer=layer)
                else:
                    self.copy_layer_features(source_job=self.job.name, source_step=self.name, source_layer=layer,dest_layer=f'{prefix:s}{layer:s}{suffix:s}')
        elif mode == 'append':
            for layer in layers:
                self.copy_layer_features(source_job=self.job.name, source_step=self.name, source_layer=layer,dest_layer=f'{prefix:s}{layer:s}{suffix:s}')
    #endregion
    #region 添加pad
    def add_pad(self, geometry:'Point', symbol: str, polarity: str = 'positive', angle: float = 0, mirror: str = 'no',n_x: int = 1, n_y: int = 1, d_x: float = 0, d_y: float = 0, x_scale: float = 1, y_scale: float = 1,attributes: List[str] = None):
        if attributes is None: attributes = []
        self.current_attribute_set(attributes=attributes)
        self.COM(f'add_pad,attributes={"yes" if attributes else "no":s},x={str(geometry.x):s},y={str(geometry.y):s},symbol={symbol:s},polarity={polarity:s},angle={str((360 - angle) % 360):s},mirror={mirror:s},nx={str(n_x):s},ny={str(n_y):s},dx={str(d_x):s},dy={str(d_y):s},xscale={str(x_scale):s},yscale={str(y_scale):s}')
        self.current_attribute_set()
    #endregion
    # region 拉长线和pad
    def selected_slots_extend(self, size: float, mode: str = 'ext_by', from_point: str = 'center'):
        self.COM(f'sel_extend_slots,mode={mode:s},size={str(size):s},from={from_point:s}')
    # endregion
    # region 输出PDF
    def print_pdf(self,layers_name, mirror_layers, dest_fname, title="", draw_profile="no", draw_per_layer="yes",
                  label_layers="no", paper_size="A4", orient="none", paper_orient="portrait", page_numbering="no",
                  top_margin="0", bottom_margin="0", left_margin="0", right_margin="0", color1="990000", color2="99",
                  color3="9999", color4="990099", color5="999900", color6="9900"):
        """
        输出PDF

        Args:
            layers_name: 层名列表
            mirror_layers: 镜像层名列表
            dest_fname: 输出路径
            title: 标题
            draw_profile: 打印profile/yes:打印/no:不打印
            draw_per_layer: 是否单独打印层/yes:单独/no:重叠
            label_layers: 层名label位置no/top/bottom
            paper_size: 输出尺寸/A4/A1
            orient: 方向/landscape:水平/portrait:竖直/none:自行
            paper_orient: 方向/landscape:水平/portrait:竖直
            page_numbering: 页码/yes/no
            top_margin: 边缘间距（下同）
            bottom_margin: 下边缘间距
            left_margin: 左边缘间距
            right_margin: 右边缘间距
            color1: 颜色1（下同）
            color2: 颜色2
            color3: 颜色3
            color4: 颜色4
            color5: 颜色5
            color6: 颜色6
        """
        # 将层名列表转换为分号分隔的字符串
        layers_str = ';'.join(layers_name) if layers_name else ""
        mirror_str = ';'.join(mirror_layers) if mirror_layers else ""

        # 构建COM命令
        com_command = (f"print,title={title},layer_name={layers_str},"
                       f"mirrored_layers={mirror_str},draw_profile={draw_profile},"
                       f"drawing_per_layer={draw_per_layer},label_layers={label_layers},"
                       f"dest=pdf_file,num_copies=1,dest_fname={dest_fname},"
                       f"paper_size={paper_size},scale_to=0,nx=1,ny=1,orient={orient},"
                       f"paper_orient={paper_orient},paper_width=0,paper_height=0,"
                       f"paper_units=inch,auto_tray=no,page_numbering={page_numbering},"
                       f"top_margin={top_margin},bottom_margin={bottom_margin},"
                       f"left_margin={left_margin},right_margin={right_margin},"
                       f"x_spacing=0,y_spacing=0,color1={color1},color2={color2},"
                       f"color3={color3},color4={color4},color5={color5},color6={color6}")

        # 调用COM方法（假设有COM函数可用）
        self.COM(com_command)
    # endregion
    # region 输出gerber（命令单位为inch，注意转化数值）
    def outputGerber(self, layers:list, dirPath, prefix = "", suffix = "", break_sr='yes', break_symbols='yes', break_arc='yes', units='inch', zeroes='leading', nf1=2, nf2=6, min_brush=0.1, x_anchor=0, y_anchor=0, x_scale=1, y_scale=1):
        self.VOF()
        Genesis.vof = False
        self.COM(f"output_layer_reset")
        for layer in layers:
            self.COM(f"output_layer_set,layer={layer},angle=0,mirror=no,x_scale={x_scale},y_scale={y_scale},comp=0,"
                     f"polarity=positive,setupfile=,setupfiletmp=,line_units=inch,gscl_file=,step_scale=no")
        self.COM(f"output,job={self.job.name},step={self.name},format=Gerber274x,dir_path={dirPath},prefix={prefix},suffix={suffix},"
                 f"break_sr={break_sr},break_symbols={break_symbols},break_arc={break_arc},scale_mode=all,surface_mode=contour,min_brush={min_brush},units={units},"
                 f"coordinates=absolute,zeroes={zeroes},nf1={nf1},nf2={nf2},x_anchor={x_anchor},y_anchor={y_anchor},wheel=,x_offset=0,y_offset=0,line_units=inch,"
                 f"override_online=yes,film_size_cross_scan=0,film_size_along_scan=0,ds_model=RG6500")
        self.VON()
    # endregion
    # region 输出dxf
    def outputDxf(self,job_name, step_name, layers:list, dirPath, prefix = "", suffix = "",output_files = "single"):
        self.COM(f"output_layer_reset")
        for layer in layers:
            self.COM(f"output_layer_set,layer={layer},angle=0,mirror=no,x_scale=1,y_scale=1,comp=0,"
                     f"polarity=positive,setupfile=,setupfiletmp=,line_units=inch,gscl_file=,step_scale=no")
        self.COM(f"output,job={job_name},step={step_name},format=DXF,dir_path={dirPath},prefix={prefix},suffix={suffix},"
                 f"break_sr=yes,break_symbols=yes,break_arc=no,scale_mode=all,surface_mode=fill,min_brush=1,units=mm,"
                 f"x_anchor=0,y_anchor=0,x_offset=0,y_offset=0,line_units=inch,override_online=yes,pads_2circles=yes,"
                 f"draft=no,contour_to_hatch=no,pad_outline=yes,output_files={output_files},file_ver=old")
    # endregion
    #region 将feature转化为钻孔阵列
    def featureToDrillPatternOverwrite(self, target_layer:str, drill_size:float, pitch:float, drill_type:str='via', outline_only:str='no'):
        self.COM(f'sel_feat2drill,target_layer={target_layer},oper_mode=pattern,lyr_mode=overwrite,drill_type={drill_type},outline_only={outline_only},drill_size={drill_size},pitch={pitch},drill_size2=0,pitch2=0,min_rep_diff=0')
    #endregion
    # region 将线转化为钻孔阵列
    def featureToDrillByLineOverwrite(self, target_layer: str, drill_size: float, pitch: float, drill_type: str = 'via'):
        self.COM(f'sel_feat2drill,target_layer={target_layer},oper_mode=by_line,lyr_mode=overwrite,drill_type={drill_type},drill_size={drill_size},pitch={pitch}')
    # endregion
    #region 根据位置添加线
    def location_add_line(self, start_x_: float, start_y_: float, end_x_: float, end_y_: float, sym_name_: str, polarity_: str):
        self.COM('cur_atr_reset')
        self.COM("add_polyline_strt")
        self.COM(f"add_polyline_xy,x={start_x_},y={start_y_}")
        self.COM(f"add_polyline_xy,x={end_x_},y={end_y_}")
        self.COM(f"add_polyline_end,attributes=no,symbol={sym_name_},polarity={polarity_},bus_num_lines=1,bus_dist_by=pitch,bus_distance=0,bus_reference=left")
    #endregion
    #region 修改文字
    def text_change(self, x_size: str, y_size: str, w_factor: str, angle: str, fontname: str):
        self.COM(f"sel_change_txt,text=,x_size={x_size},x_space=0,y_size={y_size},w_factor={w_factor},polarity=positive,angle={angle},mirror=no,fontname={fontname}")
    #endregion
    # region 添加线
    def add_line(self, geometry:'Segment', symbol:str, polarity:str = 'positive',attributes:List[str] = None):
        if attributes is None: attributes = []
        self.current_attribute_set(attributes)
        self.COM(f"add_line,attributes={'yes' if attributes else 'no':s},xs={geometry.start_point.x},ys={geometry.start_point.y},xe={geometry.end_point.x},ye={geometry.end_point.y},symbol={symbol},polarity={polarity}")
        self.current_attribute_set()
    # endregion
    # region 添加shx字符
    def add_text_by_shx(self, geometry, text: str, x_size: float, y_size: float, width: float, font_name: str,
                        attributes: str = "", angle: float = 0, mirror: str = "no", polarity: str = "positive"):
        width_factor = 0
        if self.current_unit == "mm":
            width_factor = width / 304.8
        elif self.current_unit == "inch":
            width_factor = width * 25.4 / 304.8

        attributes_assist = "yes" if attributes else "no"

        # 保存原来的 stdout
        orignal = sys.__stdout__
        current = sys.stdout

        try:
            # 计算角度（转换为0-360度范围）
            calculated_angle = (360 - angle) % 360

            # 临时设置 gbk 编码
            sys.stdout = orignal

            # 构建命令字符串
            command = (f"add_text,mirror={mirror},bar_char_set=full_ascii,fontname={font_name},"
                       f"x={geometry.x},bar_type=UPC39,bar_height=0.178,y={geometry.y},text={text},"
                       f"bar_width=0.008,y_size={y_size / 1000},ver=1,x_size={x_size / 1000},"
                       f"angle={calculated_angle},bar_add_string_pos=top,bar_add_string=yes,"
                       f"w_factor={width_factor},bar_background=yes,polarity={polarity},"
                       f"type=string,attributes={attributes_assist}")

            self.COM(command)
        finally:
            # 恢复原来的 stdout
            sys.stdout = current
            # 确保重置属性设置
            self.current_attribute_set()
    # endregion
    # region 添加中英文混合字体
    def add_text_by_shx_for_mixed(self, geometry, text: str, x_size: float, y_size: float, width: float,
                                  ch_font_name: str = "hzfs.shx", en_font_name: str = "simplex.shx"):
        # 分析字符串，按中英文分组
        text_group = [""]
        for item in text:
            # 判断是否为中文字符
            is_chinese = ('\u4e00' <= item <= '\u9fff' or '\u3000' <= item <= '\u303f' or '\uff00' <= item <= '\uffef')
            if len(text_group[-1]) == 0:
                text_group[-1] += item
            else:
                first_char = text_group[-1][0]
                first_is_chinese = ('\u4e00' <= first_char <= '\u9fff' or '\u3000' <= first_char <= '\u303f' or '\uff00' <= first_char <= '\uffef')
                if is_chinese == first_is_chinese:
                    text_group[-1] += item
                else:
                    text_group.append("")
                    text_group[-1] += item
        # 添加字符
        point = geometry.copy()
        for i in range(len(text_group)):
            if text_group[i]:
                # 判断是否为中文字符组
                first_char = text_group[i][0]
                is_chinese_group = ('\u4e00' <= first_char <= '\u9fff' or '\u3000' <= first_char <= '\u303f' or '\uff00' <= first_char <= '\uffef')
                if is_chinese_group:
                    # 使用中文字体
                    self.add_text_by_shx(geometry=point, text=text_group[i], x_size=x_size, y_size=y_size, width=width,font_name=ch_font_name)
                    # 移动位置（中文字符宽度）
                    point.move(x=x_size / 1000 * len(text_group[i]),y=0)
                else:
                    # 使用英文字体
                    self.add_text_by_shx(geometry=point, text=text_group[i], x_size=x_size, y_size=y_size, width=width,font_name=en_font_name)
                    # 移动位置（英文字符宽度，乘以0.9系数）
                    point.move(x=x_size / 1000 * len(text_group[i]) * 0.9,y=0)
    # endregion
    # region 添加箭头
    def add_arrow_lines(self,point, length=1500, width=150, angle=0, have_header_line=True, polarity="positive",attributes:List[str]=None):
        """
        添加箭头线
        :param point: 起始点
        :param length: 箭头长度
        :param width: 线宽
        :param angle: 角度
        :param have_header_line: 是否包含头部线段
        :param polarity: 极性
        :param attributes: 属性
        """
        if attributes is None: attributes = []
        point_orig = point.copy()
        point_assist = point.copy()

        # 计算辅助点（考虑角度偏移）
        radian = math.radians(angle)
        point_assist.skewing(size=length / 1000, radian=radian)

        orig_segment = Segment(point_orig, point_assist)

        if have_header_line:
            # 创建带完整箭头的线段
            segment1 = orig_segment.copy()
            segment1.rotate(radian=math.pi / 2, position='start')  # 垂直向上

            segment2 = orig_segment.copy()
            segment2.rotate(radian=math.pi / 6, position='start')  # 30度角

            segment3 = orig_segment.copy()
            segment3.rotate(radian=-math.pi / 2, position='start')  # 垂直向下

            segment4 = orig_segment.copy()
            segment4.rotate(radian=-math.pi / 6, position='start')  # -30度角

            # 添加所有线段
            self.add_line(geometry=segment1, symbol=f"r{width}", polarity=polarity, attributes=attributes)
            self.add_line(geometry=segment2, symbol=f"r{width}", polarity=polarity, attributes=attributes)
            self.add_line(geometry=segment3, symbol=f"r{width}", polarity=polarity, attributes=attributes)
            self.add_line(geometry=segment4, symbol=f"r{width}", polarity=polarity, attributes=attributes)
            self.add_line(geometry=orig_segment, symbol=f"r{width}", polarity=polarity, attributes=attributes)
        else:
            # 创建简化箭头（只有两侧斜线）
            segment1 = orig_segment.copy()
            segment1.rotate(radian=math.pi / 6, position='start')  # 30度角

            segment2 = orig_segment.copy()
            segment2.rotate(radian=-math.pi / 6, position='start')  # -30度角

            self.add_line(geometry=segment1, symbol=f"r{width}", polarity=polarity, attributes=attributes)
            self.add_line(geometry=segment2, symbol=f"r{width}", polarity=polarity, attributes=attributes)
            self.add_line(geometry=orig_segment, symbol=f"r{width}", polarity=polarity, attributes=attributes)
    # endregion
    # region 添加定位mark
    def add_location_mark_single(self, anchor_point, text, line_length_um=1500, line_symbol="r100", text_x_skew_um=300,
                                 text_y_skew_um=300, x_size=500, y_size=700, font_name="simple", text_width=100,
                                 attributes:List[str]=None, create_symbol="", retain_atr=False):
        if attributes is None: attributes = []
        # 添加横线
        transverse_line_start_point = anchor_point.copy()
        transverse_line_start_point.move(x=-line_length_um / 2000,y=0)
        transverse_line_end_point = anchor_point.copy()
        transverse_line_end_point.move(x=line_length_um / 2000,y=0)
        transverse_segment = Segment(transverse_line_start_point, transverse_line_end_point)
        self.add_line(geometry=transverse_segment, symbol=line_symbol, attributes=attributes)

        # 添加竖线
        vertical_line_start_point = anchor_point.copy()
        vertical_line_start_point.move(x=0,y=-line_length_um / 2000)
        vertical_line_end_point = anchor_point.copy()
        vertical_line_end_point.move(x=0,y=line_length_um / 2000)
        vertical_segment = Segment(vertical_line_start_point, vertical_line_end_point)
        self.add_line(geometry=vertical_segment, symbol=line_symbol, attributes=attributes)

        # 添加字符
        text_point = anchor_point.copy()
        text_point.move(x=text_x_skew_um / 1000, y=text_y_skew_um / 1000)
        self.add_text(geometry=text_point, text=text, x_size=x_size, y_size=y_size, font_name=font_name,
                      width_factor=text_width/304.8, attributes=attributes)

        # 创建符号
        if create_symbol and attributes:
            self.setFilter(features_types=["line","text"], polarity=["positive"], attributes=attributes)
            self.select_all_features()
            self.setFilter()

            self.selected_features_create_symbol_by_point(symbol=create_symbol, datum_point=anchor_point, delete="yes")

            if retain_atr:
                self.add_pad(geometry=anchor_point, symbol=create_symbol, attributes=attributes)
            else:
                self.add_pad(geometry=anchor_point, symbol=create_symbol)
    # endregion
    # region 创建symbol，以点的形式
    def selected_features_create_symbol_by_point(self, symbol: str, datum_point, delete: str = "no",
                                                 fill_dx_mil: float = 0.1, fill_dy_mil: float = 0.1,
                                                 attach_atr: str = "no", retain_atr: str = "no"):
        # 单位转换
        if self.current_unit == "mm":
            fill_dx_mil *= 25.4
            fill_dy_mil *= 25.4
        # 发送COM命令
        self.COM(f"sel_create_sym,symbol={symbol},x_datum={datum_point.x},y_datum={datum_point.y},"
                 f"delete={delete},fill_dx={fill_dx_mil},fill_dy={fill_dy_mil},"
                 f"attach_atr={attach_atr},retain_atr={retain_atr}")
    # endregion
    #region 添加矩形线框(两点)
    def add_rect_line_by_two_point(self, start_point:'Point', end_point:'Point', symbol:str, polarity:str = 'positive', attributes: List[str] = None):
        if attributes is None: attributes = []
        self.current_attribute_set(attributes)
        self.COM(f'add_polyline_strt')
        self.COM(f'add_polyline_xy,x={str(start_point.x):s},y={str(start_point.y):s}')
        self.COM(f'add_polyline_xy,x={str(start_point.x):s},y={str(end_point.y):s}')
        self.COM(f'add_polyline_xy,x={str(end_point.x):s},y={str(end_point.y):s}')
        self.COM(f'add_polyline_xy,x={str(end_point.x):s},y={str(start_point.y):s}')
        self.COM(f'add_polyline_xy,x={str(start_point.x):s},y={str(start_point.y):s}')
        self.COM(f'add_polyline_end,attributes={"yes" if attributes else "no"},symbol={symbol},polarity={polarity},bus_num_lines=0,bus_dist_by=pitch,bus_distance=0,bus_reference=left')
        self.current_attribute_set()
    #endregion
    # region 添加矩形线框(一点)
    def add_rect_line_by_anchor_point(self, anchor_point:'Point', symbol:str, anchor_mode="center", x_size=0, y_size=0, polarity="positive", attributes:List[str]=None):
        """
        添加矩形线框
        :param anchor_point: 锚点
        :param anchor_mode: 锚点模式 - "center", "leftDown", "leftUp", "rightDown", "rightUp"
        :param x_size: X方向尺寸
        :param y_size: Y方向尺寸
        :param symbol: 符号
        :param polarity: 极性
        :param attributes: 属性
        """
        if attributes is None: attributes = []
        start_point = anchor_point.copy()
        end_point = anchor_point.copy()
        # 根据锚点模式计算起点和终点
        if anchor_mode == "center":
            start_point.move(-x_size / 2, -y_size / 2)
            end_point.move(x_size / 2, y_size / 2)
        elif anchor_mode == "leftDown":
            end_point.move(x_size, y_size)
        elif anchor_mode == "leftUp":
            end_point.move(x_size, -y_size)
        elif anchor_mode == "rightDown":
            end_point.move(-x_size, y_size)
        elif anchor_mode == "rightUp":
            end_point.move(-x_size, -y_size)
        else:
            raise ValueError("add_line_for_rectangle()参数：anchor_mode 错误")
        # 添加四条边线
        self.add_rect_line_by_two_point(start_point=start_point, end_point=end_point, symbol=symbol,polarity=polarity,attributes=attributes)
    # endregion
    #region 延伸线,槽
    def extend_slots(self, size:float):
        self.COM(f"sel_extend_slots,mode=ext_by,size={size},from=center")
    #endregion
    #region 裁切物体,以profile为准
    def clip_area_by_affect_profile_for_all(self, inout:str, margin:float, contour_cut:str = 'no'):
        self.COM("clip_area_strt")
        self.COM(rf"clip_area_end,layers_mode=affected_layers,layer=,area=profile,area_type=rectangle,inout={inout},contour_cut={contour_cut},margin={margin},feat_types=line\;pad\;surface\;arc\;text")
    #endregion
    #region 表面化和调整大小
    def cont_resize(self, island_size:float, hole_size:float):
        self.COM(f"sel_cont_resize,accuracy=0,break_to_islands=no,island_size={island_size},hole_size={hole_size},drill_filter=no,corner_ctl=no")
    #endregion
    #region 铜皮变线
    def surf2outline(self, width:float):
        self.COM(f"sel_surf2outline,width={width}")
    #endregion
    #region 选中铜皮面积
    def adv_filter_set(self, min_area:float, max_area:float):
        self.COM(f"adv_filter_set,filter_name=popup,update_popup=yes,srf_area=yes,min_area=0,max_area=0")
        self.COM(f"adv_filter_set,filter_name=popup,update_popup=yes,srf_area=yes,min_area={min_area},max_area={max_area}")
        self.COM(f"filter_area_strt")
        self.COM(f"filter_area_end,layer=,filter_name=popup,operation=select,area_type=none,inside_area=no,intersect_area=no")
    #endregion
    #region 选中#序号,按序号选中
    def adv_filter_set_indexes(self, indexes:float):
        self.COM(f"filter_reset,filter_name=popup")
        self.COM(f"adv_filter_set,filter_name=popup,update_popup=yes,indexes={indexes}")
        self.COM(f"filter_area_strt")
        self.COM(f"filter_area_end,layer=,filter_name=popup,operation=select,area_type=none,inside_area=no,intersect_area=no")
    #endregion
    #region 阵列复制层
    def sel_copy_repeat(self, nx:float,ny:float,dx:float,dy:float,ref_layer=''):
        self.COM(f"sel_copy_repeat,nx={nx},ny={ny},dx={dx},dy={dy},ref_layer={ref_layer}")
    #endregion
    #region 鼠标框选区域
    def filter_area_xy(self, begin_x:float, begin_y:float ,end_x:float, end_y:float):
        self.COM("filter_area_strt")  # 取消选择
        self.COM(f"filter_area_xy,x={begin_x},y={begin_y}")  # x开始点和y开始点
        self.COM(f"filter_area_xy,x={end_x},y={end_y}")  # x结束点和y结束点
        self.COM("filter_area_end,layer=,filter_name=popup,operation=select,area_type=rectangle,inside_area=yes,intersect_area=no")  # 框选完成
    #endregion
    #region 弧变pad
    def arc_to_pad(self, symbol:str, x_datum:float ,y_datum:float):
        self.COM(f"sel_substitute,mode=substitute,symbol={symbol},tol=25.4,x_datum={x_datum},y_datum={y_datum},dcode=0")
    #endregion
    #region xy偏移量
    def skewing(self, angle:float, x_scale:float, y_scale:float, x_offset:float, y_offset:float):
        self.COM(f"sel_transform,mode=anchor,oper=,duplicate=no,x_anchor=0,y_anchor=0,angle={angle},x_scale={x_scale},y_scale={y_scale},x_offset={x_offset},y_offset={y_offset}")
    #endregion
    #region xy镜像
    def mirror(self, oper:str, x_anchor:float,y_anchor:float,angle:float,x_scale:float, y_scale:float, x_offset:float, y_offset:float):
        self.COM(f"sel_transform,mode=anchor,oper={oper},duplicate=no,x_anchor={x_anchor},y_anchor={y_anchor},angle={angle},x_scale={x_scale},y_scale={y_scale},x_offset={x_offset},y_offset={y_offset}")
    #endregion
    #region 筛选属性带文本
    def sizer_device(self, attribute:str, device:str):
        self.COM(f"filter_atr_set,filter_name=popup,condition=yes,attribute={attribute},text={device}")
        self.COM("filter_area_end,layer=,filter_name=popup,operation=select,area_type=none,inside_area=no,intersect_area=no")#点击确认选中
        self.COM("filter_reset,filter_name=popup")#关闭筛选器
    #endregion
    #region sr填充通过影响层
    def sr_fill_by_affect(self, polarity='positive', step_margin_x=0, step_margin_y=0, step_max_dist_x=2540, step_max_dist_y=2540, sr_margin_x=0, sr_margin_y=0, sr_max_dist_x=0, sr_max_dist_y=0):
        self.COM(f"sr_fill,polarity={polarity},step_margin_x={step_margin_x},step_margin_y={step_margin_y},step_max_dist_x={step_max_dist_x},step_max_dist_y={step_max_dist_y},sr_margin_x={sr_margin_x},sr_margin_y={sr_margin_y},sr_max_dist_x={sr_max_dist_x},"
                 f"sr_max_dist_y={sr_max_dist_y},nest_sr=yes,stop_at_steps=,consider_feat=no,consider_drill=no,consider_rout=no,dest=affected_layers,attributes=no")
    #endregion
    #region 更改层名
    def layer_rename(self,name, newName):
        self.COM(f'rename_layer,name={name},new_name={newName}')
    #endregion
    #region 将最上层的sr step内容提取到当前step
    def reduceNestingByOneHighest(self):
        self.COM(f"sredit_reduce_nesting,mode=one_highest")
    #endregion
    # region 将除最下层的sr step内容提取到当前step
    def reduceNestingByExceptLowest(self):
        self.COM(f"sredit_reduce_nesting,mode=except_lowest")
    # endregion
    #region 分解铜皮
    def selDecompose(self, overlap:str='yes'):
        self.COM(f"sel_decompose,overlap={overlap}")
    #endregion
    #region 获取铜面积
    def getCopperArea(self, topLayer:str, botLayer:str, drlList:List[str]=None, thickness:float=0):
        if drlList is None: drlList = []
        drlListStr = r'r\;'.join(drlList)
        self.COM(f"copper_area,layer1={topLayer},layer2={botLayer},out_file={Genesis.tmp_file},drills=yes,consider_rout=no,ignore_pth_no_pad=no,drills_source=matrix,drills_list={drlListStr},thickness={thickness},resolution_value=25.4,x_boxes=3,y_boxes=3,area=no,dist_map=yes,out_layer=both")
        comans = self.COMANS
        with open(Genesis.tmp_file, 'r', encoding='utf-8', errors='replace') as file:
            text = file.read()
        os.unlink(Genesis.tmp_file)
        return _parse_area_report(text, comans, 'copper', bool(topLayer), bool(botLayer))
    #endregion
    #region 获取暴露的铜面积
    def getExposedCopperArea(self, topLayer:str, botLayer:str, topMask:str, botMask:str, drlList:List[str]=None, thickness:float=0, mask_mode:str='or'):
        if drlList is None: drlList = []
        drlListStr = r'r\;'.join(drlList)
        self.COM(f"exposed_area,layer1={topLayer},mask1={topMask},layer2={botLayer},mask2={botMask},mask_mode={mask_mode},out_file={Genesis.tmp_file},drills=yes,consider_rout=no,ignore_pth_no_pad=no,drills_source=matrix,drills_list={drlListStr},thickness={thickness},resolution_value=25.4,x_boxes=3,y_boxes=3,area=no,dist_map=yes,out_layer=both")
        comans = self.COMANS
        with open(Genesis.tmp_file, 'r', encoding='utf-8', errors='replace') as file:
            text = file.read()
        os.unlink(Genesis.tmp_file)
        return _parse_area_report(text, comans, 'exposed', bool(topLayer), bool(botLayer))
    #endregion
    # region 判断NcrSet是否已经存在
    def isNcrSetExists(self, layer: str, ncSetName: str, jobName: str='',stepName: str=''):
        info_assist = self.DICT_INFO(args=f'-t ncrset -e {jobName}/{stepName}/{layer}/{ncSetName} -d EXISTS')
        return info_assist["gEXISTS"] == "yes"
    # endregion
    # region 删除NcrSet
    def deleteNcrSetExists(self, layer: str, ncSetName: str, jobName: str='',stepName: str=''):
        if self.isNcrSetExists(layer, ncSetName, jobName, stepName):
            self.COM(f"ncrset_cur, job={jobName}, step={stepName},layer={layer},ncset=")
            self.COM(f"ncrset_delete,name={ncSetName}")
    # endregion
    #region 修改sr涨缩(mode=center/datum)
    def srTableScale(self, anchor_point:'Point', x_scale:float=1, y_scale:float=1, mode:str='center'):
        self.COM(f'sr_tab_scaling,x_anchor={anchor_point.x},y_anchor={anchor_point.y},x_scale={x_scale},y_scale={y_scale},scale_on={mode}')
    #endregion
    # region 锣带打实变线
    def compensateLayer(self, sourceLayerName:str, destLayerName:str, destLayerType:str):
        self.COM(f"compensate_layer,source_layer={sourceLayerName},dest_layer={destLayerName},dest_layer_type={destLayerType}")
    # endregion
    # region 铜皮分离
    def sel_break_isl_hole(self, islands_layer:str='isl_lyr',holes_layer:str='hole_lyr'):
        self.COM(f"sel_break_isl_hole,islands_layer={islands_layer},holes_layer={holes_layer}")
    # endregion
class Layer:
    """layer类"""
    #region 初始化
    def __init__(self, root: Root, job: Job, step: Step, name: str):
        self.root: Root = root
        self.job: Job = job
        self.step: Step = step
        self.name: str = name
    #endregion
    #region 属性
    @property
    def attributes(self) -> Dict[str, str]:
        info_assist = self.step.DICT_INFO(args='-t layer -e %s/%s/%s -d ATTR' % (self.job.name, self.step.name, self.name))
        _attributes = {}
        for i in range(len(info_assist['gATTRname'])):
            _attributes[info_assist['gATTRname'][i]] = info_assist['gATTRval'][i]
        return _attributes
    #endregion
    #region 基础属性
    @property
    def base_type(self) -> str:
        info_assist = self.step.DICT_INFO(args='-t layer -e %s/%s/%s -d BASE_TYPE' % (self.job.name, self.step.name, self.name))
        return info_assist['gBASE_TYPE']
    #endregion
    #region context
    @property
    def context(self) -> str:
        info_assist = self.step.DICT_INFO(args='-t layer -e %s/%s/%s -d CONTEXT' % (self.job.name, self.step.name, self.name))
        return info_assist['gCONTEXT']
    #endregion
    #region 极性
    @property
    def polarity(self) -> str:
        info_assist = self.step.DICT_INFO(args='-t layer -e %s/%s/%s -d POLARITY' % (self.job.name, self.step.name, self.name))
        return info_assist['gPOLARITY']
    #endregion
    #region 类型
    @property
    def type(self) -> str:
        info_assist = self.step.DICT_INFO(args='-t layer -e %s/%s/%s -d TYPE' % (self.job.name, self.step.name, self.name))
        return info_assist['gTYPE']
    #endregion
    #region 行号
    @property
    def row(self) -> int:
        info_assist = self.step.DICT_INFO(args='-t layer -e %s/%s/%s -d ROW' % (self.job.name, self.step.name, self.name))
        return int(info_assist['gROW'])
    #endregion
    #region 面次
    @property
    def side(self) -> str:
        info_assist = self.step.DICT_INFO(args='-t layer -e %s/%s/%s -d SIDE' % (self.job.name, self.step.name, self.name))
        return info_assist['gSIDE']
    #endregion
    #region 范围
    @property
    def limits(self) -> 'LayerLimits':
        """范围"""
        info_assist = self.step.DICT_INFO(args='-t layer -e %s/%s/%s -d LIMITS' % (self.job.name, self.step.name, self.name))
        _limits = LayerLimits()
        origin_assist = self.step.origin
        _limits.x_min = float(info_assist['gLIMITSxmin']) - origin_assist.x
        _limits.y_min = float(info_assist['gLIMITSymin']) - origin_assist.y
        _limits.x_max = float(info_assist['gLIMITSxmax']) - origin_assist.x
        _limits.y_max = float(info_assist['gLIMITSymax']) - origin_assist.y
        _limits.x_center = float(info_assist['gLIMITSxcenter']) - origin_assist.x
        _limits.y_center = float(info_assist['gLIMITSycenter']) - origin_assist.y
        _limits.x_size = _limits.x_max - _limits.x_min
        _limits.y_size = _limits.y_max - _limits.y_min
        return _limits
    #endregion
    # region 选中物件的范围
    @property
    def selected_limits(self) -> 'LayerLimits':
        """范围"""
        info_assist = self.step.DICT_INFO(args='-t layer -e %s/%s/%s -d LIMITS -o select' % (self.job.name, self.step.name, self.name))
        _limits = LayerLimits()
        origin_assist = self.step.origin
        _limits.x_min = float(info_assist['gLIMITSxmin']) - origin_assist.x
        _limits.y_min = float(info_assist['gLIMITSymin']) - origin_assist.y
        _limits.x_max = float(info_assist['gLIMITSxmax']) - origin_assist.x
        _limits.y_max = float(info_assist['gLIMITSymax']) - origin_assist.y
        _limits.x_center = float(info_assist['gLIMITSxcenter']) - origin_assist.x
        _limits.y_center = float(info_assist['gLIMITSycenter']) - origin_assist.y
        _limits.x_size = _limits.x_max - _limits.x_min
        _limits.y_size = _limits.y_max - _limits.y_min
        return _limits
    # endregion
    #region 物件统计
    @property
    def feature_hist(self) -> 'LayerFeatureHist':
        """feature统计"""
        info_assist = self.step.DICT_INFO(args='-t layer -e %s/%s/%s -d FEAT_HIST' % (self.job.name, self.step.name, self.name))
        _feature_hist = LayerFeatureHist()
        _feature_hist.line = int(info_assist['gFEAT_HISTline'])
        _feature_hist.pad = int(info_assist['gFEAT_HISTpad'])
        _feature_hist.surface = int(info_assist['gFEAT_HISTsurf'])
        _feature_hist.arc = int(info_assist['gFEAT_HISTarc'])
        _feature_hist.text = int(info_assist['gFEAT_HISTtext'])
        _feature_hist.total = int(info_assist['gFEAT_HISTtotal'])
        return _feature_hist
    #endregion
    #region 物件分析函数
    def parse_feature_info(self, info_list:List[str]) -> 'LayerFeatureObject':
        """分析feature"""
        feature_object = LayerFeatureObject()
        origin_assist = self.step.origin
        for line in info_list:
            line = line.strip()
            if re.match(r'^#[0-9]+\s+#L', line):
                feature_object.lines.append(Line(origin=origin_assist, line=line))
            elif re.match(r'^#[0-9]+\s+#A', line):
                feature_object.arcs.append(Arc(origin=origin_assist, line=line))
            elif re.match(r'^#[0-9]+\s+#P', line):
                feature_object.pads.append(Pad(origin=origin_assist, line=line))
            elif re.match(r'^#[0-9]+\s+#S', line):
                feature_object.surfaces.append(Surface(origin=origin_assist, line=line))
            elif re.match(r'^#[0-9]+\s+#T', line):
                feature_object.texts.append(Text(origin=origin_assist, line=line))
            elif re.match(r'^#[0-9]+\s+B', line):
                feature_object.bars.append(Barcode(origin=origin_assist, line=line))
        return feature_object
    #endregion
    #region 物件
    @property
    def features(self) -> 'LayerFeatureObject':
        """所有物件信息"""
        return self.parse_feature_info(info_list=self.step.INFO(args='-t layer -e %s/%s/%s -d FEATURES -o feat_index' % (self.job.name, self.step.name, self.name)))
    #endregion
    #region 已选择的物件
    @property
    def selected_features(self) -> 'LayerFeatureObject':
        """选中的物件信息"""
        return self.parse_feature_info(info_list=self.step.INFO(args='-t layer -e %s/%s/%s -d FEATURES -o feat_index+select' % (self.job.name, self.step.name, self.name)))
    #endregion
    #region 包含sr的物件
    @property
    def sr_features(self) -> 'LayerFeatureObject':
        """所有物件信息"""
        return self.parse_feature_info(info_list=self.step.INFO(args='-t layer -e %s/%s/%s -d FEATURES -o feat_index+break_sr' % (self.job.name, self.step.name, self.name)))
    #endregion
    #region 工具数
    @property
    def tool_row_number(self) -> int:
        """钻孔表行数"""
        info_assist = self.step.DICT_INFO(args='-t layer -e %s/%s/%s -d NUM_TOOL' % (self.job.name, self.step.name, self.name))
        return int(info_assist['gNUM_TOOL'])
    #endregion
    #region 工具表
    @property
    def tools(self) -> List['LayerTool']:
        """钻孔表"""
        info_assist = self.step.DICT_INFO('-t layer -e %s/%s/%s -d TOOL' % (self.job.name, self.step.name, self.name))
        _tools = []
        for i in range(len(info_assist['gTOOLnum'])):
            assist = LayerTool()
            assist.number = int(info_assist['gTOOLnum'][i])
            assist.count = int(info_assist['gTOOLcount'][i])
            assist.shape = info_assist['gTOOLshape'][i]
            assist.type = info_assist['gTOOLtype'][i]
            assist.type2 = info_assist['gTOOLtype2'][i]
            assist.min_tol = float(info_assist['gTOOLmin_tol'][i])
            assist.max_tol = float(info_assist['gTOOLmax_tol'][i])
            assist.finish_size = float(info_assist['gTOOLfinish_size'][i])
            assist.drill_size = float(info_assist['gTOOLdrill_size'][i])
            assist.bit = info_assist['gTOOLbit'][i]
            assist.slot_length = float(info_assist['gTOOLslot_len'][i])
            assist.user_des = info_assist['gTOOLuser_des'][i]
            _tools.append(assist)
        return _tools
    #endregion
    #region 包含sr的工具表
    @property
    def srTools(self) -> List['LayerTool']:
        """钻孔表"""
        info_assist = self.step.DICT_INFO('-t layer -e %s/%s/%s -d TOOL -o break_sr' % (self.job.name, self.step.name, self.name))
        _tools = []
        for i in range(len(info_assist['gTOOLnum'])):
            assist = LayerTool()
            assist.number = i + 1
            assist.count = int(info_assist['gTOOLcount'][i])
            assist.shape = info_assist['gTOOLshape'][i]
            assist.type = info_assist['gTOOLtype'][i]
            assist.type2 = info_assist['gTOOLtype2'][i]
            assist.min_tol = float(info_assist['gTOOLmin_tol'][i])
            assist.max_tol = float(info_assist['gTOOLmax_tol'][i])
            assist.finish_size = float(info_assist['gTOOLfinish_size'][i])
            assist.drill_size = float(info_assist['gTOOLdrill_size'][i])
            assist.bit = info_assist['gTOOLbit'][i]
            assist.slot_length = float(info_assist['gTOOLslot_len'][i])
            assist.user_des = info_assist['gTOOLuser_des'][i]
            _tools.append(assist)
        return _tools
    #endregion
    #region 工具user
    @property
    def tool_user(self) -> str:
        """工具使用者"""
        info_assist = self.step.DICT_INFO('-t layer -e %s/%s/%s -d TOOL_USER' % (self.job.name, self.step.name, self.name))
        return info_assist['gTOOL_USER']
    #endregion
    #region symbol统计
    @property
    def symbol_hist(self) -> List['LayerSymbolHist']:
        """symbol统计"""
        info_assist = self.step.DICT_INFO('-t layer -e %s/%s/%s -d SYMS_HIST' % (self.job.name, self.step.name, self.name))
        _symbol_hist = []
        for i in range(len(info_assist['gSYMS_HISTsymbol'])):
            assist = LayerSymbolHist()
            assist.symbol = info_assist['gSYMS_HISTsymbol'][i]
            assist.line = int(info_assist['gSYMS_HISTline'][i])
            assist.pad = int(info_assist['gSYMS_HISTpad'][i])
            assist.arc = int(info_assist['gSYMS_HISTarc'][i])
            _symbol_hist.append(assist)
        return _symbol_hist
    #endregion
    #region ncset
    @property
    def ncsets(self) -> Dict[str, 'Ncset']:
        info_assist = self.step.DICT_INFO(f'-t layer -e {self.job.name}/{self.step.name}/{self.name} -d NCSETS_LIST')
        _ncsets = {}
        for i in info_assist['gNCSETS_LIST']:
            _ncsets[i] = Ncset(self.root, self.job, self.step, self, i)
        return _ncsets
    #endregion
    #region ncrset
    @property
    def ncrsets(self) -> Dict[str, 'Ncrset']:
        info_assist = self.step.DICT_INFO(f'-t layer -e {self.job.name}/{self.step.name}/{self.name} -d NCRSETS_LIST')
        _ncrsets = {}
        for i in info_assist['gNCRSETS_LIST']:
            _ncrsets[i] = Ncrset(self.root, self.job, self.step, self, i)
        return _ncrsets
    #endregion
    #region 钻带起点
    @property
    def drill_start(self) -> str:
        info_assist = self.step.DICT_INFO(args='-t layer -e %s/%s/%s -d DRL_START' % (self.job.name, self.step.name, self.name))
        return info_assist['gDRL_START']
    #endregion
    # region 钻带终点
    @property
    def drill_end(self) -> str:
        info_assist = self.step.DICT_INFO(args='-t layer -e %s/%s/%s -d DRL_END' % (self.job.name, self.step.name, self.name))
        return info_assist['gDRL_END']
    # endregion
    # region 获取给定的层是否为空
    @property
    def isLayerEmpty(self):
        infodic = self.step.DICT_INFO(args='-t layer -e %s/%s/%s -d FEAT_HIST -p total,units=mm' % (self.job.name, self.step.name, self.name))
        total = infodic['gFEAT_HISTtotal']
        if total == "0":
            return "yes"
        else:
            return "no"
    # endregion
    """⬇⬇⬇⬇⬇⬇⬇⬇⬇⬇⬇⬇⬇⬇⬇以下为方法⬇⬇⬇⬇⬇⬇⬇⬇⬇⬇⬇⬇⬇⬇⬇"""
    #region ncset是否存在
    def is_ncset_exist(self, ncset:str):
        if ncset in self.ncsets:
            return True
        else:
            return False
    #endregion
    #region ncrset是否存在
    def is_ncrset_exist(self, ncrset:str):
        if ncrset in self.ncrsets:
            return True
        else:
            return False
    #endregion
    #region 删除ncset
    def delete_ncset(self, ncset:str):
        self.step.COM(f"ncset_cur,job={self.job.name},step={self.step.name},layer={self.name},ncset=")
        self.step.COM(f"ncset_delete,name={ncset}")
    #endregion
    #region 删除ncrset
    def delete_ncrset(self, ncrset:str):
        self.step.COM(f"ncrset_cur,job={self.job.name},step={self.step.name},layer={self.name},ncset=")
        self.step.COM(f"ncrset_delete,name={ncrset}")
    #endregion
    #region 输出工具
    def output_tools(self, name:str, dir:str, machine:str, ncset:str, xScale:float, yScale:float, yOff:float, xOff:float, mirror:str, angle:int, xScaleo:float, yScaleo:float, xorigin:float=0, yorigin:float=0):
        if self.is_ncset_exist(ncset):
            self.delete_ncset(ncset)
        self.step.COM(f"ncset_cur,job={self.job.name},step={self.step.name},layer={self.name},ncset={ncset}")
        self.step.COM(f"ncd_set_machine,thickness=0,machine={machine}")
        self.step.COM(f"ncset_units,units=mm")
        self.step.COM(f"ncd_register,xscale={xScale},yscale={yScale},yoff={yOff},xoff={xOff},mirror={mirror},angle={str((360 - angle) % 360)},xscale_o={str(xScaleo)},yscale_o={str(yScaleo)},xorigin={xorigin},yorigin={yorigin},version=1")
        self.step.COM("ncd_cre_drill")
        self.step.COM(f"ncd_ncf_export,stage=1,name={name},dir={dir},split=1")
    #endregion
    #region 当前钻带是否钻穿指定层
    def isCrossLayer(self, layerName:str) -> bool :
        ret = False
        drillStart = self.drill_start
        drillEnd = self.drill_end
        if drillStart and drillEnd:
            layers = list(self.step.layers.keys())
            try:
                if layers.index(drillStart) <= layers.index(layerName) <= layers.index(drillEnd):
                    ret = True
                else:
                    ret = False
            except:
                ret = False
        else:
            ret = False
        return ret
    #endregion
    #region 当前层是否为线路层
    @property
    def isSignal(self):
        if self.type in ['signal', 'power_ground'] and self.context == 'board' and re.search(r'^(gtl|gbl|l[0-9]+|s[0-9]+)', self.name):
            return True
        else:
            return False
    #endregion
    #region 当前是线路的正片
    @property
    def isPositiveSignal(self):
        if self.isSignal and self.type in ['signal'] and self.polarity == 'positive':
            return True
        else:
            return False
    #endregion
    #region 输出锣带
    def output_rout(self, name:str, dir:str, sr_line:List[int], machine:str, ncrset:str, xScale:float=1, yScale:float=1, yOff:float=0, xOff:float=0, mirror:str='no', angle:int=0, xScaleo:float=0, yScaleo:float=0, xorigin:float=0, yorigin:float=0):
        if self.is_ncrset_exist(ncrset):
            self.delete_ncrset(ncrset)
        self.step.COM(f"ncrset_cur,job={self.job.name},step={self.step.name},layer={self.name},ncset={ncrset}")
        self.step.COM(f"ncr_set_machine,thickness=0,machine={machine}")
        self.step.COM(f"ncrset_units,units=mm")
        self.step.COM(f"ncr_set_params,format=excellon2,zeroes=trailing,units=mm,tool_units=mm,nf1=3,nf2=3,decimal=no,modal_coords=yes,single_sr=no,sr_zero_set=no,repetitions=sr,drill_layer=rt2drl,sr_zero_drill_layer=drill,break_sr=no,"
                      f"ccw=no,short_lines=none,press_down=no,last_z_up=17,max_arc_ang=180,sep_lyrs=no,allow_no_chain_f=no,no_chain_as_slot=no,keep_table_order=no")
        self.step.COM(f"ncr_register,angle={str((360 - angle) % 360)},mirror={mirror},xoff={xOff},yoff={yOff},version=1,xorigin={xorigin},yorigin={yorigin},xscale={xScale},yscale={yScale},xscale_o={str(xScaleo)},yscale_o={str(yScaleo)}")
        for i in sr_line:
            self.step.COM(f"ncr_order,sr_line={i},sr_nx=1,sr_ny=1,serial=999,optional=no,mode=one")
            self.step.COM(f"ncr_order,sr_line={i},sr_nx=1,sr_ny=1,serial=999,optional=no,mode=lrbt,snake=no,scope=full")
        self.step.COM("ncr_order,sr_line=,sr_nx=,sr_ny=,serial=1,optional=no,mode=one")
        self.step.COM("ncr_order,sr_line=,sr_nx=,sr_ny=,serial=1,optional=no,mode=lrbt,snake=no,scope=full")
        self.step.COM("ncr_cre_rout")
        self.step.COM(f"ncr_ncf_export,dir={dir},name={name}")
    #endregion
class Ncset:
    #region 初始化
    def __init__(self, root:Root, job:Job, step:Step, layer:Layer, name:str):
        self.root:Root = root
        self.job:Job = job
        self.step:Step = step
        self.layer:Layer = layer
        self.name:str = name
    #endregion
    #region NcsetFormat
    @property
    def format(self) -> 'NcsetFormat':
        info_assist = self.step.DICT_INFO(args=f'-t ncset -e {self.job.name}/{self.step.name}/{self.layer.name}/{self.name} -d FORMAT')
        _format = NcsetFormat()
        _format.name = info_assist['gFORMATname']
        _format.zeroes = info_assist['gFORMATzeroes']
        _format.units = info_assist['gFORMATunits']
        _format.tool_unit = info_assist['gFORMATtool_unit']
        _format.nf1 = info_assist['gFORMATnf1']
        _format.nf2 = info_assist['gFORMATnf2']
        _format.decimal = info_assist['gFORMATdecimal']
        _format.incr = info_assist['gFORMATincr']
        _format.rep = info_assist['gFORMATrep']
        return _format
    #endregion
    #region machine
    @property
    def machine(self) -> str:
        info_assist = self.step.DICT_INFO(args=f'-t ncset -e {self.job.name}/{self.step.name}/{self.layer.name}/{self.name} -d MACHINE')
        return info_assist['gMACHINE']
    #endregion
    #region num_splits
    @property
    def num_splits(self) -> str:
        info_assist = self.step.DICT_INFO(args=f'-t ncset -e {self.job.name}/{self.step.name}/{self.layer.name}/{self.name} -d NUM_SPLITS')
        return info_assist['gNUM_SPLITS']
    #endregion
    #region num_stages
    @property
    def num_stages(self) -> str:
        info_assist = self.step.DICT_INFO(args=f'-t ncset -e {self.job.name}/{self.step.name}/{self.layer.name}/{self.name} -d NUM_STAGES')
        return info_assist['gNUM_STAGES']
    #endregion
    #region reg
    @property
    def reg(self) -> 'NcsetReg':
        info_assist = self.step.DICT_INFO(args=f'-t ncset -e {self.job.name}/{self.step.name}/{self.layer.name}/{self.name} -d REG')
        _reg = NcsetReg()
        _reg.xoff = info_assist['gREGxoff']
        _reg.yoff = info_assist['gREGyoff']
        _reg.mirror = info_assist['gREGmirror']
        _reg.angle = info_assist['gREGangle']
        _reg.xscale = info_assist['gREGxscale']
        _reg.yscale = info_assist['gREGyscale']
        _reg.scale_x_orig = info_assist['gREGscale_x_orig']
        _reg.scale_y_orig = info_assist['gREGscale_y_orig']
        _reg.xorigin = info_assist['gREGxorigin']
        _reg.yorigin = info_assist['gREGyorigin']
        _reg.version = info_assist['gREGversion']
        return _reg
    #endregion
class Ncrset:
    #region 初始化
    def __init__(self, root:Root, job:Job, step:Step, layer:Layer, name:str):
        self.root:Root = root
        self.job:Job = job
        self.step:Step = step
        self.layer:Layer = layer
        self.name:str = name
    #endregion
    #region NcrsetFormat
    @property
    def format(self) -> 'NcrsetFormat':
        info_assist = self.step.DICT_INFO(args=f'-t ncrset -e {self.job.name}/{self.step.name}/{self.layer.name}/{self.name} -d FORMAT')
        _format = NcrsetFormat()
        _format.name = info_assist['gFORMATname']
        _format.zeroes = info_assist['gFORMATzeroes']
        _format.units = info_assist['gFORMATunits']
        _format.tool_unit = info_assist['gFORMATtool_unit']
        _format.nf1 = info_assist['gFORMATnf1']
        _format.nf2 = info_assist['gFORMATnf2']
        _format.decimal = info_assist['gFORMATdecimal']
        return _format
    #endregion
    #region machine
    @property
    def machine(self) -> str:
        info_assist = self.step.DICT_INFO(args=f'-t ncrset -e {self.job.name}/{self.step.name}/{self.layer.name}/{self.name} -d MACHINE')
        return info_assist['gMACHINE']
    #endregion
    #region reg
    @property
    def reg(self) -> 'NcrsetReg':
        info_assist = self.step.DICT_INFO(args=f'-t ncrset -e {self.job.name}/{self.step.name}/{self.layer.name}/{self.name} -d REG')
        _reg = NcrsetReg()
        _reg.xoff = info_assist['gREGxoff']
        _reg.yoff = info_assist['gREGyoff']
        _reg.mirror = info_assist['gREGmirror']
        _reg.angle = info_assist['gREGangle']
        _reg.xscale = info_assist['gREGxscale']
        _reg.yscale = info_assist['gREGyscale']
        _reg.scale_x_orig = info_assist['gREGscale_x_orig']
        _reg.scale_y_orig = info_assist['gREGscale_y_orig']
        _reg.xorigin = info_assist['gREGxorigin']
        _reg.yorigin = info_assist['gREGyorigin']
        _reg.version = info_assist['gREGversion']
        return _reg
    #endregion
class Point:
    """点"""
    #region 初始化
    def __init__(self, x: float, y: float):
        self.x: float = x
        self.y: float = y
    #endregion
    #region 元组
    @property
    def tuple(self) -> Tuple[float, float]:
        return (self.x, self.y)
    #endregion
    #region 复制
    def copy(self):
        return copy.deepcopy(self)
    #endregion
    #region 设置数
    def set(self, x: float, y: float):
        self.x = x
        self.y = y
    #endregion
    #region 改变数值
    def move(self, x: float, y: float):
        self.x += x
        self.y += y
    #endregion
    #region 偏移
    def skewing(self, size: float, radian: float):
        self.move(x=size * math.cos(radian), y=size * math.sin(radian))
    #endregion
    #region x,y对调
    def invert(self):
        self.x, self.y = self.y, self.x
    #endregion
    #region 两点间距
    @staticmethod
    def get_two_point_distance(point1, point2) -> float:
        return math.hypot(point2.x - point1.x, point2.y - point1.y)
    #endregion
    #region 两点相同
    @staticmethod
    def is_two_point_equal(point1, point2):
        return point1.tuple == point2.tuple
    #endregion
class Segment:
    """线段"""
    #region 初始化
    def __init__(self, start_point: Point, end_point: Point):
        self.start_point: Point = start_point
        self.end_point: Point = end_point
    #endregion
    #region 长度
    @property
    def length(self) -> float:
        return math.hypot(self.end_point.x - self.start_point.x, self.end_point.y - self.start_point.y)
    #endregion
    #region 斜率 弧度
    @property
    def radian(self) -> float:
        return math.atan2(self.end_point.y - self.start_point.y, self.end_point.x - self.start_point.x)
    #endregion
    #region 角度
    @property
    def angle(self) -> float:
        return math.degrees(self.radian)
    #endregion
    #region 单位向量
    @property
    def unit_vector(self) -> Tuple[float, float]:
        return (math.cos(self.radian), math.sin(self.radian))
    #endregion
    #region 元组
    @property
    def tuple(self) -> Tuple[Tuple[float, float], Tuple[float, float]]:
        return self.start_point.tuple, self.end_point.tuple
    #endregion
    #region 范围
    @property
    def limits(self) -> Dict[str, float]:
        _limits = {}
        _limits['x_min'] = min([self.start_point.x, self.end_point.x])
        _limits['y_min'] = min([self.start_point.y, self.end_point.y])
        _limits['x_max'] = max([self.start_point.x, self.end_point.x])
        _limits['y_max'] = max([self.start_point.y, self.end_point.y])
        return _limits
    #endregion
    #region 中心点
    @property
    def center_point(self) -> Point:
        return Point(x=(self.start_point.x + self.end_point.x) / 2, y=(self.start_point.y + self.end_point.y) / 2)
    #endregion
    #region 首尾翻转
    def invert(self):
        self.start_point, self.end_point = self.end_point, self.start_point
    #endregion
    #region 设置数值
    def set(self, start_point, end_point):
        self.start_point = start_point
        self.end_point = end_point
    #endregion
    #region 数值改变
    def change(self, start_point_x: float, start_point_y: float, end_point_x: float, end_point_y: float):
        self.start_point.move(x=start_point_x, y=start_point_y)
        self.end_point.move(x=end_point_x, y=end_point_y)
    #endregion
    #region 移动
    def move(self, x: float, y: float):
        self.start_point.move(x=x, y=y)
        self.end_point.move(x=x, y=y)
    #endregion
    #region 改变线段的长度
    def change_segment_length(self, size: float, position: str = 'start'):
        """
        @param size: 改变的尺寸<float>
        @param position: 参考点<str>/start:起点，end:末尾
        @return:
        """
        if position == 'start':
            self.end_point.set(x=self.end_point.x + size * self.unit_vector[0], y=self.end_point.y + size * self.unit_vector[1])
        elif position == 'end':
            self.start_point.set(x=self.start_point.x - size * self.unit_vector[0], y=self.start_point.y - size * self.unit_vector[1])
    #endregion
    #region 获得某一比例处的点
    def get_segment_scale_point(self, scale: float, position: str):
        segment_assist = self.copy()
        segment_assist.change_segment_length(size=segment_assist.length * (scale - 1), position=position)
        if position == 'start':
            return segment_assist.end_point.copy()
        elif position == 'end':
            return segment_assist.start_point.copy()
        else:
            raise ValueError("The method Segment.get_segment_scale_point() position<parameter> error")
    #endregion
    #region 复制对象
    def copy(self):
        return copy.deepcopy(self)
    #endregion
    #region 偏移,方向左右
    def skewing(self, size: float, direction: str):
        if direction == 'right':
            self.move(x=size * math.cos(self.radian - math.pi / 2), y=size * math.sin(self.radian - math.pi / 2))
        elif direction == 'left':
            self.move(x=size * math.cos(self.radian + math.pi / 2), y=size * math.sin(self.radian + math.pi / 2))
        else:
            raise ValueError("The method Segment.skewing() direction<parameter> error")
    #endregion
    #region 旋转
    def rotate(self, radian: float, position: str):
        if position == 'start':
            self.end_point.set(x=self.start_point.x + self.length * math.cos(self.radian + radian), y=self.start_point.y + self.length * math.sin(self.radian + radian))
        elif position == 'end':
            self.start_point.set(x=self.end_point.x + self.length * math.cos(self.radian + math.pi + radian), y=self.end_point.y + self.length * math.sin(self.radian + math.pi + radian))
        else:
            raise ValueError("The method Segment.rotate() position<parameter> error")
    #endregion
    #region 判断两个线段是否一致
    @staticmethod
    def is_two_segment_equality(segment1, segment2) -> bool:
        """"""
        if (Point.is_two_point_equal(point1=segment1.start_point, point2=segment2.start_point) and Point.is_two_point_equal(point1=segment1.end_point, point2=segment2.end_point)) or (Point.is_two_point_equal(point1=segment1.start_point, point2=segment2.end_point) and Point.is_two_point_equal(point1=segment1.end_point, point2=segment2.start_point)):
            return True
        else:
            return False
    #endregion
    #region 获得两线段夹角，锐角，单位弧度
    @staticmethod
    def get_two_segment_angle(segment1, segment2) -> float:
        return math.acos(segment1.unit_vector[0] * segment2.unit_vector[0] + segment1.unit_vector[1] * segment2.unit_vector[1])
    #endregion
    #region 获得两线段夹角平分线的单位向量
    @staticmethod
    def get_two_segment_angle_bisector_unit_vector(segment1, segment2) -> Tuple[float, float]:
        radian = math.atan2(segment1.unit_vector[1] + segment2.unit_vector[1], segment1.unit_vector[0] + segment2.unit_vector[0])
        return (math.cos(radian), math.sin(radian))
    #endregion
    #region 判断点与线段共线
    @staticmethod
    def is_point_segment_collinear(point, segment) -> bool:
        """"""
        vector1 = (segment.start_point.x - point.x, segment.start_point.y - point.y)
        vector2 = (segment.end_point.x - point.x, segment.end_point.y - point.y)
        if vector1[0] * vector2[1] - vector2[0] * vector1[1] == 0:
            return True
        else:
            return False
    #endregion
    #region 判断两线段是否共线
    @staticmethod
    def is_two_segment_collinear(segment1, segment2) -> bool:
        if Segment.is_point_segment_collinear(point=segment1.start_point, segment=segment2) and Segment.is_point_segment_collinear(point=segment1.end_point, segment=segment2):
            return True
        else:
            return False
    #endregion
    #region 判断点是否在线段内
    @staticmethod
    def is_point_on_segment(point, segment, include_end_point: bool) -> bool:
        if include_end_point:
            vector1 = (segment.start_point.x - point.x, segment.start_point.y - point.y)
            vector2 = (segment.end_point.x - point.x, segment.end_point.y - point.y)
            if vector1[0] * vector2[1] - vector2[0] * vector1[1] == 0 and vector1[0] * vector2[0] + vector1[1] * vector2[1] <= 0:
                return True
            else:
                return False
        else:
            vector1 = (segment.start_point.x - point.x, segment.start_point.y - point.y)
            vector2 = (segment.end_point.x - point.x, segment.end_point.y - point.y)
            if vector1[0] * vector2[1] - vector2[0] * vector1[1] == 0 and vector1[0] * vector2[0] + vector1[1] * vector2[1] < 0:
                return True
            else:
                return False
    #endregion
    #region 判断线段是否在另一个线段内
    @staticmethod
    def is_segment_on_segment(segment, refer_segment) -> bool:
        """"""
        if Segment.is_point_on_segment(point=segment.start_point, segment=refer_segment, include_end_point=True) and Segment.is_point_on_segment(point=segment.end_point, segment=refer_segment, include_end_point=True):
            return True
        else:
            return False
    #endregion
    #region 判断一条线段是否包含一组线段的至少一个
    @staticmethod
    def is_segment_include_segments(segment, segments: list) -> bool:
        for item in segments:
            if Segment.is_segment_on_segment(segment=item, refer_segment=segment):
                return True
        return False
    #endregion
    #region 点到直线的垂直距离, 正的为右侧，负的为左侧
    @staticmethod
    def get_point_to_segment_distance_for_vertical(point, segment) -> float:
        vector1 = (point.x - segment.start_point.x, point.y - segment.start_point.y)
        vector2 = (segment.end_point.x - segment.start_point.x, segment.end_point.y - segment.start_point.y)
        return (vector1[0] * vector2[1] - vector2[0] * vector1[1]) / segment.length
    #endregion
    #region 检测一组线段或圆弧是否封闭(无断开的点)
    @staticmethod
    def is_segments_cambers_closed(segment_camber_list) -> bool:
        # 线段或圆弧数量
        segment_camber_number = len(segment_camber_list)
        # 检测线段和圆弧的节点数
        segment_camber_node_list = []
        for item in segment_camber_list:
            start_point_tuple = item.start_point.tuple
            if start_point_tuple not in segment_camber_node_list:
                segment_camber_node_list.append(start_point_tuple)
            end_point_tuple = item.end_point.tuple
            if end_point_tuple not in segment_camber_node_list:
                segment_camber_node_list.append(end_point_tuple)
        segment_camber_node_number = len(segment_camber_node_list)
        # 检测结果
        if segment_camber_number == segment_camber_node_number:
            return True
        else:
            return False
    #endregion
class Camber:
    """圆弧"""
    #region 初始化
    def __init__(self, start_point: Point, end_point: Point, center_point: Point, direction: str):
        """CW：顺时针，CCW：逆时针"""
        self.start_point: Point = start_point
        self.end_point: Point = end_point
        self.center_point: Point = center_point
        self.direction: str = direction
    #endregion
    #region 圆弧半径
    @property
    def radius(self) -> float:
        return Point.get_two_point_distance(point1=self.start_point, point2=self.center_point)
    #endregion
    #region 弧度范围，总计(-pi, pi]
    @property
    def radian(self) -> Union[None, Tuple[float, float], Tuple[Tuple[float, float], Tuple[float, float]]]:
        """"""
        if self.direction == 'CW':
            radian_assist = (Segment(start_point=self.center_point, end_point=self.end_point).radian, Segment(start_point=self.center_point, end_point=self.start_point).radian)
            if radian_assist[0] < radian_assist[1]:
                return (radian_assist[0], radian_assist[1])
            else:
                return ((-math.pi, radian_assist[1]), (radian_assist[0], math.pi))
        elif self.direction == 'CCW':
            radian_assist = (Segment(start_point=self.center_point, end_point=self.start_point).radian, Segment(start_point=self.center_point, end_point=self.end_point).radian)
            if radian_assist[0] < radian_assist[1]:
                return (radian_assist[0], radian_assist[1])
            else:
                return ((-math.pi, radian_assist[1]), (radian_assist[0], math.pi))
    #endregion
    #region 角度范围，总计(-180, 180]
    @property
    def angle(self) -> Union[None, Tuple[float, float], Tuple[Tuple[int, float], Tuple[float, int]]]:
        """"""
        if self.direction == 'CW':
            radian_assist = (Segment(start_point=self.center_point, end_point=self.end_point).angle, Segment(start_point=self.center_point, end_point=self.start_point).angle)
            if radian_assist[0] < radian_assist[1]:
                return (radian_assist[0], radian_assist[1])
            else:
                return ((-180, radian_assist[1]), (radian_assist[0], 180))
        elif self.direction == 'CCW':
            radian_assist = (Segment(start_point=self.center_point, end_point=self.start_point).angle, Segment(start_point=self.center_point, end_point=self.end_point).angle)
            if radian_assist[0] < radian_assist[1]:
                return (radian_assist[0], radian_assist[1])
            else:
                return ((-180, radian_assist[1]), (radian_assist[0], 180))
    #endregion
    #region 元组
    @property
    def tuple(self) -> Tuple[Tuple[float, float], Tuple[float, float], Tuple[float, float], str]:
        return (self.start_point.tuple, self.end_point.tuple, self.center_point.tuple, self.direction)
    #endregion
    #region 范围
    @property
    def limits(self) -> Dict[str, float]:
        limits_assist = {}
        limits_x = [self.start_point.x, self.end_point.x]
        limits_y = [self.start_point.y, self.end_point.y]
        if type(self.radian[0]) is float:
            if self.radian[0] <= -math.pi <= self.radian[1]:
                limits_x.append(self.center_point.x - self.radius)
            if self.radian[0] <= -math.pi / 2 <= self.radian[1]:
                limits_y.append(self.center_point.y - self.radius)
            if self.radian[0] <= 0 <= self.radian[1]:
                limits_x.append(self.center_point.x + self.radius)
            if self.radian[0] <= math.pi / 2 <= self.radian[1]:
                limits_y.append(self.center_point.y + self.radius)
            if self.radian[0] <= math.pi <= self.radian[1]:
                limits_x.append(self.center_point.x - self.radius)
        else:
            if self.radian[0][0] <= -math.pi <= self.radian[0][1] or self.radian[1][0] <= -math.pi <= self.radian[1][1]:
                limits_x.append(self.center_point.x - self.radius)
            if self.radian[0][0] <= -math.pi / 2 <= self.radian[0][1] or self.radian[1][0] <= -math.pi / 2 <= self.radian[1][1]:
                limits_y.append(self.center_point.y - self.radius)
            if self.radian[0][0] <= 0 <= self.radian[0][1] or self.radian[1][0] <= 0 <= self.radian[1][1]:
                limits_x.append(self.center_point.x + self.radius)
            if self.radian[0][0] <= math.pi / 2 <= self.radian[0][1] or self.radian[1][0] <= math.pi / 2 <= self.radian[1][1]:
                limits_y.append(self.center_point.y + self.radius)
            if self.radian[0][0] <= math.pi <= self.radian[0][1] or self.radian[1][0] <= math.pi <= self.radian[1][1]:
                limits_x.append(self.center_point.x - self.radius)
        limits_assist['x_min'] = min(limits_x)
        limits_assist['y_min'] = min(limits_y)
        limits_assist['x_max'] = max(limits_x)
        limits_assist['y_max'] = max(limits_y)
        return limits_assist
    #endregion
    #region 弧度总和
    @property
    def radian_total(self) -> float:
        if type(self.radian[0]) is float:
            return self.radian[1] - self.radian[0]
        else:
            return self.radian[0][1] - self.radian[0][0] + self.radian[1][1] - self.radian[1][0]
    #endregion
    #region 弧长
    @property
    def length(self) -> float:
        """弧长"""
        return self.radian_total * self.radius
    #endregion
    #region 复制
    def copy(self):
        return copy.deepcopy(self)
    #endregion
    #region 首尾翻转
    def invert(self):
        assist_dict = {'CW': 'CCW', 'CCW': 'CW'}
        self.start_point, self.end_point = self.end_point, self.start_point
        self.direction = assist_dict[self.direction]
    #endregion
    #region 设置值
    def set(self, start_point, end_point, center_point, direction: str):
        self.start_point = start_point
        self.end_point = end_point
        self.center_point = center_point
        self.direction = direction
    #endregion
    #region 改变半径
    def change_radius(self, size: float):
        # 起点终点线段
        start_segment = Segment(start_point=self.center_point.copy(), end_point=self.start_point.copy())
        end_segment = Segment(start_point=self.center_point.copy(), end_point=self.end_point.copy())
        # 改变
        start_segment.change_segment_length(size=size, position='start')
        end_segment.change_segment_length(size=size, position='start')
        self.start_point = start_segment.end_point.copy()
        self.end_point = end_segment.end_point.copy()
    #endregion
    #region 移动
    def move(self, x: float, y: float):
        self.start_point.move(x=x, y=y)
        self.end_point.move(x=x, y=y)
        self.center_point.move(x=x, y=y)
    #endregion
    #region 获得距离圆心distance的弦长
    def get_chord_length(self, distance: float) -> float:
        if 0 <= distance <= self.radius:
            return math.sqrt(self.radius ** 2 - distance ** 2) * 2
        else:
            raise ValueError("The method Camber.get_chord_length() distance<parameter> error")
    #endregion
    #region 判断是否为圆圈
    def is_roundness(self) -> bool:
        if Point.is_two_point_equal(point1=self.start_point, point2=self.end_point):
            return True
        else:
            return False
    #endregion
class Feature:
    """feature基类"""
    #region 初始化
    def __init__(self, origin: Point, line: str):
        self.origin: Point = origin
        self.line: str = line.strip()
        self.get_attributes()

    def get_attributes(self):
        ss = self.line.rsplit(';', 1)
        ss_assist = ss[0].split('#')
        self.line = ss_assist[2]
        self.index: int = int(ss_assist[1].strip())
        self.attributes: Dict[str, str] = {}
        if len(ss) > 1:
            for attr in ss[1].split(','):
                if '=' in attr:
                    name, val = attr.split('=')
                else:
                    name, val = (attr, '1')
                self.attributes[name] = val
    #endregion
    #region 复制
    def copy(self):
        return copy.deepcopy(self)
    #endregion
class Pad(Feature):
    #region 初始化
    def __init__(self, origin: Point, line: str):
        super().__init__(origin, line)
        self.shape: str = 'Pad'
        self.lookups = {
            'polarity': {'P': 'positive', 'N': 'negative'},
            'Y/N': {'Y': 'yes', 'N': 'no'},
        }
        self.parse()
    #endregion
    #region 分析
    def parse(self):
        ss = self.line.split()
        if len(ss) < 8:
            return
        self.geometry: Point = Point(x=float(ss[1]) - self.origin.x, y=float(ss[2]) - self.origin.y)
        self.symbol: str = ss[3]
        self.polarity: str = self.lookups['polarity'][ss[4]]
        self.dcode: int = int(ss[5])
        self.angle: float = 360 - float(ss[6])
        self.mirror: str = self.lookups['Y/N'][ss[7]]
    #endregion
class Line(Feature):
    #region 初始化
    def __init__(self, origin: Point, line: str):
        super().__init__(origin, line)
        self.shape: str = 'Line'
        self.lookups = {'polarity': {'P': 'positive', 'N': 'negative'}}
        self.parse()
    #endregion
    #region 分析
    def parse(self):
        ss = self.line.split()
        if len(ss) < 8:
            return
        self.geometry: Segment = Segment(start_point=Point(x=float(ss[1]) - self.origin.x, y=float(ss[2]) - self.origin.y), end_point=Point(x=float(ss[3]) - self.origin.x, y=float(ss[4]) - self.origin.y))
        self.symbol: str = ss[5]
        self.polarity: str = self.lookups['polarity'][ss[6]]
        self.dcode: int = int(ss[7])
    #endregion
class Surface(Feature):
    #region 初始化
    def __init__(self, origin: Point, line: str):
        super().__init__(origin, line)
        self.shape: str = 'Surface'
    #endregion
class Arc(Feature):
    #region 初始化
    def __init__(self, origin: Point, line: str):
        super().__init__(origin, line)
        self.shape = 'Arc'
        self.lookups = {'polarity': {'P': 'positive', 'N': 'negative'}, 'direction': {'Y': 'CW', 'N': 'CCW'}}
        self.parse()
    #endregion
    #region 分析
    def parse(self):
        ss = self.line.split()
        if len(ss) < 11:
            return
        self.geometry: Camber = Camber(start_point=Point(x=float(ss[1]) - self.origin.x, y=float(ss[2]) - self.origin.y), end_point=Point(x=float(ss[3]) - self.origin.x, y=float(ss[4]) - self.origin.y), center_point=Point(x=float(ss[5]) - self.origin.x, y=float(ss[6]) - self.origin.y), direction=self.lookups['direction'][ss[10]])
        self.symbol: str = ss[7]
        self.polarity: str = self.lookups['polarity'][ss[8]]
        self.dcode: int = int(ss[9])
    #endregion
class Text(Feature):
    #region 初始化
    def __init__(self, origin:Point, line:str):
        super().__init__(origin, line)
        self.shape: str = 'Text'
        self.lookups = {
            'polarity': {'P': 'positive', 'N': 'negative'},
            'Y/N': {'Y': 'yes', 'N': 'no'},
        }
        self.parse()
    #endregion
    #region 分析
    def parse(self):
        ss = shlex.split(self.line, posix=True)
        if len(ss) < 12:
            return
        self.geometry: Point = Point(x=float(ss[1]) - self.origin.x, y=float(ss[2]) - self.origin.y)
        self.font_name: str = ss[3]
        self.polarity: str = self.lookups['polarity'][ss[4]]
        self.angle: float = 360 - float(ss[5])
        self.mirror: str = self.lookups['Y/N'][ss[6]]
        self.x_size: float = float(ss[7]) * 1000
        self.y_size: float = float(ss[8]) * 1000
        self.width_factor: float = float(ss[9])
        self.text: str = ss[10]
        self.version: str = str(ss[11])
    #endregion
class Barcode(Feature):
    #region 初始化
    def __init__(self, origin: Point, line: str):
        super().__init__(origin, line)
        self.shape: str = 'Barcode'
        self.lookups = {
            'polarity': {'P': 'positive', 'N': 'negative'},
            'boolean': {'Y': 1, 'N': 0, 'yes': 1, 'no': 0, 'y': 1, 'n': 0, '1': 1, '0': 0},
            'top/bot': {'T': 'top', 'B': 'bottom', 'top': 'top', 'bot': 'bottom'},
        }
        self.parse()
    #endregion
    #region 分析
    def parse(self):
        ss = self.line.split()
        if len(ss) < 12:
            return
        self.geometry: Point = Point(x=float(ss[1]) - self.origin.x, y=float(ss[2]) - self.origin.y)
        self.barcode: str = ss[3]
        self.font: str = ss[4]
        self.polarity: str = self.lookups['polarity'][ss[5]]
        self.rotation: str = str(ss[6])
        self.constant: str = ss[7]
        self.width: float = float(ss[8])
        self.height: float = float(ss[9])
        self.full_ascii: int = self.lookups['boolean'][ss[10]]
        self.cksum: int = self.lookups['boolean'][ss[11]]
        self.invert_bg: int = self.lookups['boolean'][ss[12]]
        self.add_text: int = self.lookups['boolean'][ss[13]]
        self.text_loc: str = self.lookups['top/bot'][ss[14]]
        self.text: str = ss[15]
    #endregion
class MatrixRow:
    #region 初始化
    def __init__(self):
        self.row: int = 0
        self.type: str = ''
        self.name: str = ''
        self.context: str = ''
        self.layer_type: str = ''
        self.layer_base_type: str = ''
        self.polarity: str = ''
        self.side: str = ''
        self.drl_start: str = ''
        self.drl_end: str = ''
        self.foil_side: str = ''
        self.sheet_side: str = ''
    #endregion
class MatrixColumn:
    # region 初始化
    def __init__(self):
        self.column: int = 0
        self.type: str = ''
        self.name: str = ''
    # endregion
class MatrixAttribute:
    # region 初始化
    def __init__(self):
        self.value: str = ''
        self.name: str = ''
    # endregion
class StepProfileLimits:
    # region 初始化
    def __init__(self):
        self.x_min: float = 0
        self.y_min: float = 0
        self.x_max: float = 0
        self.y_max: float = 0
        self.x_size: float = 0
        self.y_size: float = 0
        self.x_center: float = 0
        self.y_center: float = 0
    # endregion
class StepSrLimits:
    # region 初始化
    def __init__(self):
        self.x_min: float = 0
        self.y_min: float = 0
        self.x_max: float = 0
        self.y_max: float = 0
        self.right_border: float = 0
        self.left_border: float = 0
        self.up_border: float = 0
        self.down_border: float = 0
    # endregion
class StepSr:
    # region 初始化
    def __init__(self):
        self.anchor_point: Point = Point(0, 0)
        self.step: str = ''
        self.d_x: float = 0
        self.d_y: float = 0
        self.n_x: int = 0
        self.n_y: int = 0
        self.angle: float = 0
        self.mirror: str = ''
        self.x_min: float = 0
        self.y_min: float = 0
        self.x_max: float = 0
        self.y_max: float = 0
    # endregion
class StepRepeat:
    # region 初始化
    def __init__(self):
        self.anchor_point: Point = Point(0, 0)
        self.step: str = ''
        self.angle: float = 0
        self.mirror: str = ''
        self.x_min: float = 0
        self.y_min: float = 0
        self.x_max: float = 0
        self.y_max: float = 0
    # endregion
class LayerAttribute:
    # region 初始化
    def __init__(self):
        self.value: str = ''
        self.name: str = ''
    # endregion
class LayerLimits:
    # region 初始化
    def __init__(self):
        self.x_min: float = 0
        self.y_min: float = 0
        self.x_max: float = 0
        self.y_max: float = 0
        self.x_center: float = 0
        self.y_center: float = 0
        self.x_size: float = 0
        self.y_size: float = 0
    # endregion
class LayerFeatureHist:
    # region 初始化
    def __init__(self):
        self.line: int = 0
        self.pad: int = 0
        self.surface: int = 0
        self.arc: int = 0
        self.text: int = 0
        self.total: int = 0
    # endregion
class LayerFeatureObject:
    # region 初始化
    def __init__(self):
        self.lines: List[Line] = []
        self.arcs: List[Arc] = []
        self.pads: List[Pad] = []
        self.surfaces: List[Surface] = []
        self.texts: List[Text] = []
        self.bars: List[Barcode] = []
    # endregion
class LayerTool:
    # region 初始化
    def __init__(self):
        self.number: int = 0
        self.count: int = 0
        self.shape: str = ''
        self.type: str = ''
        self.type2: str = ''
        self.min_tol: float = 0
        self.max_tol: float = 0
        self.finish_size: float = 0
        self.drill_size: float = 0
        self.bit: str = ''
        self.slot_length: float = 0
        self.user_des: str = ''
    # endregion
class LayerSymbolHist:
    # region 初始化
    def __init__(self):
        self.symbol: str = ''
        self.line: int = 0
        self.pad: int = 0
        self.arc: int = 0
    # endregion
class ChecklistActionAttribute:
    # region 初始化
    def __init__(self):
        self.name: str = ''
        self.exist: str = ''
        self.value: str = ''
    # endregion
class NetlistData:
    # region 初始化
    def __init__(self):
        self.number_of_net: int = 0
        self.end_pt_top: int = 0
        self.end_pt_bot: int = 0
        self.end_pt_th: int = 0
        self.net_pt_top: int = 0
        self.net_pt_bot: int = 0
        self.net_pt_th: int = 0
    # endregion
class NcsetFormat:
    # region 初始化
    def __init__(self):
        self.name = ''
        self.zeroes = ''
        self.units = ''
        self.tool_unit = ''
        self.nf1 = ''
        self.nf2 = ''
        self.decimal = ''
        self.incr = ''
        self.rep = ''
    # endregion
class NcrsetFormat:
    # region 初始化
    def __init__(self):
        self.name = ''
        self.zeroes = ''
        self.units = ''
        self.tool_unit = ''
        self.nf1 = ''
        self.nf2 = ''
        self.decimal = ''
    # endregion
class NcsetReg:
    # region 初始化
    def __init__(self):
        self.xoff = ''
        self.yoff = ''
        self.mirror = ''
        self.angle = ''
        self.xscale = ''
        self.yscale = ''
        self.scale_x_orig = ''
        self.scale_y_orig = ''
        self.xorigin = ''
        self.yorigin = ''
        self.version = ''
    # endregion
class NcrsetReg:
    # region 初始化
    def __init__(self):
        self.xoff = ''
        self.yoff = ''
        self.mirror = ''
        self.angle = ''
        self.xscale = ''
        self.yscale = ''
        self.scale_x_orig = ''
        self.scale_y_orig = ''
        self.xorigin = ''
        self.yorigin = ''
        self.version = ''
    # endregion
class ActiveArea:
    # region 初始化
    def __init__(self):
        self.xmin = ''
        self.ymin = ''
        self.xmax = ''
        self.ymax = ''
    # endregion
class Checklist:
    #region 初始化
    def __init__(self, root:Root, job:Job, step:Step, name:str):
        self.root:Root = root
        self.job:Job = job
        self.step:Step = step
        self.name:str = name
    #endregion
    #region actions
    @property
    def actions(self) -> List['ChecklistAction']:
        info_assist = self.step.DICT_INFO(args=f'-t check -e {self.job.name:s}/{self.step.name:s}/{self.name:s} -d NUM_ACT')
        _actions = []
        for i in range(int(info_assist['gNUM_ACT'])):
            _actions.append(ChecklistAction(self.root, self.job, self.step, self, i+1))
        return _actions
    #endregion
    """⬇⬇⬇⬇⬇⬇⬇⬇⬇⬇⬇⬇⬇⬇⬇以下为方法⬇⬇⬇⬇⬇⬇⬇⬇⬇⬇⬇⬇⬇⬇⬇"""
    #region 显示
    def show(self):
        self.step.COM(f'chklist_open,chklist={self.name:s}')
        self.step.COM(f'chklist_show,chklist={self.name:s}')
    #endregion
    #region 关闭
    def close(self, mode: str = 'hide'):
        self.step.COM(f'chklist_close,chklist={self.name:s},mode={mode:s}')
    #endregion
    #region 重命名
    def rename(self, new_name: str):
        self.step.COM(f'chklist_rename,chklist={self.name:s},newname={new_name:s}')
        self.name = new_name
    #endregion
    #region 删除
    def delete(self):
        self.step.COM(f'chklist_delete,chklist={self.name:s}')
    #endregion
    #region 复制
    def copy_action(self, actions: List[int] = None):
        if actions is None: actions = []
        self.step.COM(f'chklist_pclear')
        for item in actions:
            self.step.COM(f'chklist_pcopy,chklist={self.name:s},nact={item:d}')
    #endregion
    #region 粘贴
    def paste_actions(self):
        self.step.COM(f'chklist_ppaste,chklist={self.name:s},row={len(self.actions):d}')
    #endregion
    #region 选择action
    def select_action(self, action: int, select_mode: str = 'yes'):
        self.step.COM(f'chklist_select_act,chklist={self.name:s},nact={action:d},select={select_mode:s}')
    #endregion
    #region 选择所有action
    def select_action_all(self, select_mode: str = 'yes'):
        for action in self.actions:
            self.select_action(action=action.action, select_mode=select_mode)
    #endregion
    #region 运行
    def run(self, nact: str = 'a', area: str = 'profile'):
        self.step.COM(f'chklist_run,chklist={self.name:s},nact={nact},area={area}')
    #endregion
    #region 创建辅助层
    def create_layer(self, severity: int = 3, suffix: str = ''):
        self.step.COM(f'chklist_create_lyrs,chklist={self.name:s},severity={severity},suffix={suffix}')
    #endregion
class ChecklistAction:
    #region 初始化
    def __init__(self, root:Root, job:Job, step:Step, checklist:Checklist, action:int):
        self.root:Root = root
        self.job:Job = job
        self.step:Step = step
        self.checklist:Checklist = checklist
        self.action:int = action
    #endregion
    #region 属性
    @property
    def attributes(self) -> List['ChecklistActionAttribute']:
        info_assist = self.step.DICT_INFO(args=f'-t check -e {self.job.name:s}/{self.step.name:s}/{self.checklist.name:s} -d CHK_ATTR -o action={self.action:d}')
        _attributes = []
        for i in range(len(info_assist['gCHK_ATTRname'])):
            assist = ChecklistActionAttribute()
            assist.name = info_assist['gCHK_ATTRname'][i]
            assist.value = info_assist['gCHK_ATTRval'][i]
            assist.exist = info_assist['gCHK_ATTRexists'][i]
            _attributes.append(assist)
        return _attributes
    #endregion
    #region 标题
    @property
    def title(self):
        info_assist = self.step.DICT_INFO(f'-t check -e {self.job.name:s}/{self.step.name:s}/{self.checklist.name:s} -d TITLE -o action={self.action:d}')
        return info_assist['gTITLE']
    #endregion
    #region 状态
    @property
    def status(self):
        info_assist = self.step.DICT_INFO(f'-t check -e {self.job.name:s}/{self.step.name:s}/{self.checklist.name:s} -d STATUS -o action={self.action:d}')
        return info_assist['gSTATUS']
    #endregion
class ChecklistDFM:
    #region 初始化
    def __init__(self, step:Step, name:str, parameter:str, erf:str):
        self.step:Step = step
        self.name:str = name
        self.job:Job = self.step.job
        self.parameter = parameter
        self.erf = erf
    #endregion
    #region 复制
    def copy(self):
        self.select()
        self.step.COM('chklist_pclear')
        if self.erf:
            self.step.COM(f'chklist_erf,chklist={self.name},nact=1,erf={self.erf}')
        self.step.COM(f'chklist_cupd,chklist={self.name},nact=1,params={self.parameter},mode=regular')
        self.step.COM(f'chklist_pcopy,chklist={self.name},nact=1')
        self.close()
    #endregion
    #region 选择
    def select(self, show:str='no'):
        self.step.COM(f'chklist_single,action={self.name},show={show}')
    #endregion
    #region 关闭
    def close(self):
        self.step.COM(f'chklist_close,chklist={self.name},mode=hide')
    #endregion
