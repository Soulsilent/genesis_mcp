# Genesis CAM MCP

本地 Genesis CAM MCP Server，支持使用标准 stdio 传输的 MCP 客户端。Genesis 安装路径和版本由用户提供，服务通过对应的 JOB/STEP 地址映射识别运行实例，不扫描安装目录或假定固定 PID。

## 安装（Windows，通用 MCP 客户端）

1. 安装 Python 3.10 或更高版本，并保留本项目目录（不要只复制 `server.py`）。在 PowerShell 中进入项目目录，创建环境并安装项目：

   ```powershell
   py -3 -m venv .venv
   .\.venv\Scripts\python.exe -m pip install -e .
   ```

   若项目已有由 uv 创建、没有 pip 的 `.venv`，可安装 [uv](https://docs.astral.sh/uv/getting-started/installation/) 后在项目目录运行 `uv sync`，或使用其他新的虚拟环境；不要覆盖已有环境而不先确认。
2. 将以下配置合并到客户端的 MCP 服务配置中。把路径替换为项目所在位置；JSON 中 Windows 路径的反斜杠必须写成 `\\`。也可参考随项目提供的 `mcp-config.example.json`。客户端配置文件位置和是否需要 `type: stdio` 取决于客户端。

   ```json
   {
     "mcpServers": {
       "genesis-cam": {
         "command": "F:\\PY\\PY\\genesis_MCP\\genesis_mcp\\.venv\\Scripts\\python.exe",
         "args": ["F:\\PY\\PY\\genesis_MCP\\genesis_mcp\\server.py"]
       }
     }
   }
   ```

3. 保存配置并重启客户端或重新加载 MCP 服务。客户端应显示 `Genesis CAM` 工具；请先运行 `check_python_environment`。不要在终端直接启动服务并期待交互式界面，stdio 由 MCP 客户端管理。

安装依赖可能需要网络访问；服务连接 Genesis 所需的 Windows 权限由当前用户环境决定。旧的 OpenHands Plugin 配置仍可作为另一种集成方式，但不再是使用本服务的前提。

### DeepSeek Harness 配置

本机只保留**一处**配置：DeepSeek Harness 自带的 MCP 管理器 `@deepseek-ai/dsh-mcp-manager`（profile 里的 `mcp-manager` 行），不要再用 `insert` 追加独立的 `dsh-mcp-client` 行——两处都声明 `genesis-cam` 会有一个加载失败。当前本机 profile 为 `%USERPROFILE%\.dsh\profiles\desktop\cordis.patch.yml`：

```yaml
- id: mcp-manager
  name: '@deepseek-ai/dsh-mcp-manager'
  config:
    servers:
      genesis-cam:
        transport: stdio
        command: 'F:\PY\PY\genesis_MCP\genesis_mcp\.venv\Scripts\python.exe'
        args:
          - 'F:\PY\PY\genesis_MCP\genesis_mcp\server.py'
        cwd: 'F:\PY\PY\genesis_MCP\genesis_mcp'
        env:
          GENESIS_MCP_SCREEN_OCR: '1'
          GENESIS_MCP_CONFIG: 'F:\PY\PY\genesis_MCP\genesis_mcp\workspace\config.json'
        startupTimeoutMs: 60000
        toolCallTimeoutMs: 180000
```

该行声明后，Harness 的 **设置 → MCP** 页面会把它显示为 `genesis-cam`，可直接在其中编辑、停用或重启；管理器会为每个启用的 server 挂载一个 `dsh-mcp-client` 实例，工具名仍是 `mcp__genesis-cam__*`。注意 profile patch 里的 `servers` 会**整体替换**该行的服务器集合，用设置页做增量编辑时不会覆盖这里未声明的项之外的内容。

插件加载成功后工具名称前缀为 `mcp__genesis-cam__`。路径请按实际安装位置修改；服务失败时工具可能不会出现，应查看 Harness 日志。配置修改后重启 Harness，并调用环境检查确认。连接使用完后调用 `mcp__genesis-cam__disconnect_genesis`，特别是 Socket 模式，确保 Genesis 内脚本退出。

### INFO 目录：让调用方自己知道“什么是什么、怎么取”
MCP 内置了一份 INFO 内定变量目录（数据源：[genesis_info_catalog_data.py](genesis_info_catalog_data.py)，整理自《GENESIS2000 内定变量》2008 版第 3–28 页），并把它接进三个位置：

1. **服务说明（instructions）**：服务启动时随 MCP 握手下发，会进入客户端的系统提示，模型一上来就知道“INFO 怎么用、变量怎么命名、不确定时先查 `info_catalog`”。
2. **`info_catalog` 工具（离线，不连接 Genesis）**：
   - `info_catalog(query="钻头尺寸")` 或 `query="gTOOLdrill_size"`：按中文说明 / 变量名搜索；
   - `info_catalog(entity="layer")`：列出该实体全部数据类别、参数、选项、示例 args；
   - `info_catalog(entity="layer", data_type="TOOL")`：单个类别的参数、选项、将生成的变量。
3. **`run_genesis_info` 的提示型校验**：执行前用目录解析 `-t/-e/-d/-p/-o`；不命中时在结果里附 `catalog.warnings/suggestions`，失败时把建议拼进错误信息。例如：

   ```text
   Genesis INFO failed with status 264008 ... 目录提示：实体 'layer' 的目录里没有数据类别 'TOOLX'；
   可能的正确写法：TOOL、NUM_TOOL、TOOL_USER；可用 info_catalog(entity=...) 查看该实体的数据类别
   ```

   命中时返回 `catalog.expected_variables`（如 `["gATTRname","gATTRval"]`），便于核对缺失字段。

**重要边界**：目录来自 2008 年的 Genesis 2000 手册，现场 Genesis 10.05 的字段更多（例如 `layer -d ATTR` 实际返回 64 个属性、`root -d JOBS_LIST` 可用）。因此校验**只提示、不阻断**：目录未命中不代表命令无效，仍可直接试探；目录里的拼写错误（`CHICKS_LIST`/`LAYER_LIST`/`FROMS_LIST`）会作为别名给出正确写法。

### 受限进程环境（沙箱、受限令牌）

宿主若把 MCP 服务作为受限子进程运行（例如桌面客户端的沙箱），会出现“看起来连不上”的三类现象；本版本已针对性处理：

- **配置写入**：`save_config` 不再使用 `tempfile.mkstemp`。受限环境里对 `%APPDATA%` 的独占创建可能一直阻塞（曾表现为 `configure_genesis` 永久挂起并占住 Genesis 操作锁），现在改为“可写探测 + 普通文件写入 + `os.replace`”。配置路径按以下顺序选择：环境变量 `GENESIS_MCP_CONFIG` → `%APPDATA%\Genesis CAM MCP\config.json` → 项目 `workspace\config.json` → 临时目录。读取时优先采用已存在且可写的配置。
- **实例枚举**：受限令牌可能让 `EnumProcesses`、`tasklist`、WMI 都看不到 `get.exe`。现在 `discover_genesis_instances` 会先枚举桌面顶层窗口（`EnumWindows` 不受该限制），从窗口属主或标题里的 `pid:<n>` 取得候选并用镜像路径确认；若窗口也找不到，才退回进程枚举，并用已知 PID 的存活探测说明“Genesis 已退出”还是“枚举被限制”。仍可手工 `configure_genesis(..., pid=PID)` / `select_genesis_instance(pid, ...)`。
- **进程内存读取**：`inspect_genesis_instance_context` 与 `compare_genesis_instance_context` 需要读 `get.exe` 内存；`OpenProcess` 按 `PROCESS_ALL_ACCESS → QUERY_INFORMATION|VM_READ → VM_READ` 逐级降级，并在失败时返回具体原因而不是空字符串。即使内存不可读，Gateway 通讯、`run_genesis_info`、`list_jobs`、`query_step_geometry` 等仍可正常工作。
- **PID 校验**：`verify_get_exe_pid` 在 psutil 被拒时退化为 `OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION)` 存在性校验，不再把可连接的 PID 误判为不存在。
- **崩溃后的“假连接”**（现场故障根因）：Genesis 崩溃退出后，`get.exe` 的进程对象会因为仍有句柄而被 `OpenProcess` 打开，而遗留的 `gateway.exe` 还端着管道。旧版本因此始终报告 `connected: true`，第一次命令把 10 秒超时耗满并把通道标记为不可用，之后每次工具调用都报 “channel is unusable”，看起来就是“读不到已经打开的 Job/Step”。现在：
  - `probe_process(pid)` 用 `OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION)` + `GetExitCodeProcess` 区分“在运行 / 已退出（含退出码）/ 无法判定”，不依赖进程枚举；
  - `verify_get_exe_pid` 与 `Genesis.init_gateway` 对已退出的 PID 立即拒绝（毫秒级），不再建立必然超时的连接；
  - `_get_root` 在每次使用会话前先做存活校验：目标已退出则清理并抛 `GenesisSessionLost`（提示用新的 `get.exe` PID 重连），通道被标记不可用则杀死旧 helper 并为同一 PID 重启一个（`INFO` 读操作允许重试一次，写命令绝不自动重试，只提示结果不确定）。
- **PID 发现（窗口列表）**：进程枚举被沙箱挡住时，`discover_instances_from_windows()` 仍可枚举桌面顶层窗口；它同时检查窗口属主进程和标题里的 `pid:<n>`（Genesis 在 X 服务器下的标题写法），并用镜像路径确认目标是 `get.exe`，再据此推断安装目录与版本。现场实测：`EnumProcesses`/`tasklist`/WMI 都看不到 `get.exe`，而窗口列表在 30 毫秒内给出唯一候选 `30120 → C:\genesis\e105`。`discover_genesis_instances` 与 `configure_genesis` 现在优先用窗口证据，枚举只作为兜底。
- **psutil 会让本进程失去读 `get.exe` 内存的权限**（现场实测，重要）：同一个进程里，`import psutil` 之前 `OpenProcess(0x0410, get.exe)` 成功、之后报 WinError 5；换个编译扩展（`pydantic_core`、`win32api`）都不会，且该限制会被子进程继承。因此 Job/Step 读取链路刻意不导入 psutil：`Public.PublicFuncs`/`GenesisInterface` 的 `import psutil` 改为惰性导入，连接校验只用 `OpenProcess`/`GetExitCodeProcess`，窗口发现只用 `user32.EnumWindows`。若某条路径仍加载了 psutil，`__read` 会再让一个只导入标准库的新解释器（`process_context_reader.py`）去读，并把两次失败原因写进 `Genesis.last_context_error`。
- **“读不到”与“没打开”分开报**：`inspect_genesis_context` / `inspect_current_geometry` / `analyze_genesis_context` 现在按字段给出三态，而不是用一个空字符串代表全部情况：

  | `job_state` / `step_state` | 含义 | 返回 |
  |---|---|---|
  | `open` | 读到值 | `job`/`step` 有内容 |
  | `empty` | 内存可读、字段为空 | `context_state: no_job_open` 或 `job_open_no_step`，提示去打开 Job/Step |
  | `unreadable` | 权限被拒或地址映射不符 | `context_state: unreadable` + `job_error`/`step_error` 原文 |

  因此“Job 开着但 Step 没开”会明确报成 `job_open_no_step`（并带上 Job 名），不会被误报成权限问题；只有真的读不到才是 `unreadable`。读取实现上，`ReadProcessMemory` 成功但内容为空会返回 `('', None)`，失败才返回错误串。
- **沙箱内的 MCP 读不到 `get.exe` 内存（本机现状）**：DSH 启动的 MCP 服务是受限令牌子进程——`%APPDATA%` 不可写（配置落到 `workspace\config.json`），且宿主令牌直接用 `OpenProcess` 也拿不到 `get.exe` 的 VM_READ，其子进程继承同一限制。此时“当前 Job/Step”无法自动探测，工具会明确返回原因（`OpenProcess … denied at every access level`），并提示改用 `run_genesis_info("-t root -d JOBS_LIST")` 取料号、再显式传 `job_name`/`step_name`；`analyze_genesis_context`、`query_step_geometry`、`get_step_info`、`get_layer_info` 等只读工具都不需要进程内存。要让“当前 Job/Step”恢复自动识别，需要让 MCP 服务以非受限方式运行（另一种做法是直接用本项目仓库的 `python server.py` 在受限环境之外运行）。

因此受限环境下的推荐顺序是：`discover_genesis_instances`（窗口优先）→ `select_genesis_instance(pid, "gateway")` → `inspect_genesis_context`/`analyze_genesis_context` 取当前 Job/Step → Gateway 查询。现场实测（Genesis 10.05、PID 30120）：窗口发现 0.03 秒、Gateway 连接 0.01 秒、`INFO -t root -d JOBS_LIST` 返回 489 个 Job、当前上下文读出 `job=s1t13241va / step=orig`、20 个图层与 30 行 Matrix、`disconnect` 正常。

### 传输与命令层的现场修正（Genesis 10.05 实测）

- **AUX / Socket 会挤掉基础 Gateway**：临时 Socket 会话会自己启动一个 `gateway.exe ... COM script_run`，Genesis 同一实例只接受一个 Gateway 客户端，基础 Gateway 进程会被挤掉。此前 `gateway_open` 仍为 True，后续命令报 “Gateway process is not running”。现在临时会话结束后会检查基础 Gateway 进程：已退出则自动重连（`gateway_reattached: true`），重连失败则丢弃会话（`gateway_lost: true` + `gateway_error`）。状态工具新增 `gateway_process_alive` 字段。
- **编辑组绑定**：`Step.COM` 原先用 `AUX set_group,group=<n>` 绑定编辑组，Gateway 通道下该命令返回 -1 导致 “Unable to bind editor group” 而让面积计算全部失败；现改为 Gateway 模式用 `COM set_group,group=<n>`（现场返回 0），Socket 模式仍用 AUX。
- **面积计算输出格式**：Genesis 10.05 的 `copper_area` 只在 COMANS 返回总面积，逐层数值写在 out_file（`1st layer copper : 41.369 sq/mm (2%)`），且没有 `Total copper`/`Percentage` 行。原解析假定 COMANS 有两个数值并直接索引，导致 `IndexError`。现按多种输出格式容错解析，缺失项返回 `warnings` 而不是异常；单层暴露面积只在报告中给出总面积，逐层字段会标注未返回。
- **Job 导出**：`export_job` 只接受**已存在目录**作为 `path`，直接传文件路径返回 112111 “Export directory does not exist or not writable”。`export_job_archive` 现把目标父目录交给 Genesis，再把 `<job>.tgz` 改名为调用方指定的文件名。
- **脚本执行状态码**：`script_run` 对“正常结束”和“脚本抛异常”都返回 10004（`$gen_csh 10004 Script exited`），状态码本身无法区分成败。`run_genesis_script` 现把该状态标记为 `success: null` + `outcome: script_exited` 并提示用回读确认效果。
- **`script_run` 的参数方向（2026-11 现场实测）**：`name=` 是**要运行的程序**（Python 解释器），`params=` 才是脚本路径；`name=<脚本.py>` 会返回 10004 而脚本根本没有执行。`run_genesis_script` 现生成 `script_run,name=<python.exe>,params=<脚本路径>,dirmode=global`，`python_executable` 默认取配置里的 `genesis_python`，否则用 `C:/Python/Python38/python.exe`；`timeout_s` 记录调用方声明的等待预算。脚本在 get.exe 进程内执行，坐标单位是 **mm**；脚本内任何非法 COM 会让整次调用返回 8007（`Field does not exist`）；Gateway 超时不代表失败，脚本通常仍在跑，必须用 INFO/FEATURES 回读确认。**注意**：这样启动的脚本进程继承启动方令牌，不能据此绕过沙箱去读当前 Job/Step。

现场（Genesis 10.05、受限子进程）`configure_genesis` 约 0.1 秒完成，Socket 也可在同一 PID 上用 Gateway 启动的 `script_run` 读取同一条 INFO。

INFO 的 `mm` 和 `inch` 会显式传给命令；空字符串省略单位参数，具体默认单位由 Genesis 决定，结果不应假定为某一种单位。当地 InCAM 参考资料列出 `inch`、`mm` 为输出单位，Genesis 10.05 现场兼容性仍需实际验证。

`query_step_geometry(job_name, step_name, layer_names=None, unit='mm')` 可一次返回指定或自动发现的全部 Step 图层分析；每层包含原始 FEATURES、圆/线/弧计数、文本和铜皮记录、摘要及解析警告。该读取直接使用当前 Genesis 会话，不需要 PID；读取按层执行，不是跨层原子快照。

`compare_single_primitive_readback(before, after, unit)` 是离线只读比较工具：在有限的无属性单行 L/P/A 快照中，仅当观察到恰好一条原始记录新增且无删除时报告 `single_addition_observed`。它不匹配期望坐标、不证明完整快照、几何等价、来源或用户授权；文本、铜皮、属性、并发编辑和不支持记录会返回不确定。

### 批量写入、几何导出与报告回读

长批量操作不再逐条调用 MCP：`bulk_write_features(job_name, step_name, layer_name, features, unit='mm', timeout_s=60, dry_run=False)` 先用 `plan_feature(..., unit=unit)` 和执行器白名单校验全部图形（任一非法则整批拒绝，不产生部分写入），再生成一个 `workspace/scripts/draft/_bulk_write_<utcstamp>.py`；脚本内按 `display_layer → work_layer → affected_layer` 顺序准备目标层（未显示层直接设工作层会 131004），逐条执行并写 `workspace/reports/bulk_write_<utcstamp>.json`。调用方每 250 ms 轮询报告，**Gateway 超时不算失败**；返回 `commands_total/commands_ok/commands_failed/first_failure/histogram/waited_s/timed_out`，其中 `histogram` 是完成后经 INFO 读取的 `FEAT_HIST`（不是第二个脚本）。`dry_run=true` 只生成计划与脚本，不触发。

`dump_layer_features(job_name, step_name, layer_name, path='', timeout_s=30)` 由生成脚本在 get.exe 内执行 `info,out_file=<tmp>,units=mm,args=-t layer -e <job>/<step>/<layer> -d FEATURES -o feat_index`，把线/弧/焊盘/铜皮（含顶点）/文字记录写入 JSON（默认 `workspace/reports/features_<job>_<step>_<layer>.json`），只返回数量、种类和 bbox，原始记录不进入对话上下文。显式路径必须以 `.json` 结尾且位于仓库 workspace 或 `%TEMP%` 内（沿用控制台 `log_path` 策略，拒绝 `..`、目录、NUL/控制字符）。`read_batch_report(report_path)` 离线读取上述任一报告（不连接 Genesis、不返回原始记录），用于超时后补读结果，而不是重跑整批。

### Genesis 控制台 / CMD 回显监控（只读）

控制台监控在**子进程**中附着 Genesis 的 `get.exe` 控制台并读取命令回显，与本进程的 Gateway/Socket 通道无关；因此它**不需要**连接、不加 Genesis 操作锁，也不会因为某条命令卡住而失联。绝不建议在 MCP 进程内 `AttachConsole`：那会改变本进程的标准句柄并破坏 stdio 传输。

| 工具 | 作用 |
|---|---|
| `list_genesis_consoles()` | 枚举控制台窗口：pid、进程名、标题、是否像 Genesis；不连接 Genesis。 |
| `read_genesis_console(tail_lines=40, pid=None, title='', include_raw=False)` | 一次性快照最近命令回显（无状态）；`include_raw=True` 才返回原始行。 |
| `start_genesis_console_monitor(pid=None, title='', poll_ms=300, tail_lines=40)` | 启动后台采样子进程；`poll_ms` 100–10000。 |
| `genesis_console_monitor_status()` | 采样状态；不等待 Genesis 锁。 |
| `get_genesis_console_events(limit=50, since_seq=None, only_failures=False)` | 读取缓冲事件，非阻塞；`since_seq` 用于续读。 |
| `stop_genesis_console_monitor()` | 停止采样并回收子进程；可重复调用，服务退出时自动执行。 |
| `get_genesis_command_history(limit=20)` | 本进程最近 200 条 COM/AUX/INFO 应答（含状态码与错误描述），不加 Genesis 锁。 |
| `read_genesis_console_bridge(log_path='', limit=50, since_seq=None, only_failures=False, include_raw=False)` | 读取高完整性 tailer 写出的 JSONL 日志（日志桥）；`since_seq` 增量续读、`only_failures` 只看带控制台诊断的记录。 |
| `read_genesis_console_auto(tail_lines=40, pid=None, title='', log_path='')` | 推荐的统一入口：先直连，仅当完整性/权限拒绝时回退日志桥，并始终报告 `mode` 与原始 `direct_error`。 |

用法示例（只读、无需连接 Genesis）：

```text
list_genesis_consoles()
read_genesis_console(tail_lines=30)                 # 自动定位 get.exe 控制台
start_genesis_console_monitor(poll_ms=300)
get_genesis_console_events(limit=20, only_failures=True)
stop_genesis_console_monitor()
```

**安全边界**：控制台文本只是回显，不能证明命令是否真的改动了数据，也不能替代 INFO/FEATURES 回读；控制台缓冲区会回卷、按窗口宽度换行，`status` 可能缺失或被截断。判定写入结果请用 `run_genesis_info` 读回。`get.exe` 重启后 PID 变化，必须 `stop_genesis_console_monitor()` 后用新 PID 重新启动采样。控制台里的 `(<status>)` 只是回显值，不是 Genesis 返回码，记录中的 `ok` 恒为 `null`，不能当作成功/失败判据。在本机 Low 完整性解释器中读取会返回 `AttachConsole(...) failed (WinError 5)`；需要实时控制台时，应从 High 完整性解释器（例如 `C:\Python\Python38\python.exe`）或不在 Low 标记目录树中的 venv 启动 MCP 服务。

**低权限环境：日志桥**。本仓库 `.venv` 的解释器带 Low 完整性标签（从启动它的父进程继承），因此 `AttachConsole(get.exe)` 一律返回 `WinError 5`，它派生的子进程也继承同一令牌，换子进程没有用。解决办法是在管理员 Shell 里**人工启动一次**提升权限的 tailer：`start_console_tailer.cmd`（可加 `--pid <PID>`；脚本自己请求 UAC 提升）。tailer 附着 Genesis 控制台，把解析后的记录逐行追加到 `workspace/reports/genesis-console.jsonl`（JSON Lines，`genesis_console_bridge.DEFAULT_LOG_PATH`）；低权限的 MCP 服务只读这个文件，不需要任何控制台权限。之后用 `read_genesis_console_auto()` 读取：完整性拒绝时它自动回退到日志并保留 `direct_error`，`genesis_console_capture_status()` 不启动、不附着，只给出 `recommended_mode` 与一句 `next_step`。tailer 是独立外部进程，MCP 服务退出不会停止它，用 `start_console_tailer.cmd --stop` 干净停止。详见 [docs/console-monitor.md](docs/console-monitor.md)。

### 图形写入安全约定

每次写入前，Agent 必须向用户明确询问或确认 **Job、Step、目标图层**，不能根据当前窗口或历史会话猜测；如果用户没有提供任何一项，先询问，不执行写入。还应展示图形类型、坐标（mm）、尺寸或 symbol、极性以及全部预期操作，说明会打开 Job 和 Step、显示工作层并更改活动层及单位，可能改变界面上下文，且不能保证自动回滚。仅在用户针对这些具体目标和操作明确确认后才执行，修改目标或图形后需重新确认。

第三方接口中的 `set_work_layer()` 仅显示目标层，不能据其名称假定已发送 `work_layer`；执行器须显式设置并核验工作层及影响层；写入作用于所有影响层，单层或多层都必须严格等于用户确认的目标集合。

本机现场验证（Genesis 10.05、PID 由运行中的 `get.exe` 实例提供）确认：Gateway 目标必须使用 `%PID@hostname.hostname` 格式；`select_genesis_instance` 连接阶段不执行配置文件 PID 写入，避免锁定的用户配置阻塞 Gateway 启动。连接成功后，`run_genesis_info("-t root -d JOBS_LIST")` 已通过 Gateway 返回实际 Job 列表。随后通过 Gateway `script_run` 启动 Socket，Socket 也已成功读取同一 INFO 命令并正常断开。

本地 InCAM `set_group` 参考资料称它设置当前脚本的 group 上下文并使用 AUX；该资料不等于 Genesis 10.05 Gateway 协议规范。当前 Gateway 的 AUX 状态应答尚未核实，不能因空应答或旧状态推断绑定成功。

写入前还必须使用屏幕 OCR 辅助核对当前画面是否为用户指定的 Genesis Job、Step 和图层；OCR 结果可能漏读或误识别，不能代替 group、工作层和影响层的程序化核验。整屏可能包含其他应用及敏感信息，截图和识别应仅在用户授权的场景执行，且不应默认持久保存。整屏 OCR 工具为 `read_screen_ocr`，默认关闭；由操作者在 MCP 服务环境显式设置 `GENESIS_MCP_SCREEN_OCR=1` 后重启服务才能启用，并且每次截图仍须征得用户许可。支持已安装的 Windows OCR 语言，例如 `zh-Hans-CN`；截图在内存处理，但识别出的文字和位置会返回客户端，可能被会话、日志或模型服务保留。启用开关不是每次截图的人类授权凭证，仍需由可信客户端在每次捕获前取得明确许可；PowerShell 执行策略可能阻止脚本运行，项目不会自动绕过该策略。

`preview_feature_write` 和 `preview_multi_layer_feature_write` 只预览，不连接或写入。每种图形只接受明确支持的字段，未知字段会报错而非静默忽略；当前文本和 symbol 仅允许字母、数字、下划线、点、加号、减号，尚不支持空格和中文。圆径转换为微米整数 `r<直径>`；铜皮会检查重复顶点和非相邻边相交，但不保证通过所有 Genesis 几何校验。

`preview_bound_feature_write` 生成包含 PID、Job、Step、全部影响层、各图形实际命令和界面副作用的确定性清单与 SHA-256；摘要只是核对标识，不是授权。`write_bound_feature_plan` 要求对该清单明确人工确认，随后核对当前选择的 PID、Job/Step/图层，打开目标 Step 并采集 Gateway 上下文、Socket 工作层/影响层/单位和 OCR 画面，再执行清单中的圆、线、铜皮、文字或弧命令。写入后必须使用 INFO 立即读回并比较预期记录。工具不会保存、关闭或自动回滚 Job；没有现场验证过的版本、字体、复杂铜皮、多层异常及并发限制必须如实展示。

**未验证范围必须展示而不能伪称验证**：Genesis 各版本命令兼容性、任意文本字体/符号存在性、复杂铜皮轮廓、多个影响层现场写入、COM/Socket 中断后的恢复状态，以及与其他 Genesis 客户端或手工操作并发的竞态。预览清单会明确列出这些范围；它们不是已验证安全能力。

MCP 接口分为两层：**Gateway 是基础接口层**，用于连接 PID、INFO、Job/Step/Layer 查询以及一般 COM/AUX 操作；**Socket 是高级接口层**，仅当 Gateway 命令不支持、无法返回值或需要 Socket 服务脚本提供的能力时使用。Socket 必须先由 Gateway 通过 `COM script_run` 启动 Genesis 内部 Socket 服务，再连接本地 Socket；不能绕过 Gateway 直接假定 Socket 已存在。


使用任何依赖 Genesis Gateway 的 MCP 工具前，必须保持 Genesis 窗口显示且未最小化；最小化或不可交互桌面可能导致 Gateway/INFO 超时。`select_genesis_instance` 与会话访问入口会先进行屏幕 OCR 可见性检查；写入还要求目标 Job/Step 核对。OCR 捕获失败时工具拒绝操作，不应绕过检查。



1. Agent 调用 `check_python_environment` 并展示 Python 和依赖检查结果。
2. 用户输入 Genesis 安装目录（目录下需有 `misc/gateway.exe`）以及版本映射表中的版本。
3. Agent 调用 `configure_genesis`。服务验证目录、Gateway 和 JOB/STEP 地址映射，并根据该版本的内存地址列出匹配的运行实例。
4. 用户确认实例后，Agent 调用 `select_genesis_instance` 建立连接。

`configure_genesis` 返回 `instance_selection`：单个运行实例为 `auto_select`，多个实例为 `user_select`，没有实例为 `none_found`；显式传入 PID 时为 `user_provided`。即使只有一个实例，仍需调用 `select_genesis_instance` 建立实际会话，不会在配置阶段隐式连接。

在尚未确定安装路径时，可调用 `discover_genesis_installations()` 扫描常见的 `C:/genesis`、`C:/InCAM`、`D:/genesis` 和 `D:/InCAM` 根目录及其一级 `eNNN` 子目录。工具只接受存在 `misc/gateway.exe` 的候选；目录名 `e105` 推断为版本 `10.05`，不支持的版本会返回 warning，不会被静默选中。若存在多个候选，应由用户选择后再调用 `configure_genesis`。


## 完善项目后的可重复验收

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests
.\.venv\Scripts\python.exe -B scripts\verify_console_monitor.py --via-server
.\.venv\Scripts\python.exe -m py_compile server.py genesis_setup.py GenesisInterface\GenesisClasses.py
```

安装扫描验收：`discover_genesis_installations()` 对包含 `misc/gateway.exe` 的 `e105` 目录返回版本 `10.05`；不支持的目录版本返回 `warning`，不会静默选择。现场双层验收仍按既定流程执行：先选择 Gateway，运行 `INFO -t root -d JOBS_LIST`；需要高级能力时由 Gateway `script_run` 启动 Socket，再执行同一 INFO 并显式断开。


`configure_genesis(installation_path, version, pid=...)` 负责验证安装路径、版本和可选 PID，并保存配置，不建立 Gateway/Socket 服务会话。所有 Genesis 数据操作前，必须显式调用 `select_genesis_instance(pid, transport="gateway")` 建立 Gateway 基础服务。连接只做 PID 附着，不预设、不自动打开任何 Job。Socket 是高级服务，仅在 Gateway 命令不支持或无法返回值时，才调用 `select_genesis_instance(pid, transport="socket")`；它内部必须先经 Gateway `COM script_run` 启动 Genesis Socket 服务脚本，再连接本地端口。两种服务不可同时假定已连接。

建议只读流程：

1. `check_python_environment`；
2. `configure_genesis("C:\\genesis\\e105", "10.05")`，检查返回的当前运行实例；PID 每次启动可能改变；
3. 对确认的当前 PID 调用 `select_genesis_instance(pid, "gateway")` 建立基础服务；不在连接阶段传入或自动打开 Job；
4. 通过已连接的 Gateway/Socket 接口查询当前 Job，再按需查询 Step/Layer；
5. `run_genesis_info("-t root -d JOBS_LIST", "mm")`；
6. `disconnect_genesis`；
7. 重复 3–6，但将传输改为 `socket`。

上述流程只读查询和打开 Job；不保存、关闭或写入图形。Genesis 窗口应保持可见且未最小化。若 MCP 调用在 `check_python_environment` 即超时，问题位于 MCP 进程/stdio 启动链路，不是 Job、PID 或 INFO 查询，应先重载 MCP 服务并查看启动日志。


## Genesis 需求租期与连接生命周期

每项完整用户需求应使用 `begin_genesis_demand(pid, target_job=None)` 开始租期，并在查询、脚本执行、INFO/几何回读及结果汇总完成后，无论成功或失败都调用 `end_genesis_demand()`。租期内操作复用固定 PID 的 Gateway 并串行执行；不能同时开启第二个租期或切换 PID。MCP 不会自动判断对话边界，调用方负责包住 begin/end。

Gateway 是基础连接。Socket 只能在已有 Gateway 上临时启动、使用并清理，不能独立连接或覆盖 Gateway；INFO 仅在 Gateway 明确 unsupported 时允许 fallback，传输超时不能被 Socket 掩盖。脚本执行和可选 INFO/FEATURES 回读使用同一 Gateway root，并继续要求 draft 路径、人工确认及 SHA-256 校验。

状态查询不等待 Genesis 操作锁。Socket 建连/清理及 worker 等待有界；清理失败或超时视为 quarantine，停止后续命令并用 `disconnect_genesis()`/`end_genesis_demand()` 重试。仍失败时检查 Genesis 内部脚本退出状态，确认现场后再重载 MCP；不得自动结束 Genesis 主进程。

迁移：`configure_genesis`（配置）→`begin_genesis_demand`（每项需求建 Gateway）→查询/脚本/回读→`end_genesis_demand`。已有手工会话先 `disconnect_genesis`。重载服务后确认工具包含 begin/end，不要启动第二个并行 MCP 服务。

现场验收：Genesis 窗口保持可见；begin 后检查 Gateway/PID，租期内执行 `run_genesis_info("-t root -d JOBS_LIST")` 及经确认的脚本回读，end 后确认 `connected=false`、`quarantined=false`，再重复 begin/end 验证新租期。需要 Socket 时确认其结束后 Gateway 仍可用且 Socket 已清理。已验证范围包括状态查询非阻塞、清理隔离/重试、Gateway 选择、传输超时不 fallback、脚本与回读共用 root、操作串行；最终全量 unittest 168 项通过。未覆盖所有 Genesis 版本、跨进程并发及 Gateway 强制中断。



MCP 可结合 Genesis 当前现场数据辅助大模型编写脚本：先调用 `inspect_genesis_context` 获取 Gateway、PID 和进程级 Job/Step 观察，再读取 Job/Step、Layer、Matrix、FEATURES 和 INFO 摘要，由大模型在对话中分析并生成脚本草稿。默认脚本工作区为项目目录下的 `workspace/`，只允许在其中创建、读取和修改 `.py`、`.script`、`.txt` 文件；Genesis 安装目录脚本不由 MCP 默认修改。

推荐流程：现场读取 → 大模型结合现场信息分析并生成草稿 → 向用户说明脚本内容和影响 → 用户明确确认 → Gateway 执行 → INFO/FEATURES 回读验证并记录。

1. `begin_genesis_demand(pid, target_job=None)`：为一次完整用户需求建立 Gateway 租期；租期内完成现场查询、脚本执行和回读。
2. 调用现场查询、草稿工具和 `run_genesis_script`；涉及写入时先向用户展示目标和影响并取得明确确认。
3. `end_genesis_demand()`：需求完成后关闭 Gateway；清理失败会保留隔离状态，必须先人工确认 Genesis 状态再恢复。
4. Socket 只能在已有 Gateway 基础连接内短暂使用，操作结束立即清理；不能单独以 Socket 作为 MCP 基础连接。


同步 Genesis 工具在线程中执行，以免单个慢调用阻塞 MCP 事件循环；但 Genesis 操作仍由同一进程锁串行化，卡住的命令可能使其他 Genesis 命令等待，线程化不能取消或回滚命令。环境检查无需 Genesis 锁。控制台工具与 `get_genesis_connection_status` 一样不取 Genesis 操作锁。修改服务代码后须重新加载现有 MCP 服务，旧进程不会自动采用新代码。

OCR 保持启用且不自动绕过 PowerShell 执行策略。脚本位于移动磁盘时，RemoteSigned 可能要求签名；如遇签名错误，应由环境管理员按组织策略使用受信任的代码签名证书签署脚本或批准合规安装方式，再重新测试。不要将屏幕文字非空误认作 Genesis 窗口身份的可靠证明。

### 基础脚本工作区与离线验收

脚本工作区、`create_genesis_script_draft` 和 `read_genesis_script` 不要求连接 Genesis，可离线使用。最小验收：先创建一个 `scripts/draft/demo.py` 草稿，记录返回 SHA-256，再读取并核对内容及摘要；重复创建应报已存在，只有 `overwrite=true` 才替换。连接验收则需 `configure_genesis`、用户选定 PID、`select_genesis_instance(..., transport="gateway")`；本 MCP 服务每次重载后应重新连接。若连接/实例查询超时，离线工作区仍可用，但不能声称 Gateway 执行或现场回读已验收。执行时由助手先展示草稿全文、用户确认的 Job/Step 和预期影响，再传 `manual_confirmation=true`；该参数本身不是服务端的人类身份验证。


- `check_python_environment`：报告 MCP 当前 Python 解释器及必需包状态。
- `configure_genesis`：验证用户提供的 Genesis 路径和版本，并返回匹配实例。
- `compare_genesis_instance_context(pid, job_name, step_name)`：把用户指定的 Job/Step 与内存快照逐项比较。不一致表示未观察到指定的当前上下文；地址无效、窗口切换或读取失败也可能造成不一致，不能据此断言数据库里的 Job 必然未打开。
- `inspect_genesis_instance_context(pid)`：只读所选 PID 的配置地址，返回 Job/Step 快照。地址是进程级而非 group 映射，可能读取失败、变化或因版本布局不同不准确，不能单独证明窗口或影响层；重载 MCP 后可用。
- `discover_genesis_instances`：从运行中 `get.exe` 的实际可执行文件路径推断安装目录和版本，校验 Gateway 与 JOB/STEP 地址映射后读取实例；恰好一个时自动尝试 Gateway 连接，多个时返回候选 PID 供用户选择，零个时返回未发现状态。路径/版本无法可靠识别时要求配置，不猜测；不会自动切换已有的其他 PID 连接。
- `create_genesis_script_draft` / `read_genesis_script`：在项目 `workspace/` 内创建、覆盖（显式 `overwrite=true`）和读取草稿，返回 SHA-256。
- `run_genesis_script`：对工作区 `scripts/draft/` 下的 `.py`、`.script` 脚本，仅在调用方提供 `manual_confirmation=true` 后尝试通过现存 Gateway 运行 `script_run`；`expected_sha256` 可检测确认后的内容变化。注意：MCP 无法证明布尔确认来自真人，必须由助手在调用前向用户展示脚本和目标并取得明确同意。该工具不自动连接，不以 Socket 作为替代执行通道。
- `inspect_genesis_context`：读取 Gateway、PID 和可用的进程级 Job/Step 观察；不能证明当前编辑器 group。
- `analyze_genesis_context(job_name, step_name)`：只读汇总 Layer 和 Matrix rows，供大模型规划脚本；个别字段可能返回读取错误。
- `run_genesis_script` 可带 `readback_info_args` 和（成对提供的）`readback_job_name`/`readback_step_name`，可选 `readback_layer_names`、`readback_unit`，收集执行后 INFO 与 Layer/FEATURES 摘要到 `workspace/reports/`。执行、INFO 回读和几何回读使用同一 Gateway root；失败阶段会单独记录，回读是观测，不自动证明操作结果符合预期。
- Gateway 连接由 MCP 进程维护，调用间可复用；一项完整工作结束后须显式调用 `disconnect_genesis`。disconnect 幂等；清理未获确认时会隔离拒绝新命令，允许再次调用 disconnect 重试。状态工具不等待 Genesis 操作锁。Socket 只能在已连接 Gateway 之上临时启动、使用并清理，不能替换基础 Gateway；一次工具调用不能覆盖完整对话租期，客户端仍需在需求收尾时断开。
- `run_genesis_info`：通用原生 INFO 查询，例如 `args="-t root -d JOBS_LIST"`，`unit` 可为 `mm`（默认）、`inch` 或空字符串。返回 `raw_lines` 原始结果、`data` 可解析的赋值及 `warnings`；非赋值记录保留在原始结果中。INFO 错误会直接报告。
- `disconnect_genesis`：使用完毕后显式断开，Socket 模式发送 CLOSEDOWN 并等待本进程启动的脚本退出；若无法确认退出会报错。重复调用可安全处理。服务正常退出时也会尝试清理，但强制终止或进程崩溃不能保证清理，请确认 Genesis 恢复响应。
- `run_genesis_com`：执行任意原生 COM 指令；返回状态码、Genesis 错误描述、READANS 和 COMANS。
- `run_genesis_aux`：执行任意原生 AUX 指令；返回状态码、Genesis 错误描述、READANS 和 COMANS。
- `run_genesis_pause` / `run_genesis_mouse`：需要已连接 Socket 会话；交互提示可能阻塞，使用前请确保用户在 Genesis 界面旁。
- `analyze_genesis_cmd_log`：分析粘贴的 Genesis CMD 输出；读取安装目录 `all/errs/ALL_ERRS`，解释可识别的非零状态码。
- `list_genesis_consoles`：枚举控制台窗口（pid、进程名、标题、是否像 Genesis），不连接 Genesis。
- `read_genesis_console`：一次性读取最近命令回显（无状态、只读）；`include_raw` 控制是否返回原始行，失败返回 `ok: false` 与 `hint`。
- `start_genesis_console_monitor`：启动后台控制台采样子进程；`poll_ms` 100–10000。
- `genesis_console_monitor_status`：控制台采样状态；不等待 Genesis 操作锁。
- `get_genesis_console_events`：读取采样缓冲事件，非阻塞；`since_seq` 续读，`only_failures` 只保留带控制台诊断的记录。
- `stop_genesis_console_monitor`：停止采样并回收子进程，可重复调用。
- `get_genesis_command_history`：本进程最近 200 条 COM/AUX/INFO 应答，不加 Genesis 锁。
- `read_genesis_console_bridge`：读取高完整性 tailer 写出的 JSONL 日志；`since_seq` 增量、`only_failures` 只看带诊断的记录。
- `genesis_console_capture_status`：不启动、不附着，只做廉价检查并给出 `recommended_mode` 与 `next_step`。
- `read_genesis_console_auto`：先直连、仅在完整性拒绝时回退日志桥，并保留 `direct_error`；推荐的统一入口。
- `query_step_geometry`：自动发现或指定最多 100 个 Step 图层，一次汇总每层 FEATURES 和几何分析。

通用 COM/AUX 入口不需要逐条新增 MCP 工具，可覆盖 Genesis 原生命令。可能修改或删除 CAM 数据的命令必须先说明影响并取得用户明确确认。当前这是助手／客户端的行为约定，服务端无法独立验证聊天确认来源，也无法仅凭布尔值或 MCP elicitation 的接受响应证明是人类批准；客户端可能自动生成响应。不要把原生 COM/AUX 当成已经由服务端强制授权的安全写入口。

- `open_genesis_job`：打开现有 Job，并通过 Genesis 的 `is_job_open` 命令检查实际打开状态。
- `list_jobs`：直接运行一次 `INFO -t root -d JOBS_LIST` 并返回 Job 名称；不构造每个 Job 的对象，适用于快速查看 Job 清单。
- `get_job_info`：Job 状态、Steps、Matrix 信号层和钻孔层。
- `get_step_info`：Step 图层、网络及 INFO 返回的未按编辑器原点调整的轮廓限界（mm）；当前编辑器单位暂不返回，需经验证的编辑器组后才能提供。
- `read_layer_features`：读取带索引的 FEATURES 原始行，并统计可识别图元头；支持 `all`、`selected`、`break_sr`。
- `analyze_layer_features`：解析线、焊盘、弧的基础坐标及符号，并尽力解析文字和铜皮直线轮廓；保留原始记录并对不确定内容发出警告。坐标和角度为 INFO 原生输出，不承诺无损重建。
- `get_layer_info`：图层类型、属性和 Feature 统计。
- `get_copper_area`：计算铜面积。
- `get_exposed_copper_area`：计算防焊开窗暴露铜面积。
- `export_job_archive`：导出 Job 为 TGZ；默认拒绝覆盖已有文件，需显式确认 `overwrite=true`。

Genesis Wrapper 使用进程级共享通信状态，因此所有工具通过同一把锁串行执行。面积计算会打开 Step，并在结束时清理选择/影响状态。先在测试 Job 上验证版本、层名和结果，再用于生产数据。

Socket 模式通过 Gateway 在目标 Genesis 内运行服务脚本，本机曾验证正常退出；但异常启动清理和本地连接认证仍有风险，用户要求保留此模式。固定端口检查存在竞态，不能证明连接对象是本次启动的脚本；本地恶意进程可能接收命令或环境数据。仅在可信本机使用。清理不确定时停止操作；当前进程会保留隔离状态，重复断开不能自动解除。请检查 Genesis，由用户自行决定是否重启 Genesis；确认内部脚本已退出后再重启 MCP 服务，绝不自动结束 Genesis 主进程。Gateway 命令也可能阻塞，现有通信尚无可靠的单条命令超时和跨进程互斥。

运行离线测试：在项目目录执行 `.venv\Scripts\python.exe -m unittest discover -s tests -v`。测试不连接 Genesis。

当前实例读取通过 Windows 进程内存访问，需要本机权限允许读取 Genesis 进程；Linux 实例发现尚不支持。Genesis 版本和地址均来自随包提供的 `GenesisAddress.py` 映射表。

## 文档与参考资料

| 路径 | 内容 |
|---|---|
| [docs/genesis2000-info-variables.html](docs/genesis2000-info-variables.html) | Genesis INFO 内定变量中文整理版：实体/数据类别/参数/选项对照表、变量速查、勘误与现场补充（可离线打开、可打印） |
| [docs/genesis-mcp-technical-design.docx](docs/genesis-mcp-technical-design.docx) | 技术设计与接口说明 |
| [docs/README.md](docs/README.md) | 文档目录说明，以及未随仓库公开的第三方资料清单 |
| [genesis_info_catalog_data.py](genesis_info_catalog_data.py) | INFO 目录数据源（供 `info_catalog` 工具与校验使用） |

> 第三方版权文档（原书手册 PDF、Gateway 厂商文档）与内部参考代码未随本仓库公开；`genesis_info_catalog_data.py` 中的目录已覆盖日常查询所需内容。

## 许可证

本项目源代码采用 **MIT License**（见 [LICENSE](LICENSE)），Copyright (c) 2026 Soulsilent；第三方商标与资料声明见 [NOTICE](NOTICE)。

许可范围仅限本仓库源码。Genesis CAM 是厂商的商业产品；本仓库不分发任何厂商文档、手册或内部资料，`genesis_info_catalog_data.py` 中的目录是为互操作而整理的事实性摘要。





