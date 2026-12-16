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

[原厂方法包清单与 30 题对照](docs/methodology-5.18.md)收录 TestCenter 5.18 的 75 个包。已有 RFC 工具能完整处理时直接调用。需要原厂包时按目的检索，再按包名读取该包的参数，使用已有 `stc_api` 预览和确认。61 个端口类包和 13 个零端口模板可离线导出。CloudStress 和 NFVI 的外部资源留空。DDOS 仅核对安装信息。详见[逐包验收结果](docs/methodology-acceptance.md)。

例如，在 TestCenter 模式中说“用 RFC 6349 的原厂方法配置 TCP 吞吐测试，offline-demo 的 1/1 当客户端，1/2 当服务器，沿用原厂默认值，先给我看计划”。也可用 `stc_methods(methodology="*")` 查分类，传具体包名查端口角色和关键默认值。使用 `fields=["IpVersion"]` 查指定字段，`detail=true` 查看完整参数表。无参 `stc_methods()` 返回能力摘要，原有四个高层工具的完整参数定义改用 `stc_methods(detail=true)`。

| 需求 | 工具 |
| --- | --- |
| 选择台架、查看方法和参数 | `stc_labs`、`stc_methods` |
| 吞吐、时延、丢帧、背靠背 | `stc_rfc2544` |
| 转发、最大转发、MAC 容量与学习速率 | `stc_rfc2889` |
| 固定负载、普通广播与 VLAN 隔离 | `stc_traffic` |
| 单/多端口 BGP、OSPFv2、DHCPv4 仿真与伴随流配置 | `stc_protocol` |
| OSPFv2 撤路收敛、指定数量的前缀转发、有状态 HTTP/1.1 | `stc_protocol`（HTTP 仅离线） |
| 查询、停止单次任务、停止本服务所有活动任务 | `stc_status`、`stc_stop`、`stc_panic` |
| 查询原生 API、预览或确认原生计划/配方，以及多用例 `.docx` 汇总 | `stc_api`（`methodology`、`ospf_fib_search`、广播、错帧、加退组配方、通用 `objects` 与 `export_docx`） |

原生计划预览在顶层 `steps` 返回一次完整步骤，客户端原来读取 `parameters.steps` 时应改读 `steps`。服务端仍保存完整待确认参数。Methodology 预览另有 `effective_settings`，列出实际生效的关键设置和全部显式覆盖。核对结果见 `sanity.xml_verification`。有差异或未核实字段时 `xml_fields_verified` 为 false。

`stc_status()` 列出本服务的活动任务和最近 5 个结束任务，按台架、方法、端口与运行 ID 找回回执。停止请求返回 `stopping` 时继续用 `stc_status(run_id=...)` 查询。真机清理阶段保留原会话，分别核实停流与端口释放。

[labs.json](config/labs.json) 预置四口 `offline-demo`（1/1–1/4）和八口 `offline-8`（1/1–1/8）。未指定台架时，选能覆盖请求的最小离线台架。八口真机的接线和分批方案见[真机清单](docs/real-device-checklist.md#八口固定接线)。端口角色由需求指定，物理速率未知。离线使用 `sth::connect -offline 1` 和 `SaveAsXml`。每次成功运行在 `output/runs/<run_id>/` 保存参数、日志、原厂 XML、回执和 `testcase.docx`。合并报告在 `output/reports/`。

`state=exported` 表示配置已被 TestCenter 接受。离线的 `rows` 为空，`verdict=NOT_EVALUATED`。核对字段、端口绑定和报文头可以发现配置错误；设备的吞吐、收发、丢包及通过条件留待仪表实测。

RFC 2544 支持纯二层或 IPv4 的自定义 VLAN 流、双向收发和学习模式选择。背靠背默认试次时长 10 秒。RFC 2889 转发支持两口、多口全互联和骨干拓扑。学习速率与地址容量按标准方案使用学习、测试、监听三口。原厂离线 XML 导出后，服务从主序列沿 CommandList 核对可执行循环和结果写入命令。[RFC 2889 地址容量与学习方法](https://www.rfc-editor.org/rfc/rfc2889.html#section-5.7)

普通流支持 IPv4/IPv6 组播、IPv4 有限和定向广播。定向广播需给目的前缀长度。全丢包预期用空的 `rx_ports` 配合静默观察口，有应收口时可设 `max_loss_pct`，默认逐流、逐应收口判定。总体丢包率另传 `loss_scope="aggregate"`，按所有应收帧合计，排除预期全丢的流。最大时延门槛用 `max_latency_us`，可与丢包门槛同时保留。每条应收流都需要有效接收帧和最大时延实测值。

`stc_protocol` 的 `ospf_convergence` 可配置两口撤路或三口主备切换。当前台架两口撤路在原厂序列校验时失败，三口切换尚未实测。只有原厂结果包含有效时长时才报告收敛时间。

`ospf_fib` 用两个 OSPFv2 邻居测指定数量的 Summary LSA，真机建邻稳定 5 秒后发流 10 秒。容量搜索用 `stc_api` 的 `ospf_fib_search` 计划，原厂二分迭代器同步变更通告数和目的地址数。逐前缀核对收发，上限通过只给出下界。本次短测的上限为 50 条，实测全部转发。设备入表、聚合和默认路由需另核对。`http` 仅配置有状态 HTTP/1.1 的连接速率、并发数与事务速率。详见[真机结果与接线](docs/real-device-checklist.md)和[离线依据](docs/stage5-acceptance.md#补充配置与原厂依据)。

真机台架可设置 `link_settle_sec`（默认 0，最多 120 秒），让交换机在链路 UP 后有时间进入转发状态。双向三层 RFC 2544 在 `stream` 内成对指定 `src_gateway` 和 `dst_gateway` 的 IP、MAC。固定流可显式选择 `prelearn=true` 在原连接上多跑一轮，先记录首轮数据，再确认停流并清零计数。回执的 `sanity.prelearn` 保留首轮证据，`rows` 对应第二轮。两轮发流均需纳入确认方案。

### 核对低速发流

在千兆口上，64 kbps 对应 0.0064% 线速。TestCenter 5.18 的 RFC 2544 吞吐搜索默认分辨率为 1%，最小可设 0.001%，分别对应 10 Mbps 和 10 kbps。需要更细的对照时，用 `stc_traffic` 分别提交固定 `rate_bps`，每次一个档位。低速配置已通过离线 XML 回读，板卡实际能否发准仍需实测。

| 配置 | 发送速率的比较口径 |
|---|---|
| 固定流或协议随流的 `rate_pps` | 比较 `tx_target_pps` 和 `tx_pps` |
| `rate_bps` 或 `rate_percent` | 比较 `tx_target_bps` 和 `tx_l1_bps`。百分比使用发送口实测协商速率换算。另列 `tx_bps` 表示帧比特率 |
| RFC 2544 吞吐、时延、丢包 | 按原厂结果行读取 IntendedBpsLoad、OfferedBpsLoad 和 OfferedFPSLoad。双向结果是发送口合计，原有 `throughput_mbps` 对应 MbpsLineRate。无损吞吐要看 `throughput_pct` 和丢帧情况 |

固定流复用原厂 TxStreamResults，依据见 5.18 的 `HltAPI/SourceCode/trafficConfigTable.tcl`、`HltAPI/SampleScripts/hltapi/HLTAPI_ScaleTrafficTest.tcl`、`SampleScripts/ProcessingRealtimeResults.tcl` 和 `capabilities/api_catalog.json`。每轮独立取样，发流中跳过首次更新、重复和倒退的 CounterTimestamp。记录有效样本数、最小值、最大值及均值。少于两个有效样本或缺少换算所需的协商速率时，偏差留空。短测可能采不到足够的样本。

`tx_rate_error_pct` 为（实发速率 − 目标速率）÷ 目标速率 × 100%。正值表示发得偏快。该值只描述仪表报告的发送偏差，不参与丢包和时延判定，也不能单独证明串行链路带宽或仪表绝对精度。

## 真机边界

- 默认读取 `config/labs.json`。服务进程可用环境变量 `STC_LABS_FILE` 指定本地台架文件，替换默认列表。仅开放文件中明确配置为 `mode="live"` 的台架及其端口。台架名和唯一匹配的机箱地址均可用。单独提供 IP 不能启用真机。
- 用 `stc_labs(chassis="台架名")` 只读盘点。若仪表能发现邻居，在本地台架中按口填写 `"expected_peers": {"2/13": ["Switch", "GigabitEthernet1/0/2"]}`。两个字段分别取自 `peer_chassis` 和 `peer_port`。发现未指定的邻居，或指定邻居消失、变化时，停止预约。
- 向用户确认接线、参数与通过条件后执行。预约前复查所选端口的占用和发生器状态，不抢锁。挂载后须全部在线且链路 UP 才启动，速率从 `LineSpeedStatus` 读取。
- 真机停流和释放分别看 `sanity.stopped_observed`、`sanity.ports_released`。预约前取消为 `cancelled`，无法确认停流或释放为 `error`，原始错误保存在回执及日志中。
- 缺少必要测量时不能判通过。历史两口、三口验证和待测边界见[真机测试清单](docs/real-device-checklist.md)。

## 开发与核实

```powershell
.\.venv\Scripts\ruff check .
.\.venv\Scripts\python -m pytest -q
```

测试使用已保存的原厂 XML 核对关键字段，并覆盖真实 MCP stdio、参数边界和取消行为。工作约定见 [AGENTS.md](AGENTS.md)。阶段证据见[离线能力核实](docs/offline-5.18/原厂离线能力核实.pdf)、[单一服务核实报告](docs/stage2/阶段2核实报告.pdf)和[阶段 3–4 验收报告](docs/stage3-4/阶段3-4验收报告.pdf)。

[阶段 5](docs/stage5-acceptance.md) 逐题核对选型、追问和配置一致性。历史 30/30 为多轮合并成绩。使用[隔离复测脚本](scripts/verify/README.md)保留每轮会话。核对原始需求与首次调用的参数，再回读 XML。验收门槛保存在请求、回执和用例中。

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
