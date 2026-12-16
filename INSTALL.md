# 安装与接入说明（交付包）

本包把「DSH 的 Spirent TestCenter 测试助手」接入接收方的 **Windows 版 DeepSeek Harness（DSH）桌面客户端**：
一个名为 `stc` 的原生 stdio MCP 服务 + 一个 `testcenter` Skill + 一个名为 **TestCenter** 的会话预设。

按本文第 1–3 节完成后，在 DSH 新建会话时选 TestCenter 预设，即可用自然语言做离线配置与已开放台架的真机测试。

---

## 1. 前置条件

| 项目 | 要求 | 说明 |
| --- | --- | --- |
| 操作系统 | Windows 10/11 x64 | TestCenter 无其他平台版本 |
| DeepSeek Harness | 桌面版 0.2.2（本包在 `0.2.2-rc.1` 验证） | 需自带 `@deepseek-ai/dsh-base` 及 `dsh-mcp-client`、`dsh-agent-preset`、`dsh-tool-skill`、`dsh-tool-ask-user` 等插件；版本过旧会导致预设无法加载 |
| Spirent TestCenter | 5.18 x64，含 **Automation Tcl** 与 **HltAPI** | 商业软件，**不在本包内**，由使用方自备安装介质与授权 |
| Tcl 扩展 | TclX 8.6（x64 构建）、tDOM 0.9.6、Tcllib（Magicsplat 8.6.18-1.18.0 x64 提供） | 构建与安装步骤见包内 [docs/vendor-runtime.md](docs/vendor-runtime.md) |
| Python | 3.10 x64 或更高（验证版本 3.10.11） | 不支持 32 位 |
| 网络 | 可访问 PyPI 或内网镜像 | 离线机器请预先准备 `mcp`、`python-docx`、`pillow` 的 wheel |
| 磁盘 | 约 100 MB（源码 + 依赖 + 运行产物） | |

> 即使只做**离线配置**，也必须完成 TestCenter 与 Tcl 扩展安装：离线导出走真实的 `sth::connect -offline 1`。

## 2. 包内结构

解压得到 `project/`，其根目录含 `pyproject.toml`。关键内容：

- `src/spirent_mcp/`：MCP 服务（10 个 `stc_*` 工具、Tcl 桥、报告与判定）
- `dsh/testcenter/`：Skill 正文与参数表；`dsh/skill.mjs`、`dsh/tool-scope.mjs`：DSH 插件模块
- `config/labs.json`：台架定义（四口 `offline-demo` 与八口 `offline-8`，均离线）
- `capabilities/`：TestCenter 5.18 原生 API 目录与命令白名单快照
- `scripts/register_dsh.py`：一键注册脚本
- `docs/`、`tests/`：说明、历史验收证据与回归测试

## 3. 安装步骤（PowerShell）

以下命令把项目放在 `C:\spirent-stc-mcp`；路径可换，但建议使用**不含空格和中文的固定路径**，不要放在 Temp 或 OneDrive 同步目录（运行时会持续写 `output/`）。

### 3.1 解压并进入项目根目录

```powershell
Expand-Archive .\spirent-stc-mcp-delivery-20261204.zip -DestinationPath C:\
Rename-Item C:\project C:\spirent-stc-mcp
Set-Location C:\spirent-stc-mcp
```

### 3.2 建立 Python 环境并安装服务

```powershell
py -3.10 -m venv .venv
.\.venv\Scripts\python -m pip install --upgrade pip
.\.venv\Scripts\python -m pip install -e ".[dev]"
```

- 使用**可编辑安装**（`-e`）。注册脚本会优先使用 `<项目>\.venv\Scripts\python.exe`；服务以隔离模式（`python -I`）启动，未安装的包不能靠 `PYTHONPATH` 兜底。
- `[dev]` 只额外安装 `pytest`/`ruff`，用于第 4 节自检；不需要自检时可用 `pip install -e .`。

### 3.3 准备 TestCenter Tcl 运行时

1. 确认已安装 Spirent TestCenter 5.18 x64（含 Automation Tcl 与 HltAPI），安装器会写入注册表
   `SOFTWARE\Spirent Communications\Spirent TestCenter x64\5.18`。
2. 按 [docs/vendor-runtime.md](docs/vendor-runtime.md) 获取/构建 TclX 8.6（x64）与 Magicsplat Tcl 8.6.18。
3. 安装并检查（路径按本机实际位置替换）：

```powershell
.\.venv\Scripts\python -m spirent_mcp.vendor_runtime install `
  --tclx C:\stc-deps\packages\tclx8.6 `
  --tclx-license C:\stc-deps\tclx\license.terms `
  --magicsplat C:\stc-deps\magicsplat\Tcl8.6
.\.venv\Scripts\python -m spirent_mcp.vendor_runtime check
```

`check` 成功时输出 JSON，关键字段应为：`"ok": true`、`versions.tcl = 8.6.10`、`versions.SpirentTestCenter = 5.18`、
`versions.SpirentHltApi = 5.18`、`versions.Tclx = 8.6`、`versions.tdom = 0.9.6`、`session = "loopback"`。
失败时用 `check --packages-only` 区分“解释器/Tcl 扩展问题”与“TestCenter 会话问题”，详细错误见
`%TEMP%\SpirentSTCMCP\vendor-check.log`。

### 3.4 注册到 DSH 配置（profile）

先备份目标 profile 的补丁文件：

```powershell
$profileDir = "$env:USERPROFILE\.dsh\profiles\desktop"
Copy-Item "$profileDir\cordis.patch.yml" "$profileDir\cordis.patch.yml.bak-before-stc" -ErrorAction SilentlyContinue
```

> **确认 profile**：桌面版默认使用 `desktop`。在 DSH 任意会话的终端里执行 `$env:DSH_PROFILE_DIR`
> 可看到当前 profile 的真实目录；若使用其它 profile，把它传给 `--profile`。

```powershell
.\.venv\Scripts\python scripts\register_dsh.py --profile $profileDir
```

脚本只维护 `cordis.patch.yml` 中由它自己拥有的
`# BEGIN TESTCENTER OFFLINE DESKTOP` … `# END TESTCENTER OFFLINE DESKTOP` 段，不修改其它配置，可重复执行（幂等）：

- `stc-mcp`：stdio 连接器，命令为 `<项目>\.venv\Scripts\python.exe -I -u -X utf8 -m spirent_mcp`，
  工作目录为项目根，`toolCallTimeoutMs = 480000`；
- `stc-skill`：加载 `dsh/skill.mjs`（注册 testcenter Skill）；
- `preset-testcenter`：会话预设 **TestCenter**（persona + skill + ask_user_question + 工具收窄 + 压缩插件）。

### 3.5 重启 DSH 并新建会话

完全退出 DSH（包括托盘图标）后重新启动，新建会话时选择 **TestCenter** 预设。

### 3.6 首次验收

在 TestCenter 会话中依次确认：

1. 说「列出可用台架」→ `stc_labs` 返回 `offline-demo` 和 `offline-8`，`available_modes` 为 `["offline"]`；
2. `stc_labs(check_runtime=true)` → `runtime.ok` 为 `true`，版本与 3.3 一致；
3. 说「用演示台架离线配一份吞吐测试，1/1 发到 1/2，64 和 512 字节，从 50% 线速开始，在 10% 到 90% 之间搜索」
   → 回执 `state = exported`、`verdict = NOT_EVALUATED`、`sanity.traffic_sent = false`、`rows` 为空，并在
   `output/runs/<run_id>/` 生成 `config.xml`、`results.json` 与 `testcase.docx`；
4. 工具面应为 12 个（10 个 `stc_*` + `ask_user_question` + `skill`）。另 4 个“调用方作用域只读工具”
   为已知告警，属于 DSH 宿主注入，不含文件/Shell/glob 能力。

任一项不符时按第 6 节排查。

## 4. 维护与更新

- **改动源码、Skill 或参数表后**：重跑 `scripts/register_dsh.py`，然后重启 DSH。脚本按内容哈希更新
  `STC_SERVICE_REVISION` 与 Skill 版本，DSH 才会加载新代码。
- **移动项目目录后**：必须重新注册。连接器命令、工作目录和 Skill 的 `file://` URI 都是绝对路径。
- **升级依赖**：重跑 `pip install -e ".[dev]"`。
- 运行产物写入 `output/runs/`、`output/reports/`，不随交付包分发，可按需清理。

## 5. 卸载 / 回滚

删除 `cordis.patch.yml` 中 `# BEGIN TESTCENTER OFFLINE DESKTOP` 到 `# END TESTCENTER OFFLINE DESKTOP`
的整段（或用 3.4 的备份覆盖），重启 DSH 即可。项目目录可直接删除；
`%LOCALAPPDATA%\SpirentSTCMCP\runtime\5.18` 是 Tcl 运行时副本，确认无其它使用方后再删。
TestCenter 本身与授权按厂商方式卸载。

## 6. 故障排查

| 现象 | 处理 |
| --- | --- |
| DSH 启动或切预设时报插件/模块加载失败 | DSH 版本缺少 `@deepseek-ai/dsh-*` 基础插件，或 `cordis.patch.yml` 被破坏。用 3.4 备份恢复；检查 `%USERPROFILE%\.dsh\logs` |
| 新建会话看不到 TestCenter 预设 | profile 选错、未完全重启，或注册段不在当前 profile。用 `$env:DSH_PROFILE_DIR` 确认后重新注册 |
| 调用 `stc_*` 报 MCP server 启动失败 | 手工执行 `<项目>\.venv\Scripts\python.exe -I -u -X utf8 -m spirent_mcp` 查看报错；确认已 `pip install -e .`、Python 为 64 位 |
| `runtime.ok = false` 或 `vendor_runtime check` 失败 | TestCenter 5.18 未装 / Automation 或 HltAPI 缺失 / Tcl 扩展未安装。`check --packages-only` 定位，错误详情见 `%TEMP%\SpirentSTCMCP\vendor-check.log` |
| 离线导出提示找不到 Tcl 或包 | 3.3 未完成。确认 `%LOCALAPPDATA%\SpirentSTCMCP\runtime\5.18` 下存在 `tclx8.6`、`tdom0.9.6`、`tcllib` |
| 中文路径/编码异常 | 使用 UTF-8 终端；项目路径尽量用 ASCII |

## 7. 能力边界（使用前必读）

- 默认台架为 `offline-demo`。**离线只验证配置是否被 TestCenter 接受**：`state=exported`、
  `verdict=NOT_EVALUATED`、`rows` 为空、`sanity.traffic_sent=false`；吞吐、时延、丢包、隔离与协议状态都必须在真机取得证据。
- 默认只启用离线台架。获准后在 `config/labs.json` 中配置 `mode="live"`、机箱地址和允许的端口。
  仅在这些台架上使用 `stc_labs(chassis="台架名")` 盘点，确认接线、参数及门槛后传 `confirmed_by_user=true`。
  需保证主机到机箱网络可达。
- TestCenter、HltAPI 与授权由使用方自备；`capabilities/api_catalog.json` 是 5.18 环境下的 API 快照。
- 每次运行的原厂 XML、回执与 `testcase.docx` 保存在 `output/runs/<run_id>/`，多用例汇总在 `output/reports/`。

## 8. 交付校验

交付 ZIP 同目录附 `.sha256`。校验：

```powershell
Get-FileHash .\spirent-stc-mcp-delivery-20261204.zip -Algorithm SHA256
```
