# 方法参数和回执

以 `stc_methods` 返回的当前 schema 为准。执行工具接收 `lab`、`params` 和 `mode`。

| 方法 | 优先核对的输入 |
| --- | --- |
| RFC 2544 | 两个端口和方向。保留明确给出的帧长、试次、时长、搜索或负载，以及门槛 |
| RFC 2889 转发率和峰值 | 发送、接收与可选监控口。保留固定负载、负载梯度或搜索要求 |
| RFC 2889 学习速率和容量 | 发送、接收与可选监控口。按目标采用 `learning_rate` 或 `address_count` 参数 |
| 固定流量和 VLAN 功能 | 填 `params.streams`、`params.ports` 及 `params.expect`。流内填写发送口、应收口、帧长、MAC 和一个速率字段。广播目的 MAC 用 `FF:FF:FF:FF:FF:FF`。明示要打标签时设置 `vlan_id`。禁收观察口列在 `params.ports` 与 `params.expect`（`silent`），应收口列在流的 `rx_ports` 并在 `params.expect` 标 `receive` |
| 协议仿真 | 确认端口及当前 schema 要求的协议参数。BGP 侧重 AS 和对端地址，OSPF 侧重接口、区域和网络类型，DHCP 侧重会话数和请求/释放速率 |

报告按以下顺序给出短段落或表格。

1. **目标和模式**。说明目标、台架及离线或真机。
2. **方法和关键参数**。列厂商测试或 HLTAPI 方法、端口角色和执行工具返回的实际参数，标明采用的默认值。
3. **结果与判定**。用厂商返回的行和工具的 `sanity`、`verdict`。离线导出时说明配置被接受及 XML 路径，测量与门槛均未评估。固定流量的观察时长和各口收发预期保存在 `params.json`，交换机的 VLAN 归属按现场接线和配置核实。
4. **待取证项**。按目标写出真机上还需观测的具体指标或端口，报告失败时给出已返回的错误和产物。

字段口径可从 5.18 自带帮助核实。`Rfc2889AddrLearningRateConfig.MacAddrCount` 是每个发送口使用的 MAC 地址数，学习帧速率单位是帧/秒。固定以太网帧长包含 CRC，见安装目录 `Help/WebHelp/Content/swi/5_test/custom_wiz.htm` 的固定帧长说明。
