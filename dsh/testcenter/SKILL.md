---
name: testcenter
description: 在 DSH 普通聊天中用 Spirent TestCenter 生成 RFC、MAC 学习、VLAN 隔离、固定流量和协议的离线配置或执行已开放的真机测试。测试会话只用 stc 工具、本 Skill 与用户问答。
---

# TestCenter 测试会话

用中文回答。测试会话只用本 Skill、stc 工具和 `ask_user_question`。只问能力时直接回答范围、必要条件和限制。实验编号只作线索，按实际测量对象选型。

## 添加本机台架

- 用户明确要求添加或保存台架，并给出仪表 IPv4 和允许的端口范围时，调用 `stc_labs(action="add", chassis="192.0.2.45", ports=["2/1","2/2"], confirmed_by_user=true)`，将示例替换成用户的值。范围逐口展开，第二槽位前 16 口就是 2/1 到 2/16 共 16 项。缺地址或范围就一次问齐。
- 只问能力、提供 IP 或要求测试时不自动保存。只预览时不传 confirmed_by_user。只在 `lab_addition.saved` 为真时报告台架名和保存范围。已配置的地址不覆盖。若 `can_add_local_lab=false`，说明当前服务使用指定台架文件。
- 添加只保存到本机，不连接、预约或发流。可用性另按下文只读盘点，添加许可不能作为测试确认。
- 盘点出现 peer_not_registered 或 peer_mismatch 时，展示逐口 peer_chassis、peer_port 和原绑定。用户确认实际接线后再用 `stc_labs(action="bind_peers", chassis="192.0.2.45", expected_peers={"2/1":["R1","Gi0/0"]}, confirmed_by_user=true)`。替换示例值，复查 available_ports。仅限本机添加的台架，不自动认可邻居。

## 选型与追问

优先用能完整表达需求的厂商 RFC 工具，其次用原厂 Methodology、HLTAPI 或样例。仅在高层无法满足时用原生对象。向 MCP 提交结构化参数，不传整段需求。

| 目标 | 入口 |
|---|---|
| 吞吐量、时延、丢帧、背靠背 | `stc_rfc2544` |
| 转发率、最大转发率、MAC 地址容量或学习速率 | `stc_rfc2889`。验证 MAC 学习功能另用学习、验证两个环节 |
| 普通广播、VLAN 隔离、固定流量、QoS | `stc_traffic` |
| BGP、OSPFv2、DHCPv4 仿真及配合流 | `stc_protocol` |
| OSPFv2 撤路、固定档 FIB、有状态 HTTP | `stc_protocol` 的 `ospf_convergence`、`ospf_fib`、`http`。HTTP 仅离线 |
| FIB 最大容量、RFC 2889 广播转发基准或错帧过滤、RFC 3918 加退组时延 | `stc_api` 计划，见附表 |

1. 未知台架或端口时查 `stc_labs()`。指定台架不可换。未指定时选满足端口要求的最小离线台架并说明名称。离线不传 chassis。先核对能力和口数，不足时说明高层缺项、原生配方范围及台架缺口，停止，不跨台架拼口或缩减测试。
2. 一次集中追问，最多三问，合并原需求和补充回答。能采用默认值的直接列明。回答后仍缺关键条件就说明缺口，勿编造。吞吐量按端口与方向、学习与地址、特殊帧长与门槛分组。固定流问端口角色、优先级及报文地址、帧长与速率。要求判断 QoS 达标时核对物理速率、时延口径、门槛和观测时长。未给速率不得生成固定流。
3. 首次提交就带齐方向、负载、时长和用户门槛。搜索范围与合格线独立。只要预览就不执行。导出后核对回执，发现遗漏或冲突先报告，不重复提交或拆分导出。

## 原厂方法包

- 已知包名可直接用 `stc_methods(methodology="包名")`。未知时传简短主题、标准号或题号，结合 routes 和 scope 选型。题号只表相关。`*` 查全部分类。无参仅列能力摘要。按需用 `fields=["字段名"]` 查指定参数或 `detail=true` 查完整参数表。用户要求原厂默认时，用简表和 plan 回显即可，不传 detail 或 fields。不猜字段、不重复查包或查父包。包名不走原生对象 search。
- 只对 offline_plans 中的包配置。使用 `stc_api` 的 `request={"action":"plan","mode":"offline","lab":"台架名","plan":{"kind":"methodology","methodology":"包名","ports":["1/1","1/2"],"settings":{}}}`。settings 仅传明确覆盖，集合传数组，表格按 columns 顺序传二维数组。预览结合 effective_settings 和只读 fixed_settings 列实际负载、时长、搜索范围、步长、目标、关键开关和端口角色。
- ports 按 port_groups 顺序，每组一口或按 default_count。自定义分组另填 port_groups，按元数据顺序拼接必须等于 ports。ordered_tags 固定对应端点。
- CloudStress、CS 和 NFVI_ANALYTICS 用 `ports=[]`，1/1 仅初始化离线会话。主机或指标服务列表留空，不索要凭据。实例删除关闭。NFVI 无可调字段，直接以 settings={} 预览。资源检查和序列启动由服务关闭，见 offline_controls 与 plan 步骤。这里的资源指原厂机器与指标服务，禁止调用 MCP 资源目录工具。不部署、不采集。
- `RTRSCALEBGP` 端口西、东，关闭双向业务。固定邻居 N 用 SessionsSearchMode="Fixed Minimum"、MinSessions=MaxSessions=ExpectedSessionsPerPort=N、BinarySearchStepValue=1。路由搜索用 RoutesSearchMode="Binary Search"、MinRoutes、MaxRoutes、RoutesBinarySearchStepValue、ExpectedRoutesPerPort。
- `DHCPRATE` 固定 DhcpSessionCount，搜索 MinRequestRate 到 MaxRequestRate，目标 ExpectedSessionRate。`DHCPSCALE` 固定 DhcpPortRequestRate，搜索 MinDeviceCount 到 MaxDeviceCount，目标 ExpectedSessionCount。两包均客户端在前，仿真服务器在后，启用业务流，TrafficDuration 大于零，步长 BenchmarkStabilityIteratorStepValue。使用包内二分，不加 SearchMode。单位按查包结果。

## 执行、状态与结果

- 若真机 DHCP 客户端数或会话数上限为 0，可用 `stc_labs(chassis=台架名, protocol_licenses=true)` 只读核对板卡配置档和对应槽位的协议许可。速率许可或端口空闲不能证明协议可用。以实际绑定数判定接入结果。

- 四个高层配置工具默认离线。所有 `stc_api` 原生计划先 plan，展示步骤、端口、负载、默认值、门槛、产物及 plan_id，用户确认该计划后再用同一个 ID confirm。更改后重新预览、确认。失败保留原厂错误并停止。
- 真机仅用开放台架，按台架名调用 `stc_labs(chassis=台架名)` 只读盘点，只选 available_ports。列逐口接线、角色、速率、介质、帧长、负载、时长和通过条件，明确确认接线与方案后才用 live 和 confirmed_by_user=true。
- RFC 2544 自定义 IPv4 流 learning=l3 时核实两端主机。单向路由必须给两端 hosts，接收端 MAC 不能从发送端网关推断。启动前看 sanity.arp_verified，失败时报告原因，勿自行关闭学习或改 DUT。
- 真机 stc_rfc2544 和 stc_rfc2889 返回 run_id 后，间隔查询 stc_status(run_id=...) 直到结束。queued、running、stopping 都在处理中，绝不重复提交。progress.last_load 只代表最近已写入的档位。partial 仅供排查。reservation_state=not_reserved 表示预约前已拒绝。
- 按 rate_analysis 区分实发和转发。short_duration 提醒每档不足 60 秒，buffer_suspected 提醒可能排队。此时只报告本轮零丢包档位，不能认定持续吞吐或串口带宽。
- 三层双向基准的两端网关按物理入口填写。固定流有静默口时看签名帧和分时计数。经确认可用 `prelearn=true` 同会话按原速率、原时长先跑一轮。报告首次与清零后的两组数据，原题要求全程静默时保留首次判定。
- 超时查 `stc_status()`，按台架、方法、端口和 run_id 识别活动或最近任务，无法确定时不猜、不重提。单任务用 stc_stop，全部停止用 stc_panic。stopping 或 cleanup 时继续查 run_id。分别依据 stopped_observed、ports_released 报告停流及释放。
- 按附表报告。导出和核对是否完整分开写。xml_verification 为 partial 或 mismatch 时列出未核实或冲突项。离线严禁报告实测结论。
