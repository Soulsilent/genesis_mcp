# 发布流程（Releasing）

本仓库对外有**三种产物**，版本号统一（当前 `1.2.0` / tag `v1.2.0`）：

| 产物 | 位置 | 用途 |
|---|---|---|
| 源码仓库 | GitHub `Soulsilent/genesis_mcp` | 开发者源码、Issue、Release 附件 |
| DSH 插件包 | `F:\PY\PY\genesis_MCP\plugin-bundle\dsh-mcp-genesis-cam\` | 装进 DeepSeek Harness（纯配置 bundle，`link:` 引用） |
| AgentPlugins 包 | 由仓库打成 zip | OpenHands / agentplugins 规范的 MCP 包（`plugin.json` + `mcp.json`） |

## 0. 版本一致性检查

发布前确认四处版本相同，否则会出现"装了新包但显示旧版本"：

```powershell
Select-String -Path pyproject.toml,plugin.json -Pattern '^version|"version"'
Get-Content F:\PY\PY\genesis_MCP\plugin-bundle\dsh-mcp-genesis-cam\package.json -Raw |
  ConvertFrom-Json | Select-Object name,version
```

## 1. 发布前质量闸门

```powershell
cd F:\PY\PY\genesis_MCP\genesis_mcp
.\.venv\Scripts\python.exe -m unittest discover -s tests          # 必须全绿
.\.venv\Scripts\python.exe -c "import server; print(len(server.mcp._tool_manager.list_tools()))"  # 56
python -m py_compile server.py genesis_console.py genesis_console_bridge.py
```

## 2. GitHub Release

```powershell
cd F:\PY\PY\genesis_MCP\genesis_mcp
git add -A
git commit -m "release: v1.2.0"
git push origin main
git tag -a v1.2.0 -m "v1.2.0"
git push origin v1.2.0
gh release create v1.2.0 --title "v1.2.0" --notes-file ..\release-notes.md `
  ..\plugin-bundle\dsh-mcp-genesis-cam-1.2.0.zip `
  ..\plugin-bundle\genesis-cam-mcp-1.2.0.zip
```

撤销：`gh release delete v1.2.0 --yes` 且 `git push origin :refs/tags/v1.2.0`。

## 3. npm 发布（DSH 生态的一行安装通道）

包名 `dsh-mcp-genesis-cam`，注册表已确认**未被占用**。

```powershell
npm login                      # 需要账号 + 2FA，一次性
cd F:\PY\PY\genesis_MCP\plugin-bundle\dsh-mcp-genesis-cam
npm publish --dry-run          # 先看打包清单，不发
npm publish --access public    # 真正发布
npm view dsh-mcp-genesis-cam version   # 验证
```

注意：
- `package.json` 中**不能有** `"private": true`（已移除）。
- 发布内容由 `files` 决定：`cordis.patch.yml`、`locale/*.json`、`docs`、`icon.svg`；不含 Python 代码（插件是纯配置 bundle，代码仍在用户机器上）。
- 别人安装后，插件在 **Plugins** 里显示为一个 MCP 连接行；工具前缀 `mcp__genesis-cam__`。
- 撤销：`npm unpublish dsh-mcp-genesis-cam@1.2.0`（24 小时内可无限制撤回）。

## 4. AgentPlugins 包

```powershell
cd F:\PY\PY\genesis_MCP
Compress-Archive -Path (Get-ChildItem genesis_mcp -File | Where-Object {
    $_.Name -in 'plugin.json','mcp.json','README.md','LICENSE','NOTICE','pyproject.toml' } |
  ForEach-Object { $_.FullName }) -DestinationPath plugin-bundle\genesis-cam-mcp-1.2.0.zip
```

该包依赖 `uv run --project ${PLUGIN_ROOT} genesis-cam-mcp`；接收方需要 `uv`。仓库不含 `uv.lock`（已按维护决定移除），首次运行会重新解析依赖。

## 5. 发布说明要点（release-notes.md）

建议包含：
- 新增：控台命令回显监视（直连 + 高完整性日志桥）、五元素写入（含整圆、属性块、中文文字）
- 语义约定：控台括号值不是返回码（`ok` 恒为 `null`）；`only_failures` 按 `has_error`
- 已知限制：venv 解释器为 Low 完整性时需 `start_console_tailer.cmd`；`read_log` 无文件大小上限；14 个旧测试模块未恢复
- 升级提示：重装插件或重启 DSH 后新工具才可见
