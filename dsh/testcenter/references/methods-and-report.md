# 参数与离线短报告

四个配置工具的外层参数为 `lab, params, mode="offline"`。台架、端口、速率等明确需求优先。下面是本服务实际采用的默认配置值。

| 方法 test_type | 特有默认参数 | threshold.metric |
|---|---|---|
| throughput | 60 秒，线速二分 1%–100%，10% 起始，分辨率 1%，步进参数 10% | throughput_pct |
| latency | 60 秒，负载 10/20/30/40/50% | latency_us |
| frame_loss | 60 秒，从 100% 降至 10%，每次减 10 个百分点 | frame_loss_pct |
| back_to_back | 10 秒，100% 线速 | burst_frames |
| forwarding | 30 秒，线速二分 1%–100%，10% 起始，分辨率 1%，步进参数 10% | forwarding_fps |
| max_forwarding | 30 秒，负载 10/20/30/40/50% | forwarding_fps |
| addr_caching | address_count 的 min_count/initial_count/max_count 为 1/20480/65536，learning_rate_fps=1000 | address_count |
| addr_learning | learning_rate 的 mac_count=1 个地址/发送口，min_fps/initial_fps/max_fps 为 1488/1488/14880 学习帧/秒 | learning_fps |

地址测试的三口 pair 按测试口、学习口、监听口填写；学习帧从学习口发出，之后的验证帧从测试口反向发往学习口。学习速率的真机判据按 RFC 2889 §5.8。每轮保持地址数不变，验证帧应全部正确转发至学习口，监听口收到的测试泛洪帧应为零。以满足这些条件的最高学习速率报告结果。简报只需写这一项待测条件。[RFC 2889 §5.8](https://www.rfc-editor.org/rfc/rfc2889.html#section-5.8)

共同默认帧长 64/128/256/512/1024/1280/1518 字节（含 FCS），单向，1 次试次。门槛可省。用户指定时填写 `threshold={metric,comparison,value}`，`comparison` 用 `at_least` 或 `at_most`。百分数用 0–100 的数字。离线保留门槛，尚未判定。

**字段别混用。** RFC 使用 `frame_sizes` 列表。普通流使用 `frame_size`、`tx_port/rx_ports`、`mac_src/mac_dst`，速率三选一 `rate_pps/rate_bps/rate_percent`，标签优先级用 `vlan_user_priority`。RFC 2544 自定义流用 `src_mac/dst_mac`、`src_ip/dst_ip`、`vlan_pcp`。RFC 搜索用 `search.min_pct/start_pct/max_pct`，固定负载列表用 `loads_pct`。观测时长与静默预期保存在回执参数中。真机按流签名计数，考虑出口去标签。

RFC 2544 的 `learning` 默认 `none`，二层 MAC 学习用 `l2`，三层学习用 `l3`。纯二层 VLAN 流填写 MAC 与 `vlan_id`，IPv4 地址按源、目的成对填写。双向用 `direction="bidirectional"`。标准地址容量及学习速率方案需提供三个角色（学习、测试、监听）。厂商可导出的简化配置和服务默认取值不能代替 RFC 全部实验条件。

RFC 2889 的两口转发使用 `topology="pair"`，可把专用 `monitor_port` 加入 `ports`，三口 pair 中默认第三口监听。转发测试多口互发用 `mesh`，骨干与各分支间转发用 `backbone`。监听口与业务端口分开。

普通流的 IPv4/IPv6 组播目的 MAC 分别按 IP 映射成 01:00:5e / 33:33 地址。IPv4 广播 MAC 为 FF:FF:FF:FF:FF:FF，定向广播另填 `ip_dst_prefix_length`。预期全丢时流内 `rx_ports=[]`，观测口在 `expect` 标 `silent`。有应收口时可用 `max_loss_pct` 记录允许的最大丢帧百分比，仅供真机判定。

**协议必填项。** 共有 `protocol`、台架端口列表 `ports`、运行协议的 `port`。其余必填项如下。

| protocol | 字段 |
|---|---|
| bgp | local_as、remote_as、local_ip_addr、remote_ip_addr、next_hop_ip、netmask（前缀长度）、local_router_id |
| ospf | intf_ip_addr、gateway_ip_addr、intf_prefix_length、router_id、area_id、network_type（broadcast/ptop/native） |
| dhcp | mac_addr、num_sessions、request_rate、release_rate |

**原生计划。** stc_api 的外层仅有 `request`。查目录用 `{action:"search"或"describe",query}`。预览用 `{action:"plan",lab,plan}`。广播计划的 kind 为 `broadcast_forwarding`，必填 ports（首口发，其余口收）、frame_sizes、duration_sec、min_pct、**initial_pct**、max_pct。通用对象计划的 kind 为 `objects`，填 ports、steps。每步填 name、object_type，可填 parent、attributes、targets，端口别名从 port1 起。向用户展示计划并等待确认，才可发 `{action:"confirm",plan_id,confirmed_by_user:true}`。

**离线回复格式（约 5–10 行）。** 按需省略未用项，一次答完。

1. 配置已被 TestCenter 接受。方法和台架。
2. 端口角色及帧长。
3. 实际负载、时长或地址量，标出使用的默认值。
4. XML 路径（直接用回执）。
5. 未发流，尚无设备实测结论。写一行真机应观测的指标或逐口预期。
