# DSH 的 Spirent TestCenter 测试助手

在 DeepSeek Harness 普通聊天里描述要验证的网络行为。DSH 的 `testcenter` Skill 负责理解需求和追问，一个名为 `stc` 的 MCP 服务调用本机 TestCenter 5.18。当前默认台架 `offline-demo` 生成并回读原厂离线 XML，同时支持在开放 `mode="live"` 台架后按确认计划执行真机测试、实时停流与门槛判定，并自动产出课程模板 Word 测试用例（`testcase.docx`）。

普通测试会话一次加载选型说明和完整参数表。助手根据 MCP 的最终回执，输出标准 Markdown 测试用例并附带原厂 `xml` 与 `docx` 文件路径，明确端口、关键参数和待测/实测判定项。缺少关键条件时一次最多追问三项。

例如，可以说「用演示台架离线配一份吞吐测试，1/1 发到 1/2，64 和 512 字节，从 50% 线速开始，在 10% 到 90% 之间搜索」。如果只说「测下 MAC 学习」，助手应先确认想看转发是否正确、容量还是学习速率。

## 桌面接入

本项目从 Windows 上的 Git 工作副本运行。先安装 64 位 TestCenter 5.18 及其 Automation Tcl、HLTAPI 组件，再建立 Python 3.10 或更高版本的环境。

```powershell
py -3.10 -m venv .venv
.\.venv\Scripts\python -m pip install -e ".[dev]"
```

按[本机运行环境说明](docs/vendor-runtime.md)准备 TclX、tDOM 和 Tcllib。随后在项目根目录执行一次注册。注册脚本将原生 stdio 连接器和 Skill 接入桌面普通聊天，指向当前工作副本。

更新源码或说明后再次运行注册脚本。它会分别检测 Python/Tcl 服务和 Skill 正文、参数表的变化，让桌面加载对应版本。

```powershell
.\.venv\Scripts\python -m spirent_mcp.vendor_runtime check
.\.venv\Scripts\python scripts/register_dsh.py
```

要交给其它 DSH 机器安装时，按[安装与接入说明](INSTALL.md)准备交付包、备份并注册 profile、做首次验收，以及需要时的卸载回滚。

## 能做什么

| 需求 | 工具 |
| --- | --- |
| 选择台架、查看方法和参数 | `stc_labs`、`stc_methods` |
| 吞吐、时延、丢帧、背靠背 | `stc_rfc2544` |
| 转发、最大转发、MAC 容量与学习速率 | `stc_rfc2889` |
| 固定负载、普通广播与 VLAN 隔离 | `stc_traffic` |
| 单/多端口 BGP、OSPFv2、DHCPv4 仿真与伴随流配置 | `stc_protocol` |
| 查询、停止单次任务、停止本服务所有活动任务 | `stc_status`、`stc_stop`、`stc_panic` |
| 查询原生 API、预览或确认原生计划/配方，以及多用例 `.docx` 汇总 | `stc_api`（`broadcast_forwarding`、`errored_frames_filtering`、`igmpv2_join_leave`、通用 `objects` 与 `export_docx`） |

台架及允许使用的端口见 [labs.json](config/labs.json)（默认仅含离线演示台架 `offline-demo`）。同时也支持在 `mode="live"` 下由用户提供任意真机机箱 IP：先通过 `stc_labs(chassis="<ip>")` 只读盘点空闲端口与在用/连线端口（不预约端口），确认后直接以 `lab="<ip>"` 发起真机测试（强制 `break_locks=false`），并在连接后由服务现场读取 `LineSpeedStatus` 自动换算实际 `bps` 写入回执与 `testcase.docx`。演示台架的端口角色由需求指定，每口的物理速率均未知。百分比折算为精确 bps 需要实际端口速率。离线会话通过 `sth::connect -offline 1` 建立；真机台架 `mode="live"` 需先向用户完整确认物理接线、参数与通过门槛后再传入 `confirmed_by_user=true`。每次成功运行在 `output/runs/<run_id>/` 保存请求参数、日志、原厂 XML、结果回执与课程模板 `testcase.docx`（含动态拓扑图）；多用例汇总报告保存于 `output/reports/`。普通广播验证逐口核对预期；需要 RFC 2889 广播转发速率、错帧过滤、IGMPv2 入离组或目录支持的原生对象/向导步骤时，助手先通过 `stc_api` 展示完整原生计划，确认后才生成配置。

`state=exported` 表示配置已被 TestCenter 接受。离线的 `rows` 为空，`verdict=NOT_EVALUATED`。核对字段、端口绑定和报文头可以发现配置错误；设备的吞吐、收发、丢包及通过条件留待仪表实测。

RFC 2544 支持纯二层或 IPv4 的自定义 VLAN 流、双向收发和学习模式选择。背靠背默认试次时长 10 秒。RFC 2889 转发支持两口、多口全互联和骨干拓扑。学习速率与地址容量按标准方案使用学习、测试、监听三口。原厂离线 XML 导出后，服务从主序列沿 CommandList 核对可执行循环和结果写入命令。[RFC 2889 地址容量与学习方法](https://www.rfc-editor.org/rfc/rfc2889.html#section-5.7)

普通流支持 IPv4/IPv6 组播、IPv4 有限和定向广播。定向广播需给目的前缀长度。全丢包预期用空的 `rx_ports` 配合静默观察口，有应收口时可设 `max_loss_pct`。地址映射、帧长和角色在导出时校验，丢包门槛留待实测。

## 真机边界

离线交付只验证配置是否被 TestCenter 接受：`state=exported`、`verdict=NOT_EVALUATED`、`rows` 为空、`traffic_sent=false`。真机模式下需先对机箱做只读盘点并由用户确认物理接线与门槛；端口速率由现场 `LineSpeedStatus` 实测换算（不再依赖静态写死速率）。

目前（2026-12-03）已在开放的 2 口真机链路（`10.132.238.189` Slot 1 `1/1`–`1/2` 接 `SW2`，`100M`）上实测通过 R1–R7、R10、R13 及 `#23` 原生对象；R8（`rfc2889`）、R9/R11（需 3–4 口接线）、R12（需协议对端）及 8 口错帧等其余项的进展与待测边界见[真机测试清单](docs/real-device-checklist.md)。

## 开发与核实

```powershell
.\.venv\Scripts\ruff check .
.\.venv\Scripts\python -m pytest -q
```

测试使用已保存的原厂 XML 核对关键字段，并覆盖真实 MCP stdio、参数边界和取消行为。工作约定见 [AGENTS.md](AGENTS.md)。阶段证据见[离线能力核实](docs/offline-5.18/原厂离线能力核实.pdf)、[单一服务核实报告](docs/stage2/阶段2核实报告.pdf)和[阶段 3–4 验收报告](docs/stage3-4/阶段3-4验收报告.pdf)。

阶段 5 的 30 题验收按真实需求逐条记录。2026-11-30 在隔离 DSH 宿主、`ecd0947` 上全量运行 29 题（`#06` 复测后 29/29）；2026-12-01 完成 `stc_api` 通用化及后续加固后，合并基线累计 30/30 通过。**2026-12-02 升级 `mode="live"` 真机链路、`stc_protocol` 多口仿真、`errored_frames_filtering`/`igmpv2_join_leave` 原生配方与课程模板 `.docx`/Markdown 用例后，在隔离 DSH 宿主重跑全套 30 题查漏并完成 `#15/#19/#22/#23` 定向修补复测（均产出并核验 XML + `testcase.docx`），`.venv` 全量单元测试经项目审核加固后达 256 项全部通过**。当前[config/labs.json](config/labs.json) 仍保持仅 `offline-demo` 禁用真机，[真机测试清单](docs/real-device-checklist.md) 中的真实机箱与 `port_speed_bps` 实测待开放实验室后完成。各轮评分、覆盖范围与边界见[阶段 5 验收现状](docs/stage5-acceptance.md)。需要在本机重跑时，用 [scripts/verify](scripts/verify/README.md) 的隔离宿主与 Playwright 脚本，运行产物写入 `output/verify/`。当前 TestCenter 预设会话暴露 12 个允许工具，另有 4 个 DSH 调用方作用域只读工具为已知告警（不含文件/Shell/glob）。

### API catalog 的来源与重建

`capabilities/api_catalog.json`（约 4.8 MB / 5,046,326 字节）由 `scripts/build_api_catalog.py` 从厂商 `stc::help` 文本导出生成，再经 `scripts/enrich_api_catalog.py` 幂等补充数值 `min`/`max`、命令 `handle_args` 与 `file_args`。原始 dump 约 6.6 MB，只在本机重建时需要，因体积且内容与机器环境相关而不入库（`output/` 已被忽略）。阶段 5 使用的快照在 `output/legacy-20261114/api_catalog_raw.txt`。

```powershell
.\.venv\Scripts\python scripts\build_api_catalog.py <stc-help-dump.txt> capabilities\api_catalog.json
.\.venv\Scripts\python scripts\enrich_api_catalog.py capabilities\api_catalog.json
```

输入须是逐条 `===== COMMAND <name> =====` / `===== TYPE <name> =====` 块的 UTF-8 文本；两个脚本只解析/丰富该文件，不连接 TestCenter。干净检出无法仅凭仓库重建原始 dump，需要在本机 TestCenter 5.18 Automation 环境中重新导出 `stc::help` 输出；`scripts/enrich_api_catalog.py` 对现有 JSON 可离线幂等重跑。

阶段 5 前复核修正了两条历史结论。阶段 2 的监听口样本只把端口写进了未执行的结果循环。阶段 3 的原生广播样本使用了重复的仿真地址。回归测试保留两份原件并要求识别这些问题。当前正确样本见[执行循环中的学习速率监听口](docs/pre-stage5/rfc2889-learning-monitor.xml)和[各端口地址独立的原生广播](docs/pre-stage5/native-2889-broadcast.xml)。

## 工作区清理与交付边界

以下分类基于当前 `main` 的实际状态。删除或移动任何条目之前仍需负责人确认。

### 可删（可重建或本机缓存）

| 位置 | 说明 |
| --- | --- |
| 本仓 `.pytest_cache/`、`.ruff_cache/`、`__pycache__/`、`node_modules/` | 测试、lint、Python 字节码与本地 Node 依赖，均可重建；均已被 `.gitignore` 覆盖 |
| 本仓 `Microsoft/` | PowerShell 终端留下的模块缓存，非项目源码；已忽略，可直接删 |
| 上一级部署目录的 `.ruff_cache`、`__pycache__` | 同上，属于旧部署副本 |
| 本仓 `output/retired-*`、`output/tc-*`、旧工具探针目录 | 历史残留；先核对是否被总结或报告引用，确认无引用后再删 |

### 应保留（证据与来源）

| 位置 | 说明 |
| --- | --- |
| `output/verify/`、`output/stage5-verify/` | 隔离宿主复跑（含阶段 5 全集 30 题证据）与历史 9 会话；`output/` 整体不入库，原件保留 |
| `output/stage5-{acceptance,final,followup,retest}/` | 各轮评分 JSON、一页汇总与复测进度；`docs/stage5-acceptance.md` 只汇总并指向，不复制 |
| `output/runs/`、`docs/` | 逐次真实运行证据与阶段样本/报告，保留并另议留存期 |
| 上一级旧部署包与两个工作区 ZIP、`E:\DSH_WORK\MCP_Dev\spirent-dsh-deploy-20261127`（历史路径，若仍存在） | 原始交接来源，保留来源副本；TestCenter 5.18 安装程序另作安装介质保留 |
| `E:\GPT_WORK\运行版本\`、`E:\GPT_WORK\交付\`、`C:\spirent-stc-mcp` | 旧运行副本、候选目录与 ZIP、安装树；保留指定的 TestCenter518-R9，其余逐项确认后再处理 |

### 应移出仓库（不作为交付内容）

| 位置 | 说明 |
| --- | --- |
| 仓库根 `spirent-stc-mcp-dsh-20261129.zip`（约 969 MB / 924 MiB） | 整个工作树的快照，含 `.git/`、`.venv/`、`output/`、`dsh/profile-desktop/`，不是干净交付包；已由 `*.zip` 忽略，**原件保留不删**，待负责人移出或归档 |
| 仓库上一级 `install.ps1`、`register-dsh-desktop.ps1`、`dsh/`、`python-vendor/`、`DEPLOY.md`、`MANIFEST.sha256` | 旧部署包；当前入口为仓内 `scripts/register_dsh.py`，建议随旧包统一归档 |
| `E:\GPT_WORK\src\spirent_mcp\vendor`、`E:\DSH_WORK\MCP_Dev\_diag`、外层部署目录的 `output/` | 源码树外的 Tcl 残件、旧桌面诊断脚本和审计记录；先核对来源再归档或清理 |

交付包通过 [scripts/package_delivery.py](scripts/package_delivery.py) 生成（默认输出到 `output/dist/`，仅打包 Git 追踪的干净源码、配置、目录、Skill、文档与测试，排除 `.git/`、`.venv/`、`output/`、`node_modules/`、`Microsoft/`、`参考资料/`、`*.zip`）；不要直接压缩当前工作树。

```powershell
.\.venv\Scripts\python scripts\package_delivery.py --dry-run
.\.venv\Scripts\python scripts\package_delivery.py
```
