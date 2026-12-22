# DSH 的 Spirent TestCenter 测试助手

在 DeepSeek Harness 的 TestCenter 模式里描述要验证的网络行为。DSH 的 `testcenter` Skill 负责理解需求和追问，一个名为 `stc` 的 MCP 服务调用本机 TestCenter 5.18。当前默认台架 `offline-demo` 生成并回读原厂离线 XML，同时支持在开放 `mode="live"` 台架后按确认计划执行真机测试、实时停流与门槛判定，并自动产出课程模板 Word 测试用例（`testcase.docx`）。

普通测试会话一次加载选型说明和完整参数表。助手根据 MCP 的最终回执，输出标准 Markdown 测试用例并附带原厂 `xml` 与 `docx` 文件路径，明确端口、关键参数和待测/实测判定项。缺少关键条件时一次最多追问三项。

例如，可以说「用演示台架离线配一份吞吐测试，1/1 发到 1/2，64 和 512 字节，从 50% 线速开始，在 10% 到 90% 之间搜索」。如果只说「测下 MAC 学习」，助手应先确认想看转发是否正确、容量还是学习速率。

## 在 DeepSeek Harness 中使用

拿到完整交付包后，按[安装说明](INSTALL.md)解压并双击 **TestCenter.cmd**。重启 Harness，在插件列表中开启 **TestCenter**（`dsh-testcenter`），新建任务时点 **标准模式 → TestCenter**。在设置的 **Agent 预设 → 自定义** 里也可以查看。服务名为 `stc`，Skill 为 `testcenter`。用户自行在 DSH 选择账号、模型和思考强度。项目不需要读取桌面凭据库。

运行 `.\TestCenter.cmd check` 检查环境及注册，`.\TestCenter.cmd uninstall` 移除本项目的注册和安装器创建的虚拟环境，保留实验记录。每台电脑独立安装，在本机通过 stdio 启动。请勿复制某台电脑的配置、凭据或虚拟环境。

## 从源码开发

本项目从 Windows 上的 Git 工作副本运行。先安装 64 位 TestCenter 5.18 及其 Automation Tcl、HLTAPI 组件，再建立 Python 3.10 或更高版本的环境。

```powershell
py -3.10 -m venv .venv
.\.venv\Scripts\python -m pip install -e ".[dev]"
```

按[本机运行环境说明](docs/vendor-runtime.md)准备 TclX、tDOM 和 Tcllib。随后在项目根目录执行一次注册。注册脚本通过 [Harness 组合包机制](https://github.com/deepseek-ai/deepseek-harness/blob/master/docs/user/develop/basic/publish.zh.md) 将 MCP、Skill 和预设挂到同一个插件开关，指向当前工作副本。

项目内的 `dsh/cordis.patch.yml` 在目标电脑生成。它包含本机路径，不提交或分发。更新源码后可运行注册脚本刷新插件，保留用户启用状态。首次安装或升级 Harness 后建议用以下命令检查宿主版本和原厂环境。

```powershell
.\TestCenter.cmd install
.\TestCenter.cmd check
```

要交给其它 DSH 机器安装时，按[安装与接入说明](INSTALL.md)准备交付包、备份并注册 profile、做首次验收，以及需要时的卸载回滚。

## 能做什么

[原厂方法包清单与 30 题对照](docs/methodology-5.18.md)收录 TestCenter 5.18 的 75 个包。已有 RFC 工具能完整处理时直接调用。需要原厂包时按目的检索，再按包名读取该包的参数，使用已有 `stc_api` 预览和确认。61 个端口类包和 13 个零端口模板可离线导出。CloudStress 和 NFVI 的外部资源留空。DDOS 仅核对安装信息。详见[逐包验收结果](docs/methodology-acceptance.md)。

例如，在 TestCenter 模式中说“用 RFC 6349 的原厂方法配置 TCP 吞吐测试，offline-demo 的 1/1 当客户端，1/2 当服务器，沿用原厂默认值，先给我看计划”。也可用 `stc_methods(methodology="*")` 查分类，传具体包名查端口角色和关键默认值。使用 `fields=["IpVersion"]` 查指定字段，`detail=true` 查看完整参数表。无参 `stc_methods()` 返回能力摘要，原有四个高层工具的完整参数定义改用 `stc_methods(detail=true)`。

| 需求 | 工具 |
| --- | --- |
| 添加或选择台架、查看方法和参数 | `stc_labs`、`stc_methods` |
| 吞吐、时延、丢帧、背靠背 | `stc_rfc2544` |
| 转发、最大转发、MAC 容量与学习速率 | `stc_rfc2889` |
| 固定负载、普通广播与 VLAN 隔离 | `stc_traffic` |
| 单/多端口 BGP、OSPFv2、DHCPv4 仿真与伴随流配置 | `stc_protocol` |
| OSPFv2 撤路收敛、指定数量的前缀转发、有状态 HTTP/1.1 | `stc_protocol`（HTTP 仅离线） |
| 查询、停止单次任务、停止本服务所有活动任务 | `stc_status`、`stc_stop`、`stc_panic` |
| 查询原生 API、预览或确认原生计划/配方，以及多用例 `.docx` 汇总 | `stc_api`（`methodology`、`ospf_fib_search`、广播、错帧、加退组配方、通用 `objects` 与 `export_docx`） |

原生计划预览在顶层 `steps` 返回一次完整步骤，客户端原来读取 `parameters.steps` 时应改读 `steps`。服务端仍保存完整待确认参数。Methodology 预览另有 `effective_settings`，列出实际生效的关键设置和全部显式覆盖。核对结果见 `sanity.xml_verification`。有差异或未核实字段时 `xml_fields_verified` 为 false。

真机 `stc_rfc2544` 和 `stc_rfc2889` 立即返回 `run_id`。用 `stc_status(run_id=...)` 取最终回执。活动期间相同请求共用编号，输出选项沿用首次提交的设置。服务在本机按顺序执行。注册配置的单次工具调用上限为 480 秒，用户中断等待或客户端超时后任务可能继续。不要重新提交。离线导出仍直接返回文件。

`stc_status()` 列出本服务的活动任务和最近 5 个结束任务。阶段见 `stage`，耗时 `elapsed_sec` 包含等待时间。`progress.observed_loads` 和 `last_load` 来自原厂库已提交的逐档记录。数据库暂不可读时保留上次观测值。帧长序号按请求列表计算，不能推断当前未落盘负载或剩余搜索时间。

停止用 `stc_stop(run_id=...)`。处于 `stopping` 或清理阶段时继续查状态，分别核实停流与端口释放。中断的 RFC 回执列出 `reason`、`failure_stage`、`partial`，保留原厂错误。默认保存能取得的原始数据库和已有档位的 `partial_results.json`。指定 `save_raw_results=false` 时只保留诊断摘要。没有档位就注明缺失，未完成数据不参与最终判定。

[labs.json](config/labs.json) 预置四口 `offline-demo`（1/1–1/4）和八口 `offline-8`（1/1–1/8）。未指定台架时，选能覆盖请求的最小离线台架。八口真机的接线和分批方案见[真机清单](docs/real-device-checklist.md#八口固定接线)。端口角色由需求指定，物理速率未知。离线使用 `sth::connect -offline 1` 和 `SaveAsXml`。每次成功运行在 `output/runs/<run_id>/` 保存参数、日志、原厂 XML、回执和 `testcase.docx`。合并报告在 `output/reports/`。

`state=exported` 表示配置已被 TestCenter 接受。离线的 `rows` 为空，`verdict=NOT_EVALUATED`。核对字段、端口绑定和报文头可以发现配置错误；设备的吞吐、收发、丢包及通过条件留待仪表实测。

RFC 2544 支持纯二层或 IPv4 的自定义 VLAN 流、双向收发和学习模式选择。背靠背默认试次时长 10 秒。RFC 2889 转发支持两口、多口全互联和骨干拓扑。学习速率与地址容量按标准方案使用学习、测试、监听三口。原厂离线 XML 导出后，服务从主序列沿 CommandList 核对可执行循环和结果写入命令。[RFC 2889 地址容量与学习方法](https://www.rfc-editor.org/rfc/rfc2889.html#section-5.7)

普通流支持 IPv4/IPv6 组播、IPv4 有限和定向广播。定向广播需给目的前缀长度。全丢包预期用空的 `rx_ports` 配合静默观察口，有应收口时可设 `max_loss_pct`，默认逐流、逐应收口判定。总体丢包率另传 `loss_scope="aggregate"`，按所有应收帧合计，排除预期全丢的流。最大时延门槛用 `max_latency_us`，可与丢包门槛同时保留。每条应收流都需要有效接收帧和最大时延实测值。

`stc_protocol` 的 `ospf_convergence` 可配置两口撤路或三口主备切换。当前台架两口撤路在原厂序列校验时失败，三口切换尚未实测。只有原厂结果包含有效时长时才报告收敛时间。

`ospf_fib` 用两个 OSPFv2 邻居测指定数量的 Summary LSA，真机建邻稳定 5 秒后发流 10 秒。容量搜索用 `stc_api` 的 `ospf_fib_search` 计划，原厂二分迭代器同步变更通告数和目的地址数。逐前缀核对收发，上限通过只给出下界。本次短测的上限为 50 条，实测全部转发。设备入表、聚合和默认路由需另核对。`http` 仅配置有状态 HTTP/1.1 的连接速率、并发数与事务速率。详见[真机结果与接线](docs/real-device-checklist.md)和[离线依据](docs/stage5-acceptance.md#补充配置与原厂依据)。

真机台架可设置 `link_settle_sec`（默认 0，最多 120 秒），让交换机在链路 UP 后有时间进入转发状态。双向三层 RFC 2544 在 `stream` 内成对指定 `src_gateway` 和 `dst_gateway` 的 IP、MAC。固定流可显式选择 `prelearn=true` 在原连接上多跑一轮，先记录首轮数据，再确认停流并清零计数。回执的 `sanity.prelearn` 保留首轮证据，`rows` 对应第二轮。两轮发流均需纳入确认方案。

### 自定义三层学习

RFC 2544 自定义 IPv4 流选 `learning="l3"` 时需要两端主机。双向路由且给齐两端网关时默认按 /24 创建，直连时默认向对端解析。实际前缀不同须显式给出 `hosts`。单向路由的接收端 MAC 和网关无法从发送流推断，须一起提供，下面是可供离线导出的 `params` 示例。

```json
{
  "test_type": "throughput", "ports": ["1/1", "1/2"], "direction": "unidirectional",
  "frame_sizes": [128], "duration_sec": 60, "learning": "l3",
  "stream": {
    "src_ip": "192.0.2.2", "dst_ip": "198.51.100.2",
    "src_mac": "02:00:00:00:01:02", "dst_mac": "02:00:00:00:01:01",
    "src_gateway": {"ip": "192.0.2.1", "mac": "02:00:00:00:01:01"}
  },
  "hosts": [
    {"port": "1/1", "ip_addr": "192.0.2.2", "prefix_length": 24, "gateway": "192.0.2.1", "mac_addr": "02:00:00:00:01:02"},
    {"port": "1/2", "ip_addr": "198.51.100.2", "prefix_length": 24, "gateway": "198.51.100.1", "mac_addr": "02:00:00:00:02:02"}
  ]
}
```

配置沿用 5.18 的 `sth::emulation_device_config` 和 `sth::test_rfc2544_config`。XML 要核对项目中命名的 `traffic_host_*`、端口关联、地址和网关。原厂 Port 下还可能保留默认 Host。真机启动搜索前用 `sth::arp_control` 核对各端口回执、主机缓存和已指定的下一跳 MAC，见 `sanity.arp` 与 `arp_verified`。缺少证据时停止，不自动修改 DUT。只有已核实静态转发和反向 ARP 时才考虑 `learning="none"`。

### 核对低速发流

在千兆口上，64 kbps 对应 0.0064% 线速。TestCenter 5.18 的 RFC 2544 吞吐搜索默认分辨率为 1%，最小可设 0.001%，分别对应 10 Mbps 和 10 kbps。需要更细的对照时，用 `stc_traffic` 分别提交固定 `rate_bps`，每次一个档位。低速配置已通过离线 XML 回读，板卡实际能否发准仍需实测。

| 配置 | 发送速率的比较口径 |
|---|---|
| 固定流或协议随流的 `rate_pps` | 比较 `tx_target_pps` 和 `tx_pps` |
| `rate_bps` 或 `rate_percent` | 比较 `tx_target_bps` 和 `tx_l1_bps`。百分比使用发送口实测协商速率换算。另列 `tx_bps` 表示帧比特率 |
| RFC 2544 吞吐、时延、丢包 | 按原厂结果行读取 IntendedBpsLoad、OfferedBpsLoad 和 OfferedFPSLoad。双向结果是发送口合计，原有 `throughput_mbps` 对应 MbpsLineRate。无损吞吐要看 `throughput_pct` 和丢帧情况 |

固定流复用原厂 TxStreamResults，依据见 5.18 的 `HltAPI/SourceCode/trafficConfigTable.tcl`、`HltAPI/SampleScripts/hltapi/HLTAPI_ScaleTrafficTest.tcl`、`SampleScripts/ProcessingRealtimeResults.tcl` 和 `capabilities/api_catalog.json`。每轮独立取样，发流中跳过首次更新、重复和倒退的 CounterTimestamp。记录有效样本数、最小值、最大值及均值。少于两个有效样本或缺少换算所需的协商速率时，偏差留空。短测可能采不到足够的样本。

`tx_rate_error_pct` 为（实发速率 − 目标速率）÷ 目标速率 × 100%。正值表示发得偏快。该值只描述仪表报告的发送偏差，不参与丢包和时延判定，也不能单独证明串行链路带宽或仪表绝对精度。

样本不足时查看 `tx_rate_reason` 和 `tx_fresh_updates`。首次更新之后还需要两个有效样本，更新周期由仪表决定。可延长观察时间。仅供量级参考的 `tx_estimate_pps` 用发送帧数除以配置时长，`tx_estimate_l1_bps` 再计入以太网线速开销，均不可用于精度判定。

RFC 2544 吞吐回执保留原厂 `rows`，另在 `rate_analysis.derived` 中按行给出折算结果。CSV 同列原始值、折算值和每档时长。时延测试缺少转发帧率时不拿发送值替代。

| 字段 | 含义 |
|---|---|
| `tx_target_bps`、`tx_l1_bps`、`tx_pps` | 发送端的目标线速、实发线速和实发帧率。两个 bps 值均为以太网 L1 口径 |
| `throughput_pct`、`throughput_mbps` | 原厂 ThroughputRate 和 MbpsLineRate。负载字段不能直接当作转发净荷速率 |
| `throughput_fps`、`frame_fps` | 原厂 ForwardingRate 及其在折算数据中的引用，单位为帧/秒 |
| `effective_l1_bps_from_fps` | 转发帧率 ×（含 FCS 的以太网帧长 + 20 字节前导码、SFD 和帧间隙）× 8 |
| `ip_datagram_bps_estimate` | 仅显式无 VLAN 的 IPv4 流，假设无额外填充。转发帧率 ×（帧长 − 18 字节）× 8，含 IP 头 |

每档默认 60 秒，低于此值会提示 `short_duration`。若零丢帧、转发帧率低于或等于实发的 95%，且最大与最小时延差达到单档时长的 5%，提示 `buffer_suspected`。这是排查线索，不改原厂结果或用户门槛。例子中 1518 B、转发 20.88 帧/秒折合 256907.52 bps 以太网 L1。串行口速率需要结合实际封装另测。

## 真机边界

- 在 TestCenter 模式说「添加测试仪表 192.0.2.45，允许使用 2/1 和 2/2」。`stc_labs(action="add", chassis="192.0.2.45", ports=["2/1","2/2"], confirmed_by_user=true)` 将范围保存在 `%LOCALAPPDATA%\SpirentSTCMCP\labs\live-192.0.2.45.json`。省略确认参数只预览。添加不连接仪表，不覆盖已有台架。之后按台架名或 IP 选择，保存范围不代表端口可用。
- 默认合并 `config/labs.json` 和本机台架。若服务进程设置了 `STC_LABS_FILE`，只读取指定文件并停用对话添加。
- 用 `stc_labs(chassis="台架名")` 只读盘点。端口不可用时看 `reason`。`peer_not_registered` 表示未登记邻居，`peer_mismatch` 表示接线与记录不同，`peer_missing` 表示未发现原邻居。核实接线后可用 `stc_labs(action="bind_peers", chassis="192.0.2.45", expected_peers={"2/1":["Switch","GigabitEthernet1/0/2"]}, confirmed_by_user=true)`。按 `peer_chassis`、`peer_port` 的顺序逐口指定，保存时重新只读核对，只更新指定的本机台架端口。省略确认参数可预览。再查 `available_ports` 后决定能否预约。
- 预约前已拒绝时 `sanity.reservation_state=not_reserved`。连接中途失败后，只有只读复查确认空闲才报 `idle_after_failed_open`。状态不明时保留 `unconfirmed`，不能宣称释放成功。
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

`capabilities/api_catalog.json`（约 4.8 MB）由 `scripts/build_api_catalog.py` 从厂商 `stc::help` 文本导出生成，再经 `scripts/enrich_api_catalog.py` 幂等补充数值 `min`/`max`、命令 `handle_args` 与 `file_args`。原始 dump 约 6.6 MB，只在本机重建时需要，因体积且内容与机器环境相关而不入库（`output/` 已被忽略）。阶段 5 使用的快照在 `output/legacy-20261114/api_catalog_raw.txt`。

```powershell
.\.venv\Scripts\python scripts\build_api_catalog.py <stc-help-dump.txt> capabilities\api_catalog.json
.\.venv\Scripts\python scripts\enrich_api_catalog.py capabilities\api_catalog.json
```

输入须是逐条 `===== COMMAND <name> =====` / `===== TYPE <name> =====` 块的 UTF-8 文本；两个脚本只解析/丰富该文件，不连接 TestCenter。干净检出无法仅凭仓库重建原始 dump，需要在本机 TestCenter 5.18 Automation 环境中重新导出 `stc::help` 输出；`scripts/enrich_api_catalog.py` 对现有 JSON 可离线幂等重跑。

阶段 5 前复核修正了两条历史结论。阶段 2 的监听口样本只把端口写进了未执行的结果循环。阶段 3 的原生广播样本使用了重复的仿真地址。回归测试保留两份原件并要求识别这些问题。当前正确样本见[执行循环中的学习速率监听口](docs/pre-stage5/rfc2889-learning-monitor.xml)和[各端口地址独立的原生广播](docs/pre-stage5/native-2889-broadcast.xml)。

## 制作交付包

在 Git 工作副本运行 [打包脚本](scripts/package_delivery.py)。它收集项目运行源码、默认离线台架、原厂目录、报告模板、预设、安装器和使用说明。开发验收工具、个人配置、历史证据、虚拟环境和运行结果留在本机。真机台架请另存并通过 `STC_LABS_FILE` 指定。不要直接压缩工作树。

完整包使用已准备好的 [Tcl 扩展目录](docs/vendor-runtime.md)，带上运行文件和相应许可说明。默认生成到 `output/dist/spirent-stc-mcp-delivery.zip`。省略 `--tcl-runtime` 可打精简包，接收方须自行准备相同扩展。两种包都需要用户自行安装 TestCenter 5.18。

```powershell
.\.venv\Scripts\python.exe scripts\package_delivery.py --tcl-runtime "$HOME\AppData\Local\SpirentSTCMCP\runtime\5.18"
```

如需在未安装 Python 的目标电脑上使用，制作 **Full 包**。在构建电脑上用 Windows x64 Python 3.11 虚拟环境执行上面的打包命令，另传 `--python-embed <官方嵌入版ZIP>` 和 `--wheels <依赖目录>`。依赖目录应包含与 CPython 3.11 x64 匹配的全部运行依赖 wheel。打包过程通过 pip 本地安装到临时目录，不复制开发虚拟环境。目标电脑保留整个解压目录，在其中运行 `TestCenter.cmd`。

独立 MCP 客户端还可使用普通 wheel。执行 `python -m pip wheel --no-deps .` 即可构建，内含服务、台架、目录和模板。安装后用 `python -I -m spirent_mcp` 启动，结果默认保存在 `%LOCALAPPDATA%\SpirentSTCMCP\output`。DSH 用户请选择完整交付包，以便安装预设和 Skill。
