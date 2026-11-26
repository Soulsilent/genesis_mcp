---
name: genesis-first-run
description: First-time setup and connection workflow for the local Genesis CAM MCP server. Use before any Genesis query when Genesis configuration is missing or the connection is not ready.
---

# Genesis CAM first run

Before calling any Genesis data tool:

1. Call `check_python_environment` and tell the user which Python interpreter is running this MCP server and whether the required packages are installed. If any package is missing, stop and explain the environment issue; do not install packages automatically.
2. Call `discover_genesis_instances`. On Windows it identifies running `get.exe` processes and, when possible, derives Genesis version and installation path from each process executable path, validates the matching JOB/STEP address map and Gateway executable, then reads process context. If identification is incomplete or unsupported, ask the user for the exact installation directory and version; do not guess.
3. Call `configure_genesis` only when discovery reports that path/version configuration is required, using values supplied by the user. The server validates the Gateway executable and version mapping.
4. After configuration, call `discover_genesis_instances` again. If exactly one instance is found, the tool automatically attempts a Gateway connection; report its PID, job, and step. If multiple instances are returned, show candidates and ask which one to use, then call `select_genesis_instance` with that PID. If none are found, explain that Genesis must be running and ask the user to retry later. Never guess a PID.
5. Only query Genesis data after the connection is confirmed. Automatic connection applies only to exactly one discovered instance and never switches an existing connection to a different PID.

## Feature writes

Before any feature write, ask the user for the exact Job, Step, and layer whenever not explicitly provided for the current write. Do not infer a missing target from the current window, prior operation, or a general instruction. Show the complete target, geometry, units, polarity and effects, and get explicit user confirmation for that exact operation before executing. Reconfirm if any part changes. A preview is not confirmation. Open Job, open Step, display the target layers, set the work layer and exactly the user-approved affected layers, and verify group and mm units before writing. Ask the user to visually confirm the Genesis window using authorized OCR screen reading; OCR alone is not proof of group identity. Do not save or close a user's Job without separate permission. After using Socket, disconnect and verify the script exited; report cleanup failure. Stop on any error and report possible partial writes; never automatically repeat or assume rollback.

Never assume a fixed Genesis install path, Genesis version, or PID. The MCP uses Gateway for normal COM/AUX requests. Socket-only PAUSE/MOUSE calls require the third-party Socket server to be active inside Genesis. `run_genesis_com` and `run_genesis_aux` accept native Genesis commands without the channel prefix and can modify or delete data. Before using either for a change, explain the exact command and its effect and get explicit confirmation from the user; never infer confirmation from a general request to perform a task. Use `run_genesis_com` for COM and `run_genesis_aux` for AUX. `open_genesis_job` verifies Genesis actually reports a Job as open. `analyze_genesis_cmd_log` parses CMD output and maps nonzero status codes using the configured installation's `all/errs/ALL_ERRS` file.
