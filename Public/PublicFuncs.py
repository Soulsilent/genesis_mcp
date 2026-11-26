"""Minimal environment helpers used by the bundled Genesis interface."""
from __future__ import annotations
import os
import pathlib
import tempfile
import json
from typing import List, Tuple
import psutil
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
    process_names = set(GENESIS_PROCESS_NAME_LIST())
    return [
        int(process.pid)
        for process in psutil.process_iter(["name"])
        if process.info.get("name") in process_names
    ]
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
