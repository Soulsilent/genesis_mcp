@echo off
setlocal EnableExtensions EnableDelayedExpansion

rem ===========================================================================
rem  start_console_tailer.cmd - one-click launcher for the elevated Genesis
rem  console tailer (genesis_console_bridge.py --serve).
rem
rem  Why elevation: AttachConsole needs a caller at least as privileged as the
rem  console owner.  Genesis get.exe runs elevated on this host, and the MCP
rem  server's .venv interpreter is Low integrity, so the tailer must be started
rem  once from an elevated shell.  The tailer writes parsed records as JSON
rem  Lines to the log below; the low-integrity MCP server only reads that file
rem  through genesis_console_bridge.py --read / read_log().
rem
rem  Usage:
rem    start_console_tailer.cmd                  start the tailer, UAC prompt
rem    start_console_tailer.cmd --pid 15852      target a specific get.exe pid
rem    start_console_tailer.cmd --stop           request a clean stop + show how
rem    start_console_tailer.cmd --dry-run        print the resolved command only
rem    start_console_tailer.cmd --help
rem
rem  Extra options forwarded to --serve:
rem    --poll-ms N   --tail-rows N   --max-seconds N
rem
rem  Read-only: the tailer never sends a COM/AUX command and never writes to
rem  the Genesis console.  Console text is an observation, not proof of data
rem  effects.
rem ===========================================================================

set "REPO=%~dp0"
if "%REPO:~-1%"=="\" set "REPO=%REPO:~0,-1%"
set "BRIDGE=%REPO%\genesis_console_bridge.py"
set "LOG_DIR=%REPO%\workspace\reports"
set "LOG=%LOG_DIR%\genesis-console.jsonl"
set "STOP_FILE=%LOG%.stop"
set "PY38=C:\Python\Python38\python.exe"
set "PIDARG="
set "EXTRA="
set "ORIGARGS="
set "STOP="
set "DRY="

rem ---------------------------------------------------------------------------
rem  Parse the command line
rem ---------------------------------------------------------------------------
:parse
if "%~1"=="" goto parsed
if /i "%~1"=="--stop" goto arg_stop
if /i "%~1"=="--dry-run" goto arg_dry
if /i "%~1"=="--pid" goto arg_pid
if /i "%~1"=="--poll-ms" goto arg_poll
if /i "%~1"=="--tail-rows" goto arg_tail
if /i "%~1"=="--max-seconds" goto arg_seconds
if /i "%~1"=="--help" goto help
if /i "%~1"=="-h" goto help
if /i "%~1"=="/?" goto help
echo ERROR: unknown argument: %~1
echo.
goto usage

:arg_stop
set "STOP=1"
set "ORIGARGS=!ORIGARGS! --stop"
shift
goto parse

:arg_dry
set "DRY=1"
set "ORIGARGS=!ORIGARGS! --dry-run"
shift
goto parse

:arg_pid
set "PIDARG=%~2"
set "ORIGARGS=!ORIGARGS! --pid %~2"
shift
shift
goto parse

:arg_poll
set "EXTRA=!EXTRA! --poll-ms %~2"
set "ORIGARGS=!ORIGARGS! --poll-ms %~2"
shift
shift
goto parse

:arg_tail
set "EXTRA=!EXTRA! --tail-rows %~2"
set "ORIGARGS=!ORIGARGS! --tail-rows %~2"
shift
shift
goto parse

:arg_seconds
set "EXTRA=!EXTRA! --max-seconds %~2"
set "ORIGARGS=!ORIGARGS! --max-seconds %~2"
shift
shift
goto parse

rem ---------------------------------------------------------------------------
rem  Start path
rem ---------------------------------------------------------------------------
:parsed
set "PIDOPT="
set "PIDTEXT=auto, first Genesis get.exe console"
if defined PIDARG set "PIDOPT=--pid %PIDARG%"
if defined PIDARG set "PIDTEXT=%PIDARG%"
if defined STOP goto stop_mode

rem Already elevated?  fltmc and net session both fail for a filtered token.
fltmc >nul 2>&1
if not errorlevel 1 goto run_tailer
net session >nul 2>&1
if not errorlevel 1 goto run_tailer
goto elevate

:elevate
echo Genesis console tailer - needs administrator rights
echo   repo   : %REPO%
echo   bridge : %BRIDGE%
echo   log    : %LOG%
echo   target : %PIDTEXT%
echo.
if defined DRY goto elevate_dry
echo Requesting administrator elevation, UAC prompt ...
powershell -NoProfile -ExecutionPolicy Bypass -Command "Start-Process -FilePath '%~f0' -ArgumentList '%ORIGARGS%' -Verb RunAs"
if errorlevel 1 goto elevate_failed
echo An elevated window will start the tailer.  This window can be closed.
exit /b 0

:elevate_dry
echo [dry-run] would request elevation with:
echo   powershell Start-Process -FilePath "%~f0" -ArgumentList "%ORIGARGS%" -Verb RunAs
echo.
goto run_tailer

:elevate_failed
echo.
echo ERROR: elevation was cancelled or could not be started.
echo        Right-click this file and choose "Run as administrator",
echo        or run it from an elevated Command Prompt.
exit /b 1

:run_tailer
title Genesis console tailer - elevated, read-only
if not exist "%BRIDGE%" goto bridge_missing

if exist "%PY38%" goto python38
echo WARNING: "C:\Python\Python38\python.exe" was not found.
where py >nul 2>&1
if errorlevel 1 goto python_missing
echo WARNING: falling back to "py -3" because Python 3.8 is missing.
echo          Python 3.8 is the interpreter the Genesis-side scripts use.
set "PYEXE=py"
set "PYLAUNCH=-3"
set "PYLABEL=py -3"
goto python_ready

:python38
set "PYEXE=%PY38%"
set "PYLAUNCH="
set "PYLABEL=%PY38%"
goto python_ready

:python_missing
echo ERROR: no interpreter available: neither
echo        "C:\Python\Python38\python.exe" nor "py" was found.
echo        Install Python 3.8 or newer and run this launcher again.
if not defined DRY pause
exit /b 3

:bridge_missing
echo ERROR: %BRIDGE% was not found.
echo        Run this launcher from the genesis_mcp repository root.
if not defined DRY pause
exit /b 2

:python_ready
echo ===========================================================================
echo  Genesis console tailer - read-only, elevated
echo    repo   : %REPO%
echo    bridge : %BRIDGE%
echo    python : %PYLABEL%
echo    log    : %LOG%
echo    stop   : "%STOP_FILE%"  or run this file with --stop
echo    target : %PIDTEXT%
echo ===========================================================================
echo  Keep this window open while the tailer runs.
echo.

if defined DRY goto dry_run_plan
if not exist "%LOG_DIR%" mkdir "%LOG_DIR%" >nul 2>&1
"%PYEXE%" %PYLAUNCH% "%BRIDGE%" --serve %PIDOPT% --log "%LOG%" %EXTRA%
set "RC=%ERRORLEVEL%"
echo.
echo Tailer exited with code %RC%.
if "%RC%"=="0" goto tailer_done
echo   hint: code 2 means AttachConsole failed; this window must be elevated
echo         and the target must be the Genesis get.exe console.
echo   hint: code 3 means the log could not be written; check "%LOG_DIR%".
echo   hint: inspect the log with:
echo         "%PYEXE%" %PYLAUNCH% "%BRIDGE%" --probe --log "%LOG%"
goto tailer_pause

:dry_run_plan
echo [dry-run] command:
echo   "%PYEXE%" %PYLAUNCH% "%BRIDGE%" --serve %PIDOPT% --log "%LOG%" %EXTRA%
echo.
echo [dry-run] nothing was started; no UAC prompt, no console attach.
exit /b 0

:tailer_pause
pause

:tailer_done
exit /b %RC%

rem ---------------------------------------------------------------------------
rem  --stop: information only; nothing is killed by name.  A clean stop is
rem  requested through the stop file that the tailer polls.
rem ---------------------------------------------------------------------------
:stop_mode
echo Genesis console tailer - stop helper
echo   log file : %LOG%
echo   stop file: %STOP_FILE%
if exist "%LOG%" for %%F in ("%LOG%") do echo   log size : %%~zF bytes
if exist "%LOG%" for %%F in ("%LOG%") do echo   log time : %%~tF
echo.
echo Running tailer processes whose command line contains
echo genesis_console_bridge.py --serve:
powershell -NoProfile -ExecutionPolicy Bypass -Command "$p = @(Get-CimInstance Win32_Process | Where-Object { $_.Name -like 'python*' -and $_.CommandLine -and $_.CommandLine -like '*genesis_console_bridge.py*--serve*' }); if ($p.Count -eq 0) { Write-Host '  none found' } else { $p | ForEach-Object { Write-Host ('  pid ' + $_.ProcessId + '  ' + $_.CommandLine) } }"
echo.
if not exist "%LOG_DIR%" goto stop_no_dir
if not exist "%LOG%" goto stop_no_log
del /q "%STOP_FILE%" >nul 2>&1
> "%STOP_FILE%" echo stop
if not exist "%STOP_FILE%" goto stop_failed
echo   Requested a clean stop: created "%STOP_FILE%".
echo   A running tailer checks for it after the current poll, about 0.3 s,
echo   then exits and removes the file.  If nothing exits, close its elevated
echo   console window, or stop the pid printed above explicitly by number:
echo       taskkill /PID the-pid-number /T
exit /b 0

:stop_no_dir
echo   No log directory yet at "%LOG_DIR%": start the tailer first.
exit /b 1

:stop_no_log
echo   No log file yet at "%LOG%": start the tailer first.
exit /b 1

:stop_failed
echo   ERROR: could not create "%STOP_FILE%".
echo          Create the file yourself, or close the tailer's console window.
exit /b 1

:help
echo Genesis console tailer launcher - elevated, read-only
echo.
echo Usage: start_console_tailer.cmd [options]
echo.
echo   no options         start the elevated tailer; UAC prompt; auto-detects
echo                      the first Genesis get.exe console
echo   --pid N            target a specific console-owning process id
echo   --poll-ms N        console poll interval in ms, default 300
echo   --tail-rows N      console rows compared per poll, default 400
echo   --max-seconds N    stop after N seconds; default is until stopped
echo   --stop             show how to stop a running tailer and request a
echo                      clean stop through the stop file
echo   --dry-run          print the resolved paths and command; start nothing
echo   --help             this text
echo.
echo The tailer writes JSON Lines to:
echo   %LOG%
echo The low-integrity MCP server reads that file and never attaches a console.
exit /b 0

:usage
echo.
echo Usage: start_console_tailer.cmd [--pid N] [--poll-ms N] [--tail-rows N]
echo                             [--max-seconds N] [--dry-run] [--stop] [--help]
exit /b 2
