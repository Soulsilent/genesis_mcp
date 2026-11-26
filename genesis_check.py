import os
import socket
import subprocess
import sys

PROJECT = r"F:\PY\PY\genesis_MCP\genesis_mcp"
VENV_SITE_PACKAGES = os.path.join(PROJECT, ".venv", "Lib", "site-packages")
os.chdir(PROJECT)
sys.path.insert(0, PROJECT)
if os.path.isdir(VENV_SITE_PACKAGES):
    sys.path.insert(1, VENV_SITE_PACKAGES)

import genesis_setup
import psutil
from GenesisInterface.GenesisClasses import Genesis, Root
from GenesisInterface.GenesisEnum import GenesisMode


def get_gateway_exe():
    """Resolve gateway.exe from the documented environment variables or saved config."""
    configured = (
        os.environ.get("GENESIS_EDIR")
        or os.environ.get("GENESIS_HOME")
        or genesis_setup.load_config().get("installation_path")
    )
    if not configured:
        raise RuntimeError(
            "Genesis path is not configured. Set GENESIS_EDIR, "
            "for example: set GENESIS_EDIR=C:\\genesis\\e100"
        )
    gateway_exe = os.path.join(configured, "misc", "gateway.exe")
    if not os.path.isfile(gateway_exe):
        raise FileNotFoundError("Gateway not found: " + gateway_exe)
    return gateway_exe


def find_genesis_pid():
    for process in psutil.process_iter(["pid", "name"]):
        if (process.info.get("name") or "").casefold() == "get.exe":
            return int(process.info["pid"])
    return None


def close_gateway():
    proc = Genesis.gateway_proc
    Genesis.gateway_open = False
    Genesis.gateway_proc = None
    if proc is None:
        return
    try:
        if proc.poll() is None and proc.stdin is not None:
            proc.stdin.write(".\n")
            proc.stdin.flush()
            proc.wait(timeout=5)
    except (BrokenPipeError, OSError, subprocess.TimeoutExpired):
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=5)
    finally:
        for stream in (proc.stdin, proc.stdout, proc.stderr):
            if stream is not None:
                stream.close()


def main():
    pid = find_genesis_pid()
    if pid is None:
        print("No running get.exe was found.")
        return
    print("Detected Genesis PID:", pid)

    try:
        gateway_exe = get_gateway_exe()
        hostname = socket.gethostname()
        gateway_target = f"%{pid}@{hostname}.{hostname}"
        Genesis.pid = pid
        Genesis.mode = GenesisMode.GATEWAY
        Genesis.gateway_proc = subprocess.Popen(
            f'"{gateway_exe}" {gateway_target}',
            shell=True,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=None,
            text=True,
            bufsize=1,
        )
        Genesis.gateway_open = True
        root = Root(GenesisMode.GATEWAY)
        print("Gateway connected:", gateway_target)

        # 通过 Genesis INFO 查询 Job 列表，而不是用 COM 或本地目录猜测。
        try:
            info_lines = root.INFO(args="-t root -d JOBS_LIST")
            job_list = root.doinfo.get("gJOBS_LIST", [])
            print("Job list:")
            if isinstance(job_list, str):
                job_list = [job_list] if job_list else []
            for job in job_list:
                print(" ", job)
            if not job_list:
                print("  (INFO returned no jobs)")
        except Exception as exc:
            print("INFO JOBS_LIST failed:", type(exc).__name__ + ":", exc)

        print("Enter COM command text; type exit to disconnect.")

        while True:
            command = input("COM> ").strip()
            if command.lower() in {"exit", "quit"}:
                break
            if not command:
                continue
            try:
                root.COM(command)
                print("STATUS:", root.STATUS)
                print("COMANS:", root.COMANS)
            except Exception as exc:
                print(type(exc).__name__ + ":", exc)
                if Genesis.gateway_proc is None or Genesis.gateway_proc.poll() is not None:
                    break
    except (RuntimeError, FileNotFoundError, ValueError) as exc:
        print(type(exc).__name__ + ":", exc)
    except (EOFError, KeyboardInterrupt):
        print("\nDisconnecting.")
    finally:
        close_gateway()


if __name__ == "__main__":
    main()
