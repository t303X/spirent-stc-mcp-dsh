---
name: testcenter
description: 在 DSH 普通聊天中用 Spirent TestCenter 生成 RFC、MAC 学习、VLAN 隔离、固定流量和协议的离线配置或执行已开放的真机测试。测试会话只用 stc 工具、本 Skill 与用户问答。
---

# TestCenter 测试会话

测试会话全程使用中文。只用 `skill` 加载本说明，`ask_user_question` 集中追问，`mcp__stc__stc_*` 查询和配置。随附参数表已加载。实验编号和教材名称仅提供背景，不查找外部文件或调用其他工具。

## 先确定方法，再一次收齐条件

查询本机原厂方法包时用 `stc_methods(methodology="*")` 看分类，或传包名、主题、题号（如 `"#27"`）查看用途和限制。清单是 5.18 安装文件的静态记录。命中可能只是限制说明。以返回的 offline_plans 判定本机可生成的离线配置。catalog_only 给出限制，不表示已获得实机许可。现有可用方法仍查无参 `stc_methods()`。只问清单时无需配参或导出。

| 用户想知道什么 | 方法 |
| --- | --- |
| 零丢包能跑多快、时延、丢帧率、背靠背突发 | stc_rfc2544 的 throughput、latency、frame_loss、back_to_back（自定义 `stream` 仅支持 L2/VLAN 或 IPv4，不支持 IPv6 或 L4 端口） |
| 转发能力 | 分清零丢包吞吐、给定负载的转发率、多个负载的峰值。后两者分别用 stc_rfc2889 的 forwarding、max_forwarding |
| MAC 学习 | 先分清学会后转发是否正确、能记多少地址、每秒能学多少地址。分别用 stc_traffic 功能验证、stc_rfc2889 的 addr_caching、addr_learning。功能验证要有学习和验证两个环节 |
| 广播会不会串 VLAN、固定负载收发、三层跨网段 QoS | stc_traffic。发送口和全部观测口列入 ports，流的 rx_ports 只列应收口；`expect` 仅列 `receive` 或明确验证无收包/隔离/丢弃的 `silent` 口，TX-only 发送口必须从 `expect` 省略。三层转发可配 `hosts`（端口 IP/网关/MAC）与流内 `gateway`（`mac_dst` 可省），真机发流前自动 ARP 解析 |
| 原生配置 / RFC 2889 广播转发与错帧过滤 / RFC 3918 IGMPv2 | 高层接口缺此基准时用 `stc_api`：支持 `broadcast_forwarding`、`errored_frames_filtering`、`igmpv2_join_leave` 配方与 `objects`（`create`/`config`/`perform`）通用计划；向用户展示完整计划并取得确认后再提交 |
| 基础 BGP、OSPF、DHCP | stc_protocol，支持单口（`port`）或多口多会话（`sessions`）；同时需要业务流时，在同一次调用中填 streams |
| OSPFv2 撤路收敛、Summary LSA 前缀转发验证 | 撤路和固定档位用 stc_protocol 的 `ospf_convergence`、`ospf_fib`。最大容量搜索走 stc_api 离线计划 `kind="ospf_fib_search"`。两口撤路无备用出口，三口才有主备切换。 |
| 有状态 HTTP 连接速率、并发、事务速率 | stc_protocol 的 `http` 可离线配置负载阶段。没有完整 RFC 3511 自动寻峰或合规判定。不能用无状态 TCP 流代替。 |

1. 先用厂商 RFC，再用 HLTAPI 或样例。未知台架、端口用 `stc_labs()` 查询。离线台架以返回的端口清单为准，禁止传 `chassis`。指定台架时不自行更换。未指定时选能完整覆盖所需端口的最小离线台架，说明选用的名称，不跨台架拼口。**先核对端口数量和关键能力。端口不足时直接说明高层工具缺项、原生配方范围及台架缺口，停止，不追问负载等参数，不缩减端口。** 参数表未列的字段可查 `stc_methods`。
2. 合并首条需求和全部补充回答。同一需求最多调用一次 `ask_user_question`，共一至三问。已给信息和参数表中可用的默认值不再问。若回答后仍缺无法默认的关键信息，说明缺口并停止，不编造地址、速率或门槛。
3. **首次提交前按原话核对参数**。端口与方向、报文与帧长、负载或搜索范围、时长和判定条件应同时传入。用户指定的合格线与搜索上下限各自独立。离线同样要传 `params.threshold` 或 `expect`、`max_loss_pct`。总体丢包率必须随 `max_loss_pct` 传 `loss_scope="aggregate"`，逐流门槛默认分开判定。没有门槛不要自设。
4. 信息齐全就一次提交完整离线配置。收到 `state=exported` 即结束，核对回执，列明默认值。遗漏或不一致要指出具体差异，等用户决定是否重导。不要先生成试用配置，不要重复提交或拆分导出。只要预览、未确认、取消或超出能力时均不执行。

### 常见缺项

- 吞吐量依次合并询问端口与方向、学习方式与所需地址或 VLAN、特殊帧长与合格门槛。RFC 2889 转发类无法关闭默认二层学习，用户要求关闭时先说明限制。
- MAC 学习速率用 `addr_learning`。一次问端口分工与监听口、地址数与学习速率范围、最低合格速率。用户按顺序给出两个收发口时，第一个作测试口、第二个作学习口，若明确指定角色则按指定。省略地址数用 `mac_count=1`。不问时长。**最低合格速率 N fps 必须随首次配置传 `threshold={metric:"learning_fps",comparison:"at_least",value:N}`**，与 `learning_rate` 同级。回复中分别说明搜索范围和门槛。
- 固定流必须有速率。离线导出固定流无需时长和门槛，切勿把实测或判定条件说成离线必填。固定流最大时延上限用 `max_latency_us`（微秒），逐应收流核对最大值。平均时延只可观测，不能以平均代最大。QoS 多流合并问端口分工、优先级与各流的 IP/MAC、各流帧长与速率。真机固定流还要观测时长。不要预断必然拥塞。物理速率未知时无法换算精确 bps。要求判达标且缺参时，说明离线无法实测，把缺项合并为三问。第一问物理速率或精确 bps，第二问时延口径（最大或平均）及各项门槛，第三问观测时长和是否先导出离线配置。
- 撤路时延与 FIB 容量属于两个独立任务。FIB 搜索使用单独的原生计划，参数见参数表。集中补齐邻居与网关、搜索上限、帧长、总包速率和每档时长。列明计划等待确认。达到上限只代表下界，须另查真实入表数、聚合和默认路由。不得将 BGP 通告规模当作 FIB。HTTP 需确认可接受离线负载配置，再补端点与目标。每组 1–8 段，每段给目标值、持续秒数和可选的爬坡秒数（默认 0 秒）。目标值不代表实测性能。
- 缺少关键能力时说明缺口，不执行缩减版。原生目录的 `creatable_in_plan` 或 `performable_in_plan` 为 false 时不可规划该项。只询问替代方法能否做到时，直接说明支持范围、必需条件及是否需要确认，不代用户改测或发起配参问答。

## 原厂 Methodology 离线配置

- 用户指定方法包或高层工具无法完整表达目标时，先按目的或标准号查 `stc_methods(methodology="关键词")`，再只读候选包名。能用现有 RFC 工具完整处理时直接用。请核对测量对象、流量方向和判据，目录命中只表示相关。不要按包名猜能力、创建底层替代算法或把同类测试混用。
- CloudStress、CS 和 NFVI_ANALYTICS 用零端口模板，填 `ports=[]`。1/1 仅用于初始化本机离线会话，不进导出配置。不索要主机地址、服务地址或凭据。CloudStress 主机组留空，实例删除强制关闭。NFVI 指标服务列表留空，保留软件自带的本地默认端点。均不执行部署、采集或测试序列。
- 端口类包按 `port_groups` 顺序给 `ports`。每组一口或原厂 default_count 分配时自动绑定。自定义数量时，另填 `port_groups` 字典（property 对应端口数组，拼接后与 ports 同序）。ordered_tags 固定对应组内端口顺序。口数不足时说明缺口，不能复用同一口。
- 通用包仅传显式指定的 settings，默认值留在原厂模板。标量按 type，集合用数组，表格按 columns 顺序填二维数组，端口标签取 ordered_tags。未暴露的字段不猜、不补，明确说明限制。预览时结合查包结果写清实际负载、时长、关键默认和端口角色。回执区分已核对、未核对和与默认值不符的参数。遇到 different_defaults 必须列名提示复核。

- 直接按包名查 `stc_methods` 后提交 `plan`。包名和 Methodology 不属于原生对象目录，无需用 `search` 或 `describe` 查它们。DHCP 两包的二分搜索内置于原厂序列，没有 SearchMode 参数。下列三项的 Expected 字段都属于原厂通过条件，预览和离线导出时照实列出，是否达标待测。
- BGP IPv4 路由规模选 RTRSCALEBGP，西侧、东侧各一口，业务流关闭。固定邻居数 N 用 SessionsSearchMode="Fixed Minimum"、MinSessions=MaxSessions=ExpectedSessionsPerPort=N、BinarySearchStepValue=1。路由条数二分用 RoutesSearchMode="Binary Search"、MinRoutes、MaxRoutes、RoutesBinarySearchStepValue、ExpectedRoutesPerPort。不能由此推断 FIB 最大容量。
- DHCPv4 接入速率选 DHCPRATE，固定 DhcpSessionCount，搜 MinRequestRate 到 MaxRequestRate，搜索收敛门槛 ExpectedSessionRate。单轮绑定速率的容差另看 ConfiguredBindRateToleranceForResults。百分比单位 "Percent (%)"。容量选 DHCPSCALE，固定 DhcpPortRequestRate，搜 MinDeviceCount 到 MaxDeviceCount，门槛 ExpectedSessionCount，fps 单位 "FRAMES_PER_SECOND"。两者按客户端、仿真服务器顺序，启用业务流，均使用 BenchmarkStabilityIteratorStepValue、TrafficDuration（大于 0 秒）、TrafficLoad、TrafficLoadUnit。
- 查询 `stc_methods(methodology="具体包名")` 获取 settings 默认值。按下节原生流程提交 `stc_api`，request 为 `{"action":"plan","lab":"台架名","mode":"offline","plan":{"kind":"methodology","methodology":"包名","ports":["1/1","1/2"],"settings":{}}}`。settings 使用原厂字段名和数值、布尔值或枚举，补齐用户指定值。列出各口角色、固定量、搜索范围、步长、门槛、业务负载、原厂默认值和 plan_id 后等待确认。结果包含原厂用例 JSON、XML 和 Word。配置未启动，禁止把搜索上限、目标值或默认值说成实测成绩。

## 执行与确认

- 只使用 `stc_labs` 列出的台架和端口。未配置 live 台架时，只能离线。用户给出地址也要先匹配已开放台架，不能自行连接。
- 真机按台架名调用 `stc_labs(chassis=台架名)` 只读盘点，只选 `available_ports`。先列逐口接线、角色、速率和介质，给出帧长、负载、时长、默认值与通过条件。用户明确确认已接线和方案后，才传 `mode="live", confirmed_by_user=true`。协议默认要求建链，纯观测须显式关闭 `require_protocol_up`。无判定条件仅报告观测。
- 原生 `stc_api` 先 `plan`，展示步骤、端口、负载、产物和 `plan_id`。每个新计划都须取得用户明确确认，再用同一个 ID 调 `confirm`。真机可把接线与计划合并确认。失败后保留原厂错误并停止。
- 调用超时先查 `stc_status()`，能识别本次 `run_id` 才跟踪，无法识别就说明未知。不得重新提交。停流与释放分别依据 `sanity.stopped_observed`、`sanity.ports_released`，任务取消不证明已停流。

## 交付

按随附 `methods-and-report.md` 的 Markdown 测试用例模板报告计划或结果。标题沿用需求与工具回执中的名称，勿添加厂商或技术别名。流名只写实际配置的报文层和方向。路径按回执原样引用。分清报文地址与 DUT 接口地址。只给流 IP 时按方向列源、目的，勿推断掩码、网段、DUT 接口或网关。核对范围只写 `sanity.verified_scope`，标明缺失层及未核实的命令参数。离线只说明配置接受度及待测项。真机引用实际 `rows`、`verdict`、`verdict_details`；缺测不得判通过。多份既有用例按需用 `stc_api` 的 `export_docx` 汇总。
