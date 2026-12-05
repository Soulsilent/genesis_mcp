# Genesis 控制台 / CMD 回显监控（只读）

本页说明如何只读地读取 Genesis `get.exe` 控制台的屏幕缓冲区，把 `*******COMMAND ...` 命令回显流（也就是“状态栏 / 命令返回信息”）通过 MCP 工具暴露出来，并给出记录结构、状态码口径与排查方法。

控制台监控走的是**独立于 Gateway/Socket 的通道**：不连接 Genesis、不取 Genesis 操作锁、不需要先 `select_genesis_instance`。工具在客户端显示为 `mcp__genesis-cam__<name>`，本文用不带前缀的短名。其他工具见 [README](../README.md)，文档清单见 [文档目录](README.md)。

## 为什么需要它

`run_genesis_com` / `run_genesis_aux` 的返回值是**那一次调用自己的结构体**（`channel`、`transport`、`command`、`status`、`success`、`error_description`、`readans`、`comans`）。它能回答“我发出的这条命令返回了什么”，但控制台里还有它不含的内容：

- 回显头与时间码 `*******COMMAND    04Dec2026.193906.183 GFX 15852 1 03.05(187654)(05) Windows`，以及紧跟在命令后的括号返回码 `disp_on (-1)`；
- Genesis 内部脚本打印的输出（`script_run` 启动的脚本写到 stdout 的内容）；
- **不是 MCP 发出的命令**：用户从菜单/界面触发、或其他脚本发出的命令（`disp_on`、`origin_on` 一类），MCP 侧没有对应返回值；
- 命令已经回显、但调用侧超时或通道失效时，返回值可能缺失并标 `transport_lost`，而回显仍留在控制台上。

所以“监视”和“调用”是两条互补的通道：

| 通道 | 由谁发起 | 需要连接 Genesis | 能回答 |
|---|---|---|---|
| 调用：`run_genesis_com` / `run_genesis_aux` / `run_genesis_info` | MCP 进程 | 是，且取 Genesis 操作锁 | 我发出的这条命令返回了什么 |
| 监视：本页的 `*_genesis_console*` 工具 | 短命采样子进程 | 否 | 控制台上打印了什么，包括我没发出的命令 |

## 原理与安全边界

采样在**短命子进程**里完成。子进程按 Win32 序列 `FreeConsole()` → `AttachConsole(pid)` → `CreateFile("CONOUT$")` → `GetConsoleScreenBufferInfo` → `ReadConsoleOutputCharacterW` 轮询屏幕缓冲区，用“以光标为锚的滑动窗口”比较前后两次快照，只把新增行交给父进程。全程只读。

**绝不能在 MCP 服务器进程里 `AttachConsole`**：一个进程同一时间只能属于一个控制台，附着会改掉本进程的控制台关联与标准句柄；而 stdio 就是 MCP 的传输本体，一旦被摧毁，所有工具会一起失效。因此只有子进程附着，并且：

- `stdin=DEVNULL`，`stdout`/`stderr` 写临时文件，以 `CREATE_NO_WINDOW` / `DETACHED_PROCESS` 启动——子进程不继承、也不捕获服务器的 stdio（与 [process_context_reader.py](../process_context_reader.py) 同一模式；受限父进程可能被拒绝使用匿名管道，所以不用管道）；
- 不注入按键、不调用 `WriteConsoleInput`、不向 Genesis 发命令：它是观察者，不驱动 Genesis；也不取 Genesis 操作锁（与 `get_genesis_connection_status` 同一口径）——控制台采样是 OS 层读取，与 `_genesis_lock` 保护的传输状态无关，如果拿锁，“某条命令卡住”时连诊断都做不了。

> 注意：控制台文本**不构成数据改动证据**。它与本仓库对回读的一贯口径一致——回读是观测，不自动证明操作结果符合预期；回显只能证明某条命令被打印过，不能证明写入已落盘，也不能证明作用于哪些图层或影响层。判定写入结果请用 `run_genesis_info` / FEATURES 读回。

## 工具

| 工具 | 用途 | 关键参数 | 返回要点 |
|---|---|---|---|
| `list_genesis_consoles()` | 枚举控制台窗口 | 无 | `console_count`、`consoles[]`（`pid`、进程名、标题、`is_genesis`）；不连接 Genesis |
| `read_genesis_console(tail_lines=40, pid=None, title='', include_raw=False)` | 一次性快照，无状态 | `tail_lines` 1–200；`pid` / `title` 用于定位；`include_raw` 控制是否带原始行 | `records[]`（每条带 `source`）；`include_raw=False` 时每条记录不含 `raw`；附“文本不是数据证据”的 `warning` |
| `start_genesis_console_monitor(pid=None, title='', poll_ms=300, tail_lines=40)` | 启动后台采样 | `poll_ms` 100–10000，决定缓冲读取的延迟下限 | 启动结果；之后用状态工具确认 |
| `genesis_console_monitor_status()` | 查询采样状态 | 无 | `running`、`pid`、`alive`；PID 已退出时给出 `next_step` |
| `get_genesis_console_events(limit=50, since_seq=None, only_failures=False)` | 非阻塞读取缓冲事件 | `limit` 1–200；`since_seq` 续读；`only_failures` 只看 `has_error is True`（Genesis 在该记录后打印了控制台诊断） | 记录列表；`seq` 只在监视缓冲内可比 |
| `stop_genesis_console_monitor()` | 停止采样并回收子进程 | 无 | 可重复调用；服务退出时自动执行 |
| `get_genesis_command_history(limit=20)` | 本进程的 COM/AUX 应答历史 | `limit` 1–200，越界抛 `ValueError` | **列表**（不是字典），旧→新，最后一条最新；每条含 `channel`、`command`、`status`、`success`、`error`、`error_description`、`readans`、`comans` |

校验在工具层完成，越界直接抛 `ValueError`，不静默截断：`pid` 为正整数，`title` 最多 256 字符且不含 NUL/换行，`since_seq` 为非负整数，`include_raw` / `only_failures` 为布尔值。脚本作者可以跳过 MCP 直接用模块级 API：`snapshot()`、`monitor_status()`、`start_monitor()`、`events()`、`stop_monitor()`、`parse_records()`、`analyze_records()`、`load_error_catalog()`、`describe_status()`。`genesis_console.py` 保持 Python 3.8 兼容（Genesis 侧脚本常用 3.8），导入它不会拉起 FastMCP，也不会加载现有工具。

低权限环境另有三件日志桥工具：`read_genesis_console_bridge`、`genesis_console_capture_status`、`read_genesis_console_auto`，见下一节。

## 低权限环境：高完整性日志桥

**一句话原理**：`AttachConsole` 要求调用方完整性级别不低于控制台属主；本仓库 `.venv` 解释器带 Low 标签（其子进程继承同一令牌），附着 `get.exe` 只会得到 `WinError 5`。日志桥把“附着”移到一个由人手动启动的**高完整性 tailer**，它把解析后的记录写成 JSON Lines 文件，低权限的 MCP 服务只读该文件。

一次性启动（管理员 PowerShell/CMD，脚本自行请求 UAC 提升）：

```text
start_console_tailer.cmd                 # 自动挑第一个 get.exe 控制台
start_console_tailer.cmd --pid 15852     # 指定 PID
start_console_tailer.cmd --stop          # 干净停止（创建 <log>.stop）
```

日志固定写到 `workspace/reports/genesis-console.jsonl`（`genesis_console_bridge.DEFAULT_LOG_PATH`），读取端不需要任何控制台权限。格式要点：一行一个 JSON 对象，`seq` 单调递增（tailer 重启后从最后一行续号）、`ts_utc` 是写入时间、`source` 恒为 `bridge`，其余字段就是 `parse_records` 的 schema；`ok` 恒为 `null`（括号值不是 Genesis 返回码），`raw` 超过 4096 字符会截断并标 `truncated`。

**增量读取**：先读一次记下 `last_seq`，下次作为 `since_seq` 传回，只取新增记录。

```text
read_genesis_console_bridge(limit=50)                     # 返回 last_seq
read_genesis_console_bridge(limit=50, since_seq=128)      # 只要 128 之后的
read_genesis_console_bridge(only_failures=True)           # 只看带控制台诊断的记录
```

**推荐入口**是 `read_genesis_console_auto(tail_lines=40, pid=None, title='', log_path='')`：先尝试直连，只有完整性/权限拒绝（`WinError 5`、`ERROR_ACCESS_DENIED`、`AttachConsole`）才回退日志，并始终报告 `mode` 与原始 `direct_error`；其它失败仍是 `mode='direct'`，不会被过期日志掩盖。`genesis_console_capture_status(log_path='')` 不启动 tailer、不附着控制台，只用廉价检查（导入 `genesis_console`、`list_consoles()` 枚举窗口、探测日志文件、上次直读结果）给出 `recommended_mode` 与一句 `next_step`。

**与直连模式的区别**：直连读当前屏幕缓冲区，无状态、不落盘，需要 High 完整性解释器；日志桥读文件，任何权限都能读，但只覆盖 tailer 启动之后打印的内容，且依赖人保持 tailer 窗口运行。

**失败排查**：先调用 `genesis_console_capture_status()`。`bridge.exists=false` 表示 tailer 没启动或日志路径不同（`start_command` 给出实际命令与路径）；`age_note` 提醒超过 3 个轮询周期没有新行——可能只是 Genesis 没打印新命令，也可能是 tailer 已停；tailer 窗口退出码 2 表示附着失败（窗口未提升权限）、3 表示日志不可写。停止 tailer 用 `start_console_tailer.cmd --stop`，不要按名字杀进程。

## 记录结构

| 字段 | 含义 |
|---|---|
| `seq` | 记录序号；**只在同一来源内递增可比**。`snapshot` 与 `monitor` 各自编号，不能跨来源比较，也不能用 `since_seq` 混用。 |
| `timestamp` | 采样并解析到该记录的时间。回显头自带的 `04Dec2026.193906.183` 时间码保留在 `raw` 里，两者不必相同。 |
| `pid` | 控制台所属进程的 PID。Genesis 重启后旧值会过期，用 `alive` 判断。 |
| `version` | 回显头中的版本/构建标记，属于回显自报字段，不是安装目录版本。 |
| `command` | 命令文本（已去掉括号返回码）。 |
| `status` | 括号内的返回码；折行、截断或尚未打印时为 `None`。 |
| `ok` | `status == 0` 的布尔判定；`status` 缺失时为 `null`，**不可当作成功**。 |
| `error_description` | 用 `ALL_ERRS` 翻译的状态说明；查不到或目录未加载时给出“未知”说明，不臆造。 |
| `extra_lines` | 归属该命令但无法并入 `command` / `status` 的附加行：脚本输出、续行、没有状态码的行。 |
| `raw` | 采样到的原始控制台行；一次性快照需 `include_raw=True` 才返回。 |
| `source` | `snapshot` 或 `monitor`，标明记录来自哪条通道。 |

**折行记录已被重组**：控制台在窗口宽度处硬折行，解析时按回显头把续行拼回一条逻辑记录，所以 `command` 可能比屏幕上看到的更长。反过来，缓冲区回卷导致起始行已经消失的记录**无法恢复**，只能落到 `extra_lines` 或直接缺失；请求的尾部超出子进程可读范围时返回 `truncated: true`。

> 注意：同一条命令可能在 `read_genesis_console` 与监视缓冲里各出现一次——两条通道独立采样、`seq` 起点不同，这不是重复故障。去重请按 `source` + `command` + 大致时间，不要按 `seq` 合并。

## 状态码解读

- `0`：成功；负数（如 `-1`）：命令级失败——命令无效、参数不被接受，或当前状态不允许，界面命令常见这种返回（`disp_on (-1)`）。
- 正数：Genesis 错误码区间，例如 `1012000 Internal Error`、`264008`、`112111 Export directory does not exist or not writable`。
- 特殊：`10004`（`Script exited`）——`script_run` 对“正常结束”和“脚本抛异常”都返回它，状态码本身无法区分成败，必须回读确认。

状态描述来自安装目录的 `C:\genesis\e105\all\errs\ALL_ERRS`（即 `<installation>\all\errs\ALL_ERRS`，latin-1 编码，每行形如 `$cmd $1012000 Internal Error`）。`load_error_catalog()` 接受安装根目录或该文件路径，返回 `dict[int, str]`；文件缺失或不可读时返回空目录而**不抛异常**。当状态码不在目录中时，`describe_status()` 返回类似“Genesis error code N was not found in the loaded ALL_ERRS catalog.”的说明；目录整体不可用时给出“描述不可用”的说法。这与 `analyze_genesis_cmd_log` 的输出口径一致。

> 口径：宁可报“未知”，也不要断言失败。查不到描述不等于命令失败，也不等于成功；同一数字在不同上下文含义可能不同，不要凭数值大小推断严重性。

## 典型工作流

### 一次性看最近回显

```text
list_genesis_consoles()
read_genesis_console(tail_lines=30)
read_genesis_console(pid=15852, tail_lines=50, include_raw=True)
```

不传 `pid` / `title` 时自动挑一个“看起来像 Genesis”的控制台（判定依据：缓冲区里同时出现 `\*+COMMAND` 与 `ddMmmYYYY` 形式的时间码）。`pid` 优先于 `title`。标题和进程名只是观察：标题像 Genesis 不代表该控制台属于 `get.exe`。用 `title` 定位前，先从 `list_genesis_consoles()` 抄下实际标题。

### 开监视跑长任务，再取事件

```text
start_genesis_console_monitor(poll_ms=300)
get_genesis_console_events(limit=50)                  # 看全部
get_genesis_console_events(limit=50, since_seq=120)   # 只要 120 之后的
get_genesis_console_events(only_failures=True)        # 只看 has_error is True
stop_genesis_console_monitor()
```

`since_seq` 只对监视缓冲有效：把上一次拿到的最后一条 `seq` 传回去即可增量续读。`poll_ms` 越小越及时，采样子进程也更忙；长任务用默认 300 ms 通常足够。脚本里可以这样循环：

```python
import genesis_console
cursor = None
while task_running:
    batch = genesis_console.events(limit=200, since_seq=cursor)
    records = batch.get('records', [])
    for record in records:
        print(record['seq'], record['command'], record['status'])
    if records:
        cursor = records[-1]['seq']
```

### 与 MCP 自己的命令历史对照

```text
run_genesis_com("<命令文本>")
get_genesis_command_history(limit=5)    # 这条命令在本进程历史里的记录
get_genesis_console_events(limit=20)     # 控制台回显，含 MCP 没发的命令
```

`get_genesis_command_history` 覆盖**本 MCP 进程**最近 200 条 COM/AUX 应答，能证明“这条命令是某次工具调用发出的”；控制台事件覆盖“控制台打印过什么”，包括不是 MCP 发出的命令。两者按命令文本和出现顺序配对。

> 注意：只有经 `run_genesis_com` / `run_genesis_aux` 执行并**已返回**的命令会进入历史。`run_genesis_info` 不进入该历史；卡住的命令也不会进入（追加发生在返回之后），但它的回显可能已经在控制台上——这正是两条通道互补的地方。

### 与粘贴日志分析的分工

| | `analyze_genesis_cmd_log` | 控制台监控 |
|---|---|---|
| 输入 | 粘贴的 CMD 文本，最多 200,000 字符 | 实时屏幕缓冲区 |
| 需要配置安装目录 | 是（读该安装的 `ALL_ERRS`） | 否；状态描述用 `load_error_catalog()` 取同一份目录 |
| 输出 | `failures[]`（`line`、`command`、`status`、`description`、`context` 前后各 2 行）、`catalog_loaded`、`catalog_path` | 有界事件记录（`seq`、`pid`、`source`…） |
| 适用 | 别的机器、历史 `.log`、报告里贴来的日志 | 本机正在发生的事 |

两者共用同一套 `ALL_ERRS` 行解析口径，同一行文本在两边应得到相同的描述。

## 故障排查

| 现象 | 原因 | 处理 |
|---|---|---|
| `list_genesis_consoles()` 里没有 `get.exe` | 该进程没有自己的控制台、窗口被隐藏/最小化，或受限令牌限制了窗口枚举 | 先 `discover_genesis_instances()` 取 PID，再 `read_genesis_console(pid=<PID>)`；确认 Genesis 窗口可见 |
| `AttachConsole` 失败 | 目标 PID 已退出、没有控制台，或权限不足（常见 `ERROR_ACCESS_DENIED`） | 确认 PID 存活后重试一次；不要循环重试；`get.exe` 重启后 PID 会变 |
| 监视突然没有新记录 | Genesis 重启，PID 已变，采样仍指向旧控制台 | 看 `genesis_console_monitor_status()` 的 `alive` / `next_step`；`stop_genesis_console_monitor()` 后用新 PID 重启采样 |
| 记录变少或开头缺失 | 控制台清屏或缓冲区回卷；请求的尾部超出可读范围 | 正常现象，无法补回；`truncated: true` 表示本次只拿到一部分，需要完整时间线就提前开监视 |
| 状态码全是 `null` | 返回码尚未打印，或折行把 `(status)` 截断 | 用 `since_seq` 稍后续读；不要因为缺状态就判定失败 |
| 客户端看不到新工具 | 工具清单在握手 / `tools/list` 时下发，运行中的服务不会热更新 | 重连或重启 MCP 服务（DSH：设置 → MCP → 重启）；旧进程不会自动采用新代码 |

监视器残留 `python.exe` 子进程时，按父进程 PID 清理：`Get-CimInstance Win32_Process | Where-Object ParentProcessId -eq <MCP_PID> | Select-Object ProcessId,Name`。

## 来源与许可

实现思路与移植来源是用户提供的参考项目 `C:\Users\Administrator\Documents\deepseek-harness\default-workspace\genesis-console-monitor\GenesisConsoleTail.py`（无第三方依赖的独立控制台 tail 工具）。本项目按仓库许可证移植其核心做法：

- Win32 调用序列 `FreeConsole` / `AttachConsole` / `ReadConsoleOutputCharacterW` 与 `CONOUT$` 读取；
- “光标 + 滑动窗口”的快照 diff（只输出新增行）、用 `\*+COMMAND` 加 `ddMmmYYYY` 时间码识别 Genesis 控制台，以及 `(status)` 记录形态与 `*******COMMAND` 回显头。

参考实现的命令行形态（`--list`、`--once --tail`、`--worker`、`--log`，以及“父进程转显子进程 stdout”的交互模式）没有搬过来：在 MCP 里由短命采样子进程、有界环形缓冲和工具接口代替。实现只用标准库 `ctypes`，**不导入 `psutil`**——README 中记录过现场实测：本进程导入 psutil 后会失去读 `get.exe` 内存的权限，且该限制会被子进程继承。

许可：本仓库源码采用 MIT License（`Copyright (c) 2026 Soulsilent`，见 [LICENSE](../LICENSE)），第三方商标与资料声明见 [NOTICE](../NOTICE)。移植部分按本仓库许可证收录。

## 限制

- 仅支持 Windows 经典控制台（窗口类 `ConsoleWindowClass`）；Windows Terminal 页签、ConPTY 伪控制台不适用。
- 依赖屏幕缓冲区的保留量：缓冲区行数是控制台属性，`cls`、清屏或回卷都会丢历史，且**丢了不能补**。
- 轮询粒度：`poll_ms` 下限 100 ms；两次采样之间屏幕滚动超过滑窗宽度时，中间行会缺失。
- 不是审计日志：内存态、有界、不落盘、无防篡改，服务重启即清空，不适合当作合规记录。
- 只观测，不证明数据改动；任何写入仍须用 `run_genesis_info` / FEATURES 回读确认。控制台文本可能包含 Job 名、路径等现场信息，会随工具结果返回客户端并可能被会话或日志保留，只在授权场景采集。
