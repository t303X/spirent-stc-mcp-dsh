# 变更记录

## 2026-12-22 · Harness 插件 0.2.3

- 真机 RFC 2544、2889 改为提交后立即返回 `run_id`。用 `stc_status` 查看已写入原厂库的逐档进度并取最终回执。活动期间的相同请求共用编号。中止和异常保留阶段、原因、可获得的原厂库与未完成档位。
- 本机台架可用 `stc_labs(action="bind_peers")` 核对并保存已确认的邻居。盘点列出拒绝原因，区分预约前拒绝、连接失败后复查空闲、状态不明和实际释放。
- 自定义 RFC 2544 三层学习复用固定流主机与 ARP 接口，单向路由需要两端 `hosts`。先核对 XML 主机及其端口，真机再核对 ARP 和下一跳 MAC。静态转发仍可使用 `learning="none"`。
- 固定流显式订阅发送计数与速率，报告缺样原因。配置时长折算值不参与测量偏差。吞吐回执及报表区分发送与转发速率，增加短测和疑似缓冲提示，保留原厂字段与原判定。参数和计算见 [README](README.md#自定义三层学习)。
- 在本机 5.18 完成单向、双向三层配置与静态路径的离线 XML 回读。重读实验 8 的 7 份已完成 RFC 数据库，原始行均与历史回执一致。MCP 标准输入输出回放持续 485.7 秒，首次提交和重复提交得到同一编号，最终读到 7 档记录。回放使用归档数据，现场仍须复核 ARP、速率样本、长任务中止及端口释放。

## 2026-12-18 · Harness 插件 0.2.2

- TestCenter 模式支持在对话中添加本机台架。给出仪表 IPv4 和允许端口即可保存，重开会话仍可用。添加不连接机箱，不覆盖已有记录。

## 2026-12-18 · Harness 插件 0.2.1

- 将现有的 `skill.mjs` 声明为插件包入口，修复 dshmarket 显示“已安装，校验未通过”的问题。MCP、Skill 和 TestCenter 模式仍由原生插件开关统一管理。

## 2026-12-17 · Harness 原生插件 0.2.0

- 在插件列表启用或禁用 **TestCenter**，统一管理 MCP、Skill 和 Agent 预设。首次安装启用，更新保留禁用选择。迁移时清理旧的直接注册段，不修改默认模式。
- 安装器检查 Windows、Python、DSH 桌面与宿主版本、16 个组件和目录权限，用本机加载器解析插件并验证 TestCenter 5.18、HLTAPI 和 Tcl 回环环境。环境和注册状态可用 `.\TestCenter.cmd check` 复查。
- 适配新旧工具列表接口。本机 0.3.0-rc.2 隔离宿主实际执行开启、禁用、再启用，仪表工具数为 10、0、10。创建的 TestCenter 会话只暴露十个仪表工具和技能、问答两个辅助工具。
- 在 13 个官方加载器版本上对照，0.2.3-alpha.1 需使用同标签的原厂依赖才通过。详细范围和实测边界见[安装说明](INSTALL.md#harness-兼容性)。自动化测试 439 项通过。

## 2026-12-17 · Windows 换机安装

- 完整交付包提供 `TestCenter.cmd`，支持安装、检测和卸载。用户在自己的 Harness 选择模型。打包时可带上本机已准备的 Tcl 扩展和许可说明。开发验收脚本、测试记录与个人配置不进入交付包。
- 清空原厂目录中的下载目录和会话所有者，修正再生成逻辑，移除报告模板作者元数据。开发者复测改为显式选择模型、思考强度及密钥环境变量，支持发现本机 DSH。
- 修复普通 Python 安装找不到台架和原厂目录的问题。项目路径含中文时，原厂导出先使用纯 ASCII 路径，再保存到目标目录。
- 本机使用独立的 Python 3.11 环境和临时 DSH 配置目录验证完整包。安装、环境检测、原厂 RFC 2544 离线 XML 回读和 Word 输出均成功。卸载后保留原有插件配置及实验结果。全量测试 429 项通过。未在第二台实体电脑验证。

## 2026-12-16 · MCP 选型、核对与停流

- 保留 10 个工具。`stc_methods()` 默认返回能力摘要，原无参完整定义改用 `detail=true`。方法包支持多词、别名和高层工具提示。精确查包默认显示关键设置，用 `fields` 查指定字段或用 `detail=true` 查完整定义。
- 原生预览只在顶层 `steps` 返回展开步骤。Methodology 增加实际关键设置和只读值。确认时服务端仍使用完整计划。详情见[接口说明](docs/methodology-5.18.md)。
- 修正 Methodology 旧回执可能同时标明差异和全部通过的问题。核对结果分为 verified、partial、mismatch。按原始明细重算历史状态，不改写文件。
- `stc_status()` 展示活动任务和最近 5 个结束任务。真机停止或全部停止等待超时后保留原会话，供继续回读停流和释放状态。此路径只用模拟回执验证，未连接真机。
- 本机自动化测试 389 项通过。复读 74 份 XML，3967 项匹配。DeepSeek Harness 的 TestCenter 模式使用 opencode-go / deepseek-v4.1-flash / max，复测 CPU 固定实例数、NFVI、PPPoE 接入速率及 RFC 2544 三层双向吞吐量。均成功离线导出，无性能判定。

| 本机实测项目 | 调整前 | 调整后 |
|---|---:|---:|
| DSH 请求中 10 个工具的定义，紧凑 JSON 字符数 | 58,684 | 50,433 |
| TestCenter Skill 返回文本字符数 | 19,510 | 8,075 |
| 无参方法查询 MCP 返回文本字符数 | 85,826 | 1,396 |
| 同三条方法包需求的目录查询次数 | 11 | 6 |
| 上述三条需求的目录返回文本字符数合计 | 40,158 | 9,633 |

各行按独立口径计数，不能相加或直接折算 Token。会话查询次数会随模型选择变化。

## 2026-12-16 · 零端口模板与 4 项参数修正

- 12 个 CloudStress/CS 包和 NFVI_ANALYTICS 支持离线导出。沿用 `stc_api`，申报 `ports=[]`，保留空资源列表并关闭实例删除。Word 列出外部依赖。
- 修正 PPPoE 服务端开关覆盖 IPv4 选项的问题。RFC 2889 广播学习关闭时，核对原厂禁用列表和学习起停命令。补查 CloudStress 独立清理分支。
- 本次 17 包重新导出并核对。连同复读的 57 份文件，74 份配置共核对 3967 项参数，均匹配。DDOS 仅核实本机安装信息。详见[逐包验收表](docs/methodology-acceptance.md)。

## 2026-12-16 · 原厂 Methodology 通用离线配置

- 75 个原厂包按需查询。61 个端口类包接入同一预览、确认和离线导出入口，14 个包展示依赖和限制。保留现有 RFC 快捷入口和三项专项核对。
- 按本机元数据处理多组端口、具名端口池、父包、集合和表格。回读活动命令的实际属性，区分已验证、无法映射及默认值差异。保留 XML、原厂用例、Word 与回执。
- 补充 OSPFv2/FIB、撤路、HTTP 负载和八口台架的离线能力与验收说明。查看[原厂包核对清单](docs/methodology-acceptance.md)和[阶段 5 记录](docs/stage5-acceptance.md)。所有容量、速率和协议状态均待实测。

## 2026-12-15 · 缺测判定、真机清理与 DSH 追问

- 只使用已配置台架和端口。预约前复核空闲状态，取消及异常释放不强占端口，缺少停流证据时返回错误。
- 核对流量、RFC 与协议会话是否测全。缺测不判通过，图表区分缺测与零值。
- 简化 TestCenter Skill、工具参数声明和隔离验收程序。每轮独立保存会话。第 25 题复测一轮三问，首次导出保留最低学习速率 2250 fps。

## 2026-12-04 · `stc_traffic` 三层 hosts/网关 ARP 解析、多流 QoS 图表与交付安装说明

- **三层主机与网关 ARP 解析**：`stc_traffic` 新增 `TrafficHost` 模型（`port`/`ip_addr`/`prefix_length`/`gateway`/`mac_addr`/`vlan_id`/`enable_ping_response`）、顶层 `hosts` 与流级 `stream.gateway`，`arp_resolve` 在配置了 hosts 或 gateway 时默认启用。真机由 `vendor/traffic.tcl` 执行 ARP 解析并把结果回填 `sanity.arp`；离线 XML 回填 `gateway_mac_resolution` 与 `l3_hosts` 供回读核验；回执与 `testcase.docx` 展示 stream 名称与解析到的目的 MAC。
- **多流 QoS 图表**：按流 `name` 标注，丢包与时延/抖动面板分开绘制，避免多条流图例重名；同步 `report_docx.py`、`runs.py`、`traffic_models.py`、`traffic_xml.py`、`verdict.py`。
- **Skill 与参数表**：`dsh/testcenter/SKILL.md` 与 `references/methods-and-report.md` 补充 `hosts`/`gateway`/`arp_resolve` 用法与三层用例的预期口径。
- **交付与安装说明**：新增 `INSTALL.md`（前置条件、包结构、解压与 venv、Tcl 运行时、profile 备份与 `register_dsh.py`、重启与首次验收、维护/更新、卸载回滚、故障排查、能力边界与 SHA256 校验）；`README.md` 桌面接入处链接安装说明；`scripts/package_delivery.py` 将 `INSTALL.md` 列入必含文件。
- **导出加固**：`runs.export_docx_bundle()` 先校验目标文件名（含 Windows 保留名）再解析运行记录，使非法文件名在无既有 `output/runs` 残留时也按预期报错。
- **验证**：新增 `test_traffic_xml_verifies_l3_hosts_and_stream_gateway`、`test_traffic_l3_hosts_gateway_and_arp_resolve_validation`、`test_qos_multi_stream_chart_uses_stream_names_and_loss_latency_panels` 等回归；`ruff check .` 与全量 `pytest`（265 项）通过。

## 2026-12-03（晚）· 二轮 3 口真机推进（Slot 1 `1/1`–`1/3` 与授权 Slot 2 `2/5`–`2/7`）与四项联调修复

- **二轮真机实测覆盖**（详见 [docs/real-device-checklist.md](docs/real-device-checklist.md)）：
  - **R8 全拓扑**：`forwarding`（pair 双向 64B，`297,616.38 fps` `PASS`）、`max_forwarding`（10%/50%/100%，`29,762.24`/`148,809.84`/`297,617.12 fps` `PASS`）、3 口 `mesh`（`446,429.52 fps` `PASS`）、3 口 `backbone`（`223,214.5 fps` `PASS`）。
  - **R9（含 `2/7` 监听口）**：`addr_learning`（`14,880 fps`、`flooded_frames=0` `PASS`）、`addr_caching`（`256`、`flooded_frames=0` `PASS`）。
  - **R10 / R11 / `#30`**：3 口广播转发（`1/1`→`1/2`,`1/3` 与 `2/5`→`2/6`,`2/7` 均 `0%` 丢包 `PASS`）、`#30` 半线速 50 Mbps IPv4（`131,771/131,771` 帧 `PASS`）、`silent` 观察口如实捕获学习前初始泛洪（`FAIL`）。
  - **R12 协议建链**：`2/5`↔`2/6` 经 `Switch` 实现 eBGP `ESTABLISHED`（`PASS`）与 OSPFv2 `ptop` `FULL`（`PASS`）。
  - **原生配方真机与 SQLite 回读**：`broadcast_forwarding`（`297,619.53 fps` `PASS`）与 `errored_frames_filtering` 3 口 `MESH`（CRC/超短/超长全过滤 `PASS`）。
- **联调缺陷修复**：
  1. `live_results.py` 与 `vendor/bench.tcl`：将 RFC 2889 `forwarding`/`max_forwarding` SQLite `Throughput` 列由误映射的 `throughput_fps` 修正为 `throughput_pct`。
  2. `vendor/session.tcl`：`stage2_emergency_release` 移除 `ReleasePort` 不支持的 `-RevokeOwner` 参数；仅当 `revoke_owner=1` 且直接 `ReleasePort` 失败时，先执行 `ReservePort -RevokeOwner TRUE` 再 `ReleasePort`。
  3. `runs.py`：将 `LIVE_PROTOCOL_TIMEOUT_SECONDS` 从 `30.0` 调宽至 `60.0`（覆盖 RFC 2328 OSPF 广播网 40s Wait-Timer）。
  4. `native_plan.py`：`igmpv2_join_leave_steps` 移除多余预建 `MulticastHostGenProtocolParams`（`Rfc3918SetupJoinLeaveLatencyTest` 自建 `IgmpHostConfig`/`IgmpGroupMembership`/`Ipv4Group`，预建会导致 `Device 2` 成员关系悬空而 `stc::apply` 报错）。

## 2026-12-03 · 自定义真机机箱盘点、现场线速读取、Python SQLite 结果回读与 2 口真机首轮验证

- **通用真机机箱与现场线速读取**：`config/labs.json` 保持通用 `offline-demo`；`stc_labs(chassis=...)` 与 `runs.probe_chassis()` / `session.tcl` `stage2_probe_chassis` 支持对任意机箱 IP 做只读盘点（`ChassisConnect`，不预约端口），输出 `available_ports` 与 `in_use_or_connected_ports`；`runs.resolve_lab_profile()` 与 `server.py` 支持在 `mode="live"` 下直接把 `lab` 传入自定义机箱 IP（强制 `break_locks=false`，保留 `confirmed_by_user` 确认门控）；连接后 `_apply_detected_port_speeds()` 自动把 `UP` 端口的 `LineSpeedStatus` 换算为精确 bps，回填到 `sanity.detected_port_speed_bps`、`wiring` 与 `testcase.docx`（同步更新 `dsh/testcenter/SKILL.md`）。
- **真机联调修补四项真实缺陷**：
  1. **绕开 `tclsqlite3_64.dll` 浮点列损坏**：真机实测与独立复现确认 TestCenter 5.18 自带 `tclsqlite3_64.dll` 在 64 位 Tcl 下读取 SQLite `REAL` 列（及 `CAST(... AS TEXT)`）存在 ABI 损坏（如 `12.34` 读成 `0.0`、吞吐帧率/时延读成 `7.0597e+274`）。新增 `src/spirent_mcp/live_results.py` 改由 Python 原生 `sqlite3` 只读解析基准与原生 SQLite 结果库。
  2. **序列器 `"WAIT"` 状态与暂停异常**：`session.tcl` `stage2_sequencer_live_poll` 与 `stage2_live_stop` 补充将 TestCenter 5.18 序列器 `"WAIT"` 状态视为运行中，并在 `"PAUSE"` 时捕获 `PausedCommand` 原因报错。
  3. **全丢包误判与键名重复加引号**：`traffic.tcl` 优先采用原厂 `TxStreamResults -FrameCount`（修正 `512` 报成 `1024`），并修正 100% 丢包（`rx_frames=0`）时 `DroppedFrameCount=0` 把 `frame_loss_pct` 误算为 `0.0%` 的缺陷；同步修复 `session.tcl`、`traffic.tcl`、`native.tcl` 中 `stage2_json_obj` 键名重复加引号的问题。
  4. **原生设备真机 `apply` 校验**：`native_plan.py` 补充 `EmulatedDevice.PrimaryIf` 接口关系校验。
- **首轮 2 口真机实测通过项**（`10.132.238.189` Slot 1 `1/1`–`1/2` 接 `SW2 Fa0/14`/`Fa0/16`，现场读得 `SPEED_100M`，严格隔离 Slot 2）：R1/R2 预约释放与 `100M` 链路核对、`#23` 原生对象下发、R13 `stc_stop` 急停释放、R3/R5/R6 单/双向固定流（`0%` 丢包、`17.07 µs` 均延）、R10 普通广播转发（`513/513` `PASS`），以及 R4/R5/R6/R7 RFC 2544 吞吐（`100%` / `297,616.45 fps`）、时延（最大 `12.61 µs`）、丢包（`0%`）、背靠背（`297,620` 帧）四项全部 `PASS`。
- **单测与回归**：新增真机回归单元测试（`PrimaryIf`、`stage2_json_obj` 键名、序列器 `WAIT`、零收包 `100%` 丢包、自定义机箱盘点与线速解析、`live_results.py` 原生 `sqlite3` 读库），`ruff check .` 与全量 `pytest` 通过。

## 2026-12-02 · 真机执行链路、`stc_api` 配方扩展、课程模板 DOCX 与 30 题修补

- **真机执行闭环与安全拦截**：`stc_rfc2544`/`stc_rfc2889`/`stc_traffic`/`stc_protocol` 与 `stc_api` 新增 `mode="live"` 及 `confirmed_by_user` 确认门控（`live` 须先向用户展示物理拓扑、参数与通过门槛后再确认执行）；新增 `src/spirent_mcp/verdict.py` 实现实测指标/端口预期判定与接线摘要生成，`vendor/{session,bench,traffic,native}.tcl` 支持真机端口预约、发停流及计数采集；`config/labs.json` 仍保持仅 `offline-demo` 禁用真机。
- **能力与配方扩展**：`stc_protocol` 扩展支持多端口仿真与独立端口配置；`stc_api` 配方新增 `errored_frames_filtering`（`Rfc2889SetupErroredFramesFilteringTest`）与 `igmpv2_join_leave`（`Rfc3918SetupJoinLeaveLatencyTest`）。
- **课程模板 `.docx` 与标准 Markdown 用例**：接入 `src/spirent_mcp/templates/testcase_template.docx` 与 `src/spirent_mcp/report_docx.py`（动态生成 TestCenter ↔ DUT 拓扑图与课程 10 行测试用例表，`runs.py` 验证导出自动产出 `testcase.docx`，`stc_api(action="export_docx")` 支持汇总多条用例到 `output/reports/`）；同步更新 `dsh/testcenter/SKILL.md` 与 `references/methods-and-report.md` 的 Markdown 用例结构、协议默认条件与 `expect` 口径。
- **30 题查漏修补、项目审验与环境恢复**：针对 30 题全量排查修复 IPv6 地址字段（`#15`）、`ether_type` 映射（`#17`）、`ip_dst_prefix_length`（`#18`）、`rate_pct`（`#05`）、`monitor_port`（`#09`）、协议前置/预期标签（`#19`）与 `objects` 步骤摘要（`#23`）并复测 `#15/#19/#22/#23`；一轮全项目审核修复 `stage2_open`/`runs.py`/`verdict.py`/`native_plan.py`/`traffic.tcl`/`session.tcl`/`report_docx.py`/`benchmark_xml.py` 缺陷并将工作区重设为 `Medium Mandatory Level` 以支持非管理员直接运行 `.venv`。
- **二轮审查深层加固**：修复 `stage2_open` 异常部分端口残留及 `stage2_live_stop`/`stage2_protocol_live_*` 未捕获句柄异常；`runs.py` 应急释放前先关闭主桥接并回传 `stopped_observed`、防御 `$::stage2_ports` 未定义；`traffic.tcl` 聚合分口 `rx_by_port`、修正 `rx_ports=[]` 预期及原生结果回退；`verdict.py` 修复空 `rx_by_port` 误判、多接收口缺项、负值/非有限值与全失败 `failed_joins`；补齐 `bench_models` 双向单播目的校验、`traffic_models` `allow_inf_nan=False`、`report_docx` 步数/括号角色与 VLAN 前置条件及 `package_delivery` `dsh/tool-scope.mjs` 核验。

## 2026-12-01 · `stc_api` 通用化（阶段 A–D）及全项目审验修复与 `#17` 补测

- 修复 `scripts/build_api_catalog.py`（支持无描述属性行与无冒号 `Type`/`Default`/空格分隔 `Values`）并配合 `scripts/enrich_api_catalog.py` 重建清洗 `capabilities/api_catalog.json`（可建 `config_types` 空类型清零、拆分 `config_types`/`commands`）；`capabilities/command_policy.json` 收紧为 `allow_patterns`/`allow_exact` + 危险命令/外部进程与主机文件路径属性拦截（`ExternalProcessCommand`/`CommandLine`/`*FilePath`/`*FileName` 等）。
- 加固 `native_plan` 与 `native_xml`/`runs`/`bench_models`/`traffic_xml`：`Perform.args` 按真实列表属性限制列表入参、收紧列表启发式、`Perform.bind` 防护无父类型对象、修复 `Rfc2889ErroredFramesFilteringConfig` 标量/字符串 `LoadList` 与 `BURSTS` 时长校验并实测覆盖、拦截显式 `vlan_pcp=0` 静默丢失、修正 `kind="objects"` 未核参数时的 `xml_fields_verified`、释放 `_lock` 外部中断及 `bench_models` 严格类型与地址边界。
- 更新 `scripts/package_delivery.py`（全路径排除、强制 `project/` 根及无 `.git` 解包测试兼容）、`scripts/register_dsh.py`（revision 纳管 `capabilities/` 与 `config/`）、`scripts/generate_regression_fixtures.py` 与阶段 5 评分核查/文档（`docs/stage5-acceptance.md`、`docs/real-device-checklist.md`、`README.md`）。

## 2026-11-30（深夜）· #06 RFC 2889 learning 边界修复与复测

- 独立复核发现 `#06` 全量首轮未过：助手问了 RFC 2889 的“学习模式”并承诺
  `none`，但 `stc_rfc2889` 没有 `learning` 参数，导出 XML 实为
  `LearningMode=L2_LEARNING`/`EnableLearning=TRUE`，终稿未披露。
- `dsh/testcenter/SKILL.md` 与 `references/methods-and-report.md` 增加约束：
  RFC 2889 `forwarding`/`max_forwarding` 不得问学习模式、不得承诺关闭厂商
  默认二层学习；用户明确要求不学习时先说明工具边界。
- 23:00 单题复测 `#06` 通过（0 问、默认二层学习、无错误承诺）；按最新会话
  合并为 29/29（30 题口径 29/30），`docs/stage5-acceptance.md` 与 README
  同步记录首轮失败与复测结论。

## 2026-11-30（晚）· 阶段 5 全量复跑达标

- 在单一 HEAD 上全量复跑可执行 29 题（`#17` 负责人留测）：**29/29 通过，30 题口径 29/30，达到 ≥27/30 的达标线**。证据为 `output/verify/evidence.json`（29 个会话）、`case-bundles/`、`scores-final.json`；每条导出 XML 都用 `benchmark_xml`/`traffic_xml` 重新回读校验。
- `#22` 修复“确认前无正文”：原生计划先完整展示端口角色、参考值、占位编址与 VLAN 边界，再弹一次确认并用同一 `plan_id` 导出；本轮通过。
- TestCenter 预设工具面收敛到 12 个允许工具（10 个 `stc_*` + `ask_user_question` + `skill`）；`tools.restrict` 无法移除调用方作用域的 4 个只读工具（`working_directory` 与 3 个 MCP 资源工具），已记为已知告警并写入文档，它们不含文件读写/Shell/glob。
- 新增 `docs/stage5-acceptance.md` 的本轮结论与边界：`#27`/`#28`/`#29` 为能力缺口，`#30` 需台架 `port_speed_bps`；真机判定仍待开放。

## 2026-11-30 · 阶段 5 验收与交付治理

- 在 774e94d 上做 7 题定向复测（9 个会话）：06、15、24、26、29 修复；22 仍在确认前无可见正文，未通过；17 只做离线导出，不计通过。按系统提示词复核，9 个会话中只有 2 个真正加载 TestCenter 预设，且这 2 个仍暴露 `working_directory` 等 4 个禁用工具。
- 新增[阶段 5 验收现状](docs/stage5-acceptance.md)：首轮 16/30（72324b2）、综合检查点 23/29（db2ddae）、终轮 20/29（774e94d 前）、774e94d 后定向复测。27/30 达标线尚未达到；“29/30 等效”只是推算，不能作达标证据。
- 新增[真机测试清单](docs/real-device-checklist.md)，按 30 题列出真机验证点与通过标准；README 补真机边界、API catalog 来源与重建、清理与交付分类。
- 新增 `scripts/verify/`（隔离宿主、定向复测、会话证据采集，以及工具面与预设断言）与 `tests/data/stage5-prompts.json`（30 题）；`collect.py` 采集会话 preset persona 与 `STC_SERVICE_REVISION`，缺字段时只告警；新运行证据写入 `output/verify/`。
- `.gitignore` 增加 `*.zip`、`Microsoft/`、`node_modules/`。约 969 MB（924 MiB）的工作树快照保留原位，不作为交付包。
- 修复 Tcl 桥与运行队列：帧协议重同步（未换行厂商输出不再吞掉下一条回执）、失败导出保留 `pending.failed.xml`、`results.json` 写入重试与磁盘回退、去重等待返回共享回执并带 300 s 超时、`stop`/`panic` 幂等中断、诊断截断；运行时检查改用 Job Object fail-closed。
- 校验层：`broadcast_sanity` 按实际 `endpoints` 派生核对范围；`generated_streams` 更名为 `generated_stream_bindings` 并写明只核绑定；新增 `docs/regression/` 24 份真实厂商 XML 金标（gzip，附 params 与 manifest）及生成/校验脚本；原生 scoped 回读错误信息可读化。
- 契约层：拒绝 TX-only 端口写 `silent` 的 `expect`；`stc_api` 未知对象返回友好错误；原生计划 `_pending` 增加 1800 s TTL 与 32 条上限；Skill 去掉“错题本”式否定并补默认值口径；TestCenter 预设用 `dsh/tool-scope.mjs` 的 `ctx.tools.restrict` 收窄工具面；`register_dsh.py` 兼容 DSH 重写后的多行 patch 段。
- 测试：170 项收集，169 passed；唯一未运行项是宿主沙箱禁止命名管道导致的真实 stdio 用例。

## 2026-11-29 · 774e94d

- 收紧 TestCenter Skill 的确认与追问约束；为工具回执增加 sanity 元数据。
- 隔离 DSH 预设，使 TestCenter 服务和 Skill 在独立预设下加载；工具面仍未完全收敛，后续定向复测记录了 22 的交互缺陷。
- 本次提交 13 个文件、+488/−54。

## 2026-11-28 · 阶段 5 前修正

- 按原厂主序列的 CommandList 核对八种 RFC 配置，修正 RFC 2889 监听口在执行循环中的结果写入绑定。保留原有 XML 样本作为历史证据。
- 原生广播为各口生成独立 MAC 和 IPv4 地址并回读。原生对象计划按导出对象 ID 核对类型、父级、属性及关系。
- Tcl 在 Windows 下先挂起启动、绑定 Job Object 后再运行。启动、导出和收尾阶段接受的中断均处理整个进程树。
- 扩展组播、IPv4 广播、丢帧预期、RFC 2544 双向自定义流和学习控制，以及 RFC 2889 多口转发。背靠背试次时长默认 10 秒。
- 桌面一次加载 Skill 和完整参数表，普通测试按最终回执短答。注册时检查说明和运行代码的版本。清理建议列入 README，外层档案保留原位。
- DSH 普通聊天实测吞吐、学习速率、广播隔离。三次最终回复各 6 个非空行，导出后工具调用均为零。留存[真实工具记录及答复](docs/pre-stage5/desktop-check.json)。

## 2026-11-28 · 阶段 3–4

- 为 DSH 普通聊天接入 TestCenter Skill，统一方法选择、缺参追问、静默口填写和离线结果表述。
- 修正原生广播计划对 TestCenter 对象和 Sequencer 的查找，分别核对原厂序列、实际发送流和接收口绑定，保留已确认计划的离线 XML。
- 移除旧 orchestrator、toolkit、thin 服务、Fake 后端及对应测试。历史实现可从 `r9-baseline` 查看。
- 使用十个工具的接口测试和原厂 XML 回读回归覆盖当前服务。
- DSH 普通会话用 DeepSeek Flash（max）完成吞吐、MAC 学习速率追问与 VLAN 广播隔离三例。按 5.18 原厂说明补明每发送口地址数和含 FCS 的帧长口径。

## 2026-11-28 · 阶段 2

- 将 DSH 入口收敛为一个 `stc` 服务，支持原厂 RFC、流量、协议离线配置和需确认的原生计划。新增带 VLAN/IP 的吞吐与三端口监控证据。
- 从注册表发现 TestCenter，用独立的本机目录管理、检查 Tcl 依赖。Git 提交 `3808174`。

## 2026-11-28 · 阶段 1

- 用 TestCenter 5.18 原厂会话核实离线能力，保存吞吐 XML 并在图形界面重新打开。Git 提交 `838cd9f`。
