# 参数、配方与测试报告口径

四个配置工具的外层参数为 `lab, params, mode="offline", confirmed_by_user=false, include_charts=true, save_raw_results=true`（`mode="live"` 时必须经用户确认接线/方案后传 `confirmed_by_user=true`；`include_charts` 默认 `true` 在 `.docx` 内嵌实测数据表与结果图表截图并产出 `result_chart.png`，`save_raw_results` 默认 `true` 在真机运行后留存原厂 `.db` 与 `results.csv`，用户明确要求关闭时才传 `false`）。台架、端口、速率等明确需求优先。下表默认值**仅适用于 stc_rfc2544、stc_rfc2889、stc_traffic、stc_protocol 四个配置工具**；stc_api 的通用 `objects` 计划与各配方**必填项**没有服务默认值（配方可省参数见“原生计划”）。

| 方法 test_type | 特有默认参数 | threshold.metric |
|---|---|---|
| throughput | 60 秒，线速二分 1%–100%，10% 起始，分辨率 1%，步进参数 10% | throughput_pct |
| latency | 60 秒，负载 10/20/30/40/50% | latency_us |
| frame_loss | 60 秒，从 100% 降至 10%，每次减 10 个百分点 | frame_loss_pct |
| back_to_back | 10 秒，100% 线速 | burst_frames |
| forwarding | 30 秒，线速二分 1%–100%，10% 起始，分辨率 1%，步进参数 10% | forwarding_fps |
| max_forwarding | 30 秒，负载 10/20/30/40/50% | forwarding_fps |
| addr_caching | 固定学习速率，搜索地址数。只填 `address_count={min_count:1, initial_count:20480, max_count:65536, learning_rate_fps:1000}`，不传 `learning_rate` | address_count |
| addr_learning | 固定地址数，搜索学习速率。只填 `learning_rate={mac_count:1, min_fps:1488, initial_fps:1488, max_fps:14880}`，不传 `address_count` | learning_fps |

地址容量与学习速率测试推荐使用三口 pair，按测试口、学习口、监听口填写。两口也可配置和测试，省略监听口时只能观察学习口的转发，无法核验独立监听口上的泛洪。学习帧从学习口发出，验证帧从测试口发往学习口。按 RFC 2889 §5.8 核验学习速率时，每轮保持地址数不变，验证帧应全部正确转发至学习口，若有监听口，其收到的测试泛洪帧应为零。物理线速未知时，1488 fps 只按学习帧速率表述。以满足这些条件的最高学习速率报告结果。简报只需写这一项待测条件。[RFC 2889 §5.8](https://www.rfc-editor.org/rfc/rfc2889.html#section-5.8)

RFC 2544 与 RFC 2889 默认帧长 64/128/256/512/1024/1280/1518 字节（含 FCS）；RFC 2544 及 RFC 2889（`pair`/`backbone`）均默认单向、试次 1 次（`trials` 统一写“试次 N 次”或“运行 N 轮”，严禁写“往返 N 次试次”）。普通流 `traffic` 的 `frame_size` 必填，`traffic`/`protocol` 没有 `trials`/`direction` 参数。RFC 门槛可省；用户指定时填写 `threshold={metric,comparison,value}`，`comparison` 用 `at_least` 或 `at_most`。百分数负载/速率用 `0`–`100`（`> 0` 且 `<= 100`）的数字。门槛 `threshold`、`max_loss_pct`、`max_latency_us` 和判定范围 `loss_scope` 保存在运行参数及回执中，原厂 XML 不含这些判定条件（`sanity.thresholds_in_xml=false`）。离线只保留条件，尚未判定。

**字段别混用。** RFC 使用 `frame_sizes` 列表；搜索用 `search.min_pct/start_pct/max_pct`，`latency`/`frame_loss`/`max_forwarding` 用 `loads_pct`，`back_to_back` 固定负载用 `rate_pct`。普通流 `Stream` 使用 `frame_size`、`tx_port/rx_ports`、`mac_src/mac_dst`，速率三选一 `rate_pps/rate_bps/rate_percent`，标签优先级用 `vlan_user_priority`，IPv4 地址用 `ip_src_addr`/`ip_dst_addr`，IPv6 地址用 `ipv6_src_addr`/`ipv6_dst_addr`，四层传输用 `l4_protocol`（`"tcp"`/`"udp"`）配合 `tcp_src_port`/`tcp_dst_port` 或 `udp_src_port`/`udp_dst_port`。RFC 2544 自定义 `stream` 用 `src_mac/dst_mac`、`src_ip/dst_ip`、`vlan_pcp`。观测时长与静默预期保存在回执参数中。真机按流签名计数。配置了 `vlan_id` 发送带 802.1Q 标签的流时，接线拓扑中 DUT 对接端口应建议为放行对应 VLAN 的 Trunk/Tagged 口（切勿写成不带 Tag 的 Access 口）；未配置 `vlan_id` 的流只表述为“导出流配置不带 VLAN 标签”，严禁写成“输出口未进行去标签处理”；仅在配置带标签流且测试出口去标签时说明期望收帧已去标签并按流签名匹配，不能同时称接收口收到带标签帧。

RFC 2544 的 `learning` 默认 `none`，二层 MAC 学习用 `l2`，三层学习用 `l3`。**RFC 2889 的 `forwarding`/`max_forwarding` 没有 `learning` 参数**：导出使用厂商默认的二层学习（`EnableLearning=TRUE`、`LearningMode=L2_LEARNING`），`stc_rfc2889` 无法关闭；不得把学习模式作为提问项，也不得承诺 `none`。用户明确要求不学习时，先说明该高层工具无法关闭并询问是否接受厂商默认。`addr_caching`/`addr_learning` 的地址数与学习速率是另一类参数，按下文“地址容量/学习速率”条目填写。`stc_rfc2544` 自定义 `stream` 仅支持纯 L2（Ethernet/VLAN）或 IPv4（`src_ip`/`dst_ip`），**不支持 IPv6 自定义流或 L4 端口**。纯二层 VLAN 流填写 MAC 与 `vlan_id`，IPv4 地址按源、目的成对填写。双向用 `direction="bidirectional"`。吞吐/三层条件不清时将最多三问留给端口与单/双向、地址学习模式（`none`/`l2`/`l3`）及所需 IPv4/VLAN/MAC（不要把 `learning` 问成“哪层封装”，也不要提供 IPv6 选项）、可选门槛或特殊帧长。直接采用适用的帧长、时长和搜索默认值，勿逐项问默认值。厂商允许地址测试省略监听口，完整核验泛洪仍需监听口。厂商可导出的简化配置和服务默认取值不能代替 RFC 全部实验条件。

RFC 2889 单向 `pair` 由第一个业务口向第二个发送，单向 `backbone` 由首个业务口向其余业务口发送。用户明确双向时用 `direction="bidirectional"`。多口全互发用 `mesh`。专用 `monitor_port` 列入 `ports`，三口 pair 默认第三口监听。报告按回执 sanity.traffic_paths 逐口写明“A 发送、B（与 C）接收”。direction="unidirectional"（或 sanity.direction="unidirectional"）时严禁写 ↔、“互发”、“双向”或“往返”。

地址容量 `addr_caching` 仅用 `address_count`（含固定的 `learning_rate_fps`），学习速率 `addr_learning` 仅用 `learning_rate`。两者均不支持 `duration_sec`。按表中默认值补齐用户未指定的学习参数。合格速率单独填 `threshold.metric="learning_fps"`，离线也适用。

普通流的 IPv4/IPv6 组播目的 MAC 分别按 IP 映射成 01:00:5e / 33:33 地址。IPv4 广播 MAC 为 FF:FF:FF:FF:FF:FF，定向广播另填 `ip_dst_prefix_length`（`1–30`）。固定流 `frame_size` 范围为 `64–16383` 字节。IPv4 DSCP 用六位 `ip_dscp`（0–63），802.1p 用 VLAN 标签中的 `vlan_user_priority`（0–7），优先级层次不明时问清后再配置。指定 l3_protocol 为 ipv4 或 ipv6 时禁止填写 ether_type。纯 IPv4 流省略 L4 类型及端口；明确要求 TCP 或 UDP 时才明示类型并填写两个传输端口。跨网段三层转发/DSCP QoS 场景可在 `stc_traffic` 选配 `hosts`（每项含 `port`、`ip_addr`、`prefix_length`、`gateway`、`mac_addr`、可选 `vlan_id`/`vlan_user_priority`/`enable_ping_response`）并在 IPv4 流中填写 `gateway`（此时 `mac_dst` 可省略，由真机发流前自动执行 ARP 解析目的 MAC 并响应 DUT ARP；可选 `arp_resolve` 默认在配置了 `hosts` 或 `stream.gateway` 时自动启用）。同口多条流建议填写区分性 `name`（如 `High`/`Medium`/`Low`），图表与报表将优先按 `name` 展示。

预期全丢时流内 `rx_ports=[]`，观测口在 `expect` 标 `silent`。`expect` 仅填写 `receive` 或明确需观察无收包/隔离/丢弃的 `silent` 端口，TX-only 发送口必须从 `expect` 中省略。正常收流用 `receive`，仅给定上限时填丢包率 `max_loss_pct`、最大时延 `max_latency_us`。两者可同时设置，时延按每条应收流的最大值核对。总体丢包率用 `loss_scope="aggregate"`（总丢帧数除以总应收帧数，每个应收口计一份，静默流不计）。省略时按每流、每应收口检查。真机分别判定收包、丢包和时延，缺测不可判通过，均未设置才仅报告观测。百分比是发送口线速的比例。只有各发送口与出端口物理速率均相等，才可直接相加发送百分比衡量出口负载。线速未知时说明这个前提，不得断言一定拥塞。队列保底和丢弃取决于硬件队列与调度配置，须实测。含糊的拥塞/QoS 多流需求一次归并最多三问：① 收发端口及角色；② 各流的优先级类型和取值、源/目的 IP 与 MAC；③ 各流帧长和速率。提问中严禁编造占位 MAC/IP 序列或推荐未经实测的默认优先级方案，不单独问时长，不把跨口汇聚当作必然拥塞。

**协议必填项。**
- **单口模式**：`protocol`、台架端口列表 `ports`、单个运行协议的 `port`（配合下列字段），可选 `streams` 与 `require_protocol_up`（真机默认 `true`，校验协议建链/绑定，可显式设 `false` 仅观测）。
- **多口多会话模式**：`ports` 与 `sessions` 列表（每项含 `port`、`protocol` 及对应协议字段，同端口同协议仅限一条），可选 `streams` 与 `require_protocol_up`。

| protocol | 字段 |
|---|---|
| bgp | local_as、remote_as、local_ip_addr、remote_ip_addr、next_hop_ip、netmask（前缀长度）、local_router_id |
| ospf | intf_ip_addr、gateway_ip_addr、intf_prefix_length、router_id、area_id、network_type（broadcast/ptop/native） |
| dhcp | mac_addr、num_sessions、request_rate、release_rate |

协议与配合流用一次 `stc_protocol` 调用，按普通流字段填写同一个 `params.streams`，`ports` 包含所有协议口、收发口及观察口（任何协议口不得在 `expect` 标为 `silent`）；有流时才填写相应的 `expect` 和观测时长（`mode="live"` 带流时 `duration_sec` 必填）。离线纯协议方案省略观测预期、时长及丢包门槛；但**注意 `stc_protocol` 的 `require_protocol_up` 默认为 `true`**（未显式传 `false` 时，真机执行默认校验 BGP `ESTABLISHED` / OSPF `FULL` / DHCP `currently_bound == num_sessions` 并判 `PASS`/`FAIL`），仅当显式设 `require_protocol_up=false` 且无流门槛时真机才判 `OBSERVED`。

**三种仅供离线配置的高层协议方案。** 使用 `stc_protocol(lab, mode="offline", params)`，以下 `protocol`、`ports` 与各参数同级，省略 `streams` 和 `require_protocol_up`。不调用原生计划或控制命令。

- OSPFv2 以下方案均填 `ports`、按端口顺序的 `sessions`（每项含 `port`、`protocol:"ospf"` 及上表的完整 OSPF 参数）、`prefix_start`（首个网络地址不带斜线）、`prefix_length`、`route_count`。各链路网段分开，Router ID 各异。
- `protocol:"ospf_convergence"` 为原厂撤路向导，第一口为入口，第二口为主出口，可选第三口为备用出口。各口区域与网络类型相同。默认 `frame_size=128`、`load_pct=10`、`max_convergence_sec=70`（等待上限）。测试流、撤路、采样、测量与恢复由厂商序列完成。两口只观察撤路影响。无测量数据时不给毫秒数。
- `protocol:"ospf_fib"` 限两口，第二口通告 Summary LSA，第一口逐前缀发流，另填 `frame_size` 和总速率 `rate_pps`，`metric` 默认 1。只覆盖指定档位。
- FIB 最大规模走 `stc_api` 的 `request={"action":"plan","mode":"offline","lab":"台架名","plan":{"kind":"ospf_fib_search",...}}`。plan 平铺上述两口 ospf_fib 字段，route_count 是搜索上限，另填每档 `duration_s`，`min_routes` 默认 1，`settle_s` 默认 5 秒，原厂二分精度 1 条。每档按前缀独立流验证预期口收发相等且无重复。离线导出不能判定容量。
- `protocol:"http"` 按客户端、服务端列两个口。每个 `profiles` 数组元素填 `metric`（`cps` 新建连接/秒、`concurrent` 并发连接数、`tps` HTTP 事务/秒）、`client`、`server`（各含 `ip_addr`、`gateway`、`prefix_length` 默认24、`mac_addr`）、`phases`（1–8 段，每段 `target`、`steady_sec`、可选 `ramp_sec` 默认0）。每组独立 IP 与 MAC。每组可设 `server_port` 默认80、`response_bytes` 默认64、`max_open_connections` 默认4096。并发目标不得超过连接上限。HTTP/1.1，CPS 关闭长连接，其他开启，各组关闭流水线。多组为独立负载，不等于串行测得各自峰值。

**原生计划。** `stc_api` 的外层仅有 `request`。查目录用 `{action:"search"或"describe",query}`：`search` 会同时返回匹配的 `config_types` 与 `commands`（含 `kinds`、`creatable_in_plan`、`performable_in_plan` 与 `truncated`）；`describe` 返回完整参数规格及可执行标志。查特定 RFC 基准时可按 RFC 编号（如 `"3918"`、`"2889"`）与协议名同时检索；先确认关键对象/命令的 `creatable_in_plan`/`performable_in_plan` 均为 `true` 才可预览，为 `false` 或端口不足时直接说明缺口并停止。预览用 `{action:"plan",lab,plan,mode:"offline"|"live"}`：

- **`kind:"broadcast_forwarding"`（RFC 2889 广播转发配方）**：必填 `ports`（至少 3 口、最多 15 口，首口发、其余口收）、`frame_sizes`、`duration_sec`、`min_pct`、`initial_pct`、`max_pct`（均无服务默认值，未提供时标“暂用参考值（待确认）”，不得称默认值），可选真机 `threshold`（`forwarding_fps`/`throughput_pct`）。若用户未给 `frame_sizes`/`duration_sec`，应在确认 `plan_id` 时**一并**确认这两项暂用参考值，收到确认答复即可提交同一 `plan_id`（勿先仅问参数再重复询问同一 `plan_id`）。`preview` 自动生成占位 `endpoints`（`02:00:00:00:00:0N`、`198.18.0.N/16`，仅 MAC+IPv4，非五元组）并展开为 `EmulatedDeviceGenParams` + `DeviceGenConfigExpand` + `Rfc2889SetupBroadcastFrameForwardingTest` 步骤；仅生成纯 L2 EthernetII 广播帧（`ff:ff:ff:ff:ff:ff`），`sanity.absent_layers` 为 `vlan`、`l4_5tuple`。
- **`kind:"errored_frames_filtering"`（RFC 2889 错帧过滤配方）**：必填 `ports`（2–15 口；`PAIR` 须正好 2 口）、`duration_sec`、`loads_pct`，可选 `traffic_pattern`（`PAIR`/`MESH`/`BACKBONE`，默认 `MESH`）、`trials`（默认 1）、`enable_crc`/`enable_undersize`/`enable_oversize`（默认全开，至少开一类）、`crc_frame_size`（默认 64）/ `undersize_frame_size`（默认 63）/ `oversize_frame_size`（默认 1523）/ `max_legal_frame_size`（默认 1518）及可选真机 `threshold`（`metric:"rx_error_frames", comparison:"at_most"` 与必填 `value`，如 `0`）。展开为设备与 `Rfc2889SetupErroredFramesFilteringTest`。
- **`kind:"igmpv2_join_leave"`（RFC 3918 IGMPv2 入组/离组时延配方）**：必填 `ports`（2–9 口，首口为组播源、其余口为 IGMPv2 主机口）、`frame_sizes`、`loads_pct`、`group_counts`（1–32000），可选 `group_ip_base`（默认 `225.0.0.1`）、`group_ip_step`（默认 `2`）、`trials`（默认 1）及可选真机 `threshold`（`join_latency_us`/`leave_latency_us`/`frame_loss_pct`）。展开时固化每口独立网段（`198.18.<N>.1/24`）、`DeviceGenTopLevelIf -> Ipv4If`、`MulticastHostGenProtocolParams(IGMP_V2)`、`LearningFreqMode=LEARN_EVERY_TOPOLOGY_CHANGE` 与 `Rfc3918SetupJoinLeaveLatencyTest`。
- **`kind:"objects"`（通用步骤计划）**：填 `ports`、`steps`（最多 64 步，无自带观测时长；若 `mode="live"` 下发固定流未配时长，服务默认观测 `10` 秒），端口别名从 `port1` 起，项目根别名为 `project`。每步按 `op` 区分：
  - `op:"create"`（默认可省）：`name`、`object_type`、`parent`（默认 `project`；注意 `EthIIIf`、`VlanIf`、`Ipv4If`/`Ipv6If` 均是 `EmulatedDevice`/`Host`/`Router` 的直接子级，如 `parent:"dev1"`，切勿把 `VlanIf` 的 `parent` 设为 `eth1`）、`attributes`（标量，不含 `handle`）、`targets`（关系名→别名列表，如 `AffiliationPort`、`SelectedPort`、`StackedOnEndpoint`、`TopLevelIf`；层叠关系靠 `targets:{"StackedOnEndpoint":["eth1"]}` 逐层向上挂载）。最底层接口 `EthIIIf` 的 `targets` 留空。
  - `op:"config"`：`ref`（必须是先前 `create` 的对象别名，不能是 `portN`/`project`/`bind`）、非空 `attributes`/`targets`。
  - `op:"perform"`：`command`、`args`（非句柄可写参数，支持标量或列表）、`refs`（来自目录 `handle_args` 的句柄参数→别名列表）、可选 `bind`（当 `readonly` 含 `ReturnList` 时捕获返回句柄为新别名）。

展示完整计划、接线角色与 `plan_id` 并等待用户明确确认后，才可发 `{action:"confirm",plan_id,confirmed_by_user:true}`。

**回执核对字段。** `sanity.verified_scope` 只列出导出 XML 中已逐字段回读比对的方面（`stc_traffic` 含 `ports`、`l2_ethernet` 及已配的 `vlan`/`ipv4`/`ipv6`/`gateway_mac_resolution`/`tcp`/`udp`/`l3_hosts`；广播为 `ports`、`endpoints_mac_ipv4`、`ethernet_broadcast_mac`、`frame_sizes`、`rate_search`、`sequencer`；错帧过滤为 `ports`、`endpoints_mac_ipv4`、`errored_frame_types`、`loads_pct`、`sequencer`；IGMPv2 为 `ports`、`endpoints_mac_ipv4`、`igmpv2_hosts`、`frame_sizes`、`group_counts`、`loads_pct`、`sequencer`；原生对象为 `ports`、`native_objects`、`relations_and_attributes`，含 `perform` 时追加 `perform_state_completed`），不在列表中的层未核对。`sanity.absent_layers` 列出确认不存在的层（如 `vlan`、`l4_5tuple`）。`sanity.consumed_aliases`、`sanity.created_by_perform` 与 `sanity.unverified_args` 记录被后继命令消耗的别名、`perform` 新增对象以及仅验证命令完成（尚未逐字段映射进 XML）的参数；回复时不得将 `unverified_args` 表述为已在 XML 中逐字段核对。当 `unverified_args` 为空且上述 scope 全部匹配时 `sanity.xml_fields_verified=true`，存在 `unverified_args` 时为 `false`；`traffic_sent=false` 表示离线未发流。真机回执另含 `rows`、`verdict`（`PASS`/`FAIL`/`OBSERVED`/`NOT_EVALUATED`）、`verdict_details`、`sanity.port_links`、`sanity.arp`（配置 `hosts`/`gateway` 并解析时）、`sanity.stopped_observed` 与 `sanity.ports_released`。

**回复格式（标准 Markdown 测试用例）。** 无论是原生计划预览、`mode="offline"` 离线导出，还是 `mode="live"` 真机前置确认与执行结果报告，都统一使用以下 Markdown 测试用例结构作答（按实际字段省略未用项；未配置并核对 L3 IP + L4 TCP/UDP 时严禁声称“五元组已核对”；试次按“试次 N 次”，单向严禁写双向/↔）：

```markdown
## TestCenter 测试用例：<测试名称>

### 1. 基本信息与状态
- **测试方法 / 工具**：<方法或配方名称。涉及原生基准时，点名对应高层工具及其缺失的测试类型，再写原生配方支持的步骤。台架不足也须分别说明这两项。>
- **目标台架 / 模式**：<lab>（<offline / live>）
- **当前状态 / 结论**：<待用户确认真机接线与通过条件 / 待确认（plan_id=...） / 离线配置已导出（未发流） / verdict（PASS/FAIL/OBSERVED） / 已停止（stopped） / 失败（error）>
- **配置文件（XML）**：<回执 xml 路径；预览或失败时填“未生成”>
- **Word 用例文档（DOCX）**：<成功导出或已有 `xml` 后完成/停止执行时的回执 `docx` 路径（未生成 `xml` 时无此字段）；若使用 `stc_api` 的 `action="export_docx"` 合并导出，可传 `cases=[{run_id, case_id?, case_name?, objective?, complexity?}]`（`1–20` 条、`complexity` 限 `"低"`/`"中"`/`"高"`）、`title` 与单文件 `filename`（不含路径分隔符或保留设备名且以 `.docx` 结尾）并附返回 `docx` 路径>

### 2. 物理接线拓扑
只写有依据的接线条件。流地址不能证明直连网段或 DUT 地址，未给出的掩码、网关和设备端口写未知。
| 仪表端口 | 角色与流向 | DUT 接线建议 | 台架速率 / 介质 |
|---|---|---|---|
| 1/1 | <如 TX 发送口 / TX/RX 双向 / Protocol:OSPF> | <接入 DUT 对应接口描述> | <已配置值或“未配置”> |

### 3. 测试用例参数
| 参数项 | 配置值 | 来源说明 |
|---|---|---|
| <帧长 / 步长 / 搜索或负载 / 试次 / 时长 / 地址学习 / 流或协议明细> | <实际数值，标明单向或双向> | <用户指定 / 服务默认值 / 暂用参考值（待确认）> |

### 4. 通过条件与核对/实测结果
- **通过条件**：<threshold / expect / max_loss_pct / max_latency_us / require_protocol_up；原厂 Methodology 列出 Expected 开头的各项下限。BGP 分别列每端口邻居和路由数，DHCP 列搜索收敛速率或会话数。离线只说明判据，达标情况待测。无判据时写“未配置门槛”>
- **核对与结果**：
  - 离线：列出 `sanity.verified_scope`、`sanity.absent_layers`（如有）、`sanity.unverified_args`（仅命令完成未逐字段核对 XML），明确未发流及真机待观测指标。
  - 真机：如实汇总端口链接、`rows` 实测数据、对照通过条件的判定依据，以及停流/释放状态（`sanity.stopped_observed`、`sanity.ports_released`）。
```
