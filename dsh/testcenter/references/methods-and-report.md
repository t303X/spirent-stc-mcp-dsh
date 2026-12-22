# 参数与报告速查

四个高层工具外层填 lab、params，mode 默认 offline。include_charts 和 save_raw_results 默认 true，真机保留图表与原始结果。以下 RFC 默认值仅适用于对应高层工具。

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

- RFC 默认 frame_sizes 为 64/128/256/512/1024/1280/1518 字节（含 FCS），单向，trials=1。搜索用 search，时延、丢帧、最大转发率用 loads_pct，背靠背用 rate_pct。门槛用 threshold={metric,comparison,value}，comparison 取 at_least 或 at_most。门槛随回执保存，未写入原厂 XML。
- RFC 2544 默认 learning=none，另有 l2 和 l3。自定义 stream 仅 L2/VLAN 或 IPv4，用 src_mac/dst_mac、src_ip/dst_ip、vlan_pcp，不支持 IPv6 或四层端口。
- 自定义 IPv4 流 learning=l3 时，hosts 为两个对象，各填 port、ip_addr、prefix_length、gateway、mac_addr。主机与 stream 的 IPv4 地址及 VLAN 一致。单向路由只给 stream.src_gateway 的 ip 和 mac，仍要提供接收端的主机和本地网关。双向路由给两端网关，可沿用两端地址自动生成 /24 主机，掩码不同时显式填 hosts。只有静态转发和反向 ARP 已核实才用 learning=none 绕过动态学习。
- 吞吐试次按 duration_sec 和 trials 描述。throughput_pct 是原厂吞吐档位，tx_pps 是发送帧率，throughput_fps 是转发帧率。rate_analysis.derived 按原始行顺序提供以太网 L1 转发折算值，显式无标签 IPv4 另有 IP 数据报估算值。时延测试没有转发帧率。不可替代串行口测量。
- 低速吞吐搜索须显式设置范围和 resolution_pct。5.18 最小分辨率为 0.001%，千兆口对应 10 kbps。更细的目标用 stc_traffic 的 rate_bps 分档复核，分开执行。按原厂 RFC 结果报告吞吐，tx_rate_source=rfc2544_aggregate 表示所有发送口合计。tx_l1_bps 是实发线速，throughput_mbps 对应原厂 MbpsLineRate，两者都不能替代无损吞吐判定。
- RFC 2889 转发率类默认二层学习，不能关闭，不追问 learning。用户要求关闭时先说明限制。单向 pair 从第一业务口发向第二口，backbone 从首口发向其余口。双向用 bidirectional，全互发用 mesh。
- 地址测试按测试口、学习口、监听口排序，monitor_port 计入 ports。可省监听口，届时无法独立核实泛洪。学习口发学习帧，测试口发验证帧，学习口应全部正确收到，监听口测试泛洪应为零。一次问端口角色、地址数和学习速率范围、最低合格速率。无需时长。合格速率 N 首次即传 threshold={metric:"learning_fps",comparison:"at_least",value:N}。学习速率以符合条件的最高速率为准。

## 固定流和协议

- 发送速率核对按流报告。rate_pps 对比 tx_pps，rate_bps 和已知协商速率的 rate_percent 对比 tx_l1_bps，另列 tx_bps 帧比特率。报告 tx_rate_samples、tx_rate_min/max 和带符号的 tx_rate_error_pct。样本不足时说明 tx_rate_reason，首次更新后还需两个有效硬件样本。tx_estimate_pps 和 tx_estimate_l1_bps 只按配置时长折算，不能当实发速率或用来核验偏差。离线只报告配置，发流精度须待真机核对。
- streams 按流给 name、frame_size、tx_port、rx_ports、mac_src/mac_dst，速率在 rate_pps、rate_bps、rate_percent 中选一。协议和普通流不填 trials 或 direction。端口集合包含收发、协议和观测口。rx_ports 只列应收口，全丢时为空。expect 只填应收 receive 和明确无收包要求的 silent，省略纯发送口。协议口不能 silent。
- IPv4 用 ip_src_addr/ip_dst_addr，IPv6 用 ipv6_src_addr/ipv6_dst_addr，指定 l3_protocol 时省略 ether_type。明确要求 TCP/UDP 才配 l4_protocol 及对应源、目的端口。组播 MAC 按 IP 映射。IPv4 广播 MAC 全 F，定向广播另给 ip_dst_prefix_length。DSCP 用 ip_dscp，802.1p 用 vlan_user_priority。带标签入口建议 Trunk/Tagged。不能从发送帧推断出口是否去标签。跨网段可配 hosts 和 IPv4 gateway，真机 ARP 解析时可省 mac_dst。
- 离线固定流可省时长和门槛，真机有流必须填 duration_sec。丢包率用 max_loss_pct，总体要求另传 loss_scope="aggregate"，按所有应收副本统计，默认逐流逐口。max_latency_us 是每流最大时延，不代表平均值。物理速率未知不换算精确 bps，不能预断拥塞。
- 单口协议用 ports、port、protocol 及对应字段，多口用 ports 和 sessions，同口同协议限一组。配合流在同一调用中给 streams。纯协议省略流量预期、时长和丢包门槛。真机默认 require_protocol_up=true，仅观测时显式关闭。

| protocol | 字段 |
|---|---|
| bgp | local_as、remote_as、local_ip_addr、remote_ip_addr、next_hop_ip、netmask（前缀长度）、local_router_id |
| ospf | intf_ip_addr、gateway_ip_addr、intf_prefix_length、router_id、area_id、network_type（broadcast/ptop/native） |
| dhcp | mac_addr、num_sessions、request_rate、release_rate |

下列高层方案不带 streams 或 require_protocol_up。HTTP 仅离线。

- 真机两口撤路不代表备用路径恢复，收敛时间只读原厂有效结果。固定档 FIB 建邻后等待 5 秒、发流 10 秒，先确保总包数能覆盖全部前缀。搜索按实测各档报告上下界，缺邻接或逐流结果时不推断容量。

- OSPFv2 用 ports、按口排序的完整 ospf sessions、prefix_start（不带斜线）、prefix_length、route_count。链路分网段，Router ID 各异。ospf_convergence 按入口、主出口、可选备用出口排序，区域和网络类型一致。默认 128 字节、10%、等待上限 70 秒。两口只可观察撤路影响。
- ospf_fib 两口，第二口通告 Summary LSA，第一口逐前缀发包，另需 frame_size、总速率 rate_pps。FIB 最大容量走单独的 stc_api 计划 ospf_fib_search，平铺上述字段，route_count 作上限，另给 duration_s。默认 min_routes=1、settle_s=5 秒，原厂二分精度 1 条。每前缀收发相等且无重复。上限全通过只能说明至少达到该值，还须实查入表、聚合和默认路由。BGP 通告数不能证明 FIB 容量。
- http 按客户端、服务端排序，profiles 中每组填独立 IP/MAC、metric（cps、concurrent、tps）、client、server 和 1–8 段 phases（target、steady_sec、ramp_sec 默认 0）。并发目标不能超过 max_open_connections。仅配置负载，未实现 RFC 3511 自动寻峰，不用无状态 TCP 替代。

## 原生计划

stc_api 外层仅 request。action=search 查原生对象或命令，describe 用精确名称，核对 creatable_in_plan、performable_in_plan。action=plan 同级给 lab、mode、plan。plan 含 kind 与参数，展开步骤见返回顶层 steps。确认用 {action:"confirm",plan_id,confirmed_by_user:true}。

- broadcast_forwarding 首口发其余收，3–15 口。填 frame_sizes、duration_sec、min_pct、initial_pct、max_pct。缺项可提出暂用参考值，与计划一次确认，不能称为默认值。纯二层广播，端点 MAC 和 IPv4 不代表五元组。
- errored_frames_filtering 需 2–15 口、duration_sec、loads_pct，默认 MESH、1 轮，PAIR 限两口。默认 CRC 64、超短 63、超长 1523、合法上限 1518 字节。零容忍时 threshold 用 rx_error_frames、at_most、0。
- igmpv2_join_leave 首口组播源、其余 IGMPv2 主机，2–9 口，按口独立网段。填 frame_sizes、loads_pct、group_counts。默认组地址 225.0.0.1、步长 2、1 轮。
- objects 最多 64 步。create 用别名 name 和 object_type，parent 默认 project，端口别名从 port1 起。以太网、VLAN 和 IP 接口同属设备。attributes 填标量，targets 填关系到别名列表。config 仅改先前创建的对象。perform 的 args 填非句柄，refs 按 handle_args 填别名列表，含 ReturnList 可用 bind。真机固定流未设时长时此配方默认观察 10 秒。

## 测试用例报告

计划和结果采用 Markdown 标题与以下四节。只写相关项，路径按回执原样引用，试次写 N 轮。

1. 基本信息与状态。列测量对象、方法或原生方案、台架、模式、计划或运行 ID、XML 和 Word 路径。原生方案说明高层缺项。预览未生成文件。多份回执用 stc_api 的 export_docx 汇总，cases 填 1–20 个 run_id 对象。
2. 物理接线拓扑。按表列端口、角色与流向、DUT 接口建议、速率和介质。零端口模板列未绑定依赖。按实际流向说明收发，单向不写双向。勿从流地址推断网关和 DUT 地址。
3. 测试用例参数。按表区分用户指定、默认、暂用待确认值。列帧长、负载、步长、时长、轮次、地址学习和报文或协议。
4. 通过条件和结果。分别列门槛、Expected 目标及核对结果。无门槛不自设。按 sanity.verified_scope 说明 XML 范围，列 absent_layers、unverified_args、unverified_settings、unverified_defaults 和 different_defaults 等例外。离线只写配置受理和待测项。真机依据 rows、verdict、verdict_details、端口链路和停流、释放证据作答。缺测不判通过。
