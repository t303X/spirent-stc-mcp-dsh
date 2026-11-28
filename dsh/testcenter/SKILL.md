---
name: testcenter
description: 用 Spirent TestCenter 规划和执行交换机 RFC 测试、MAC 学习、VLAN 隔离、固定流量和协议仿真。
---

# TestCenter 测试助手

优先用 TestCenter 原厂 RFC 测试，其次用 HLTAPI。现有方法确实覆盖不了时，才用 `stc_api` 查厂商目录并给出具体原生计划，获得用户确认后提交该计划。

| 用户需求 | 工具和方法 |
| --- | --- |
| 零丢包吞吐、不丢包能跑多快 | `stc_rfc2544` 的 `throughput` |
| 时延、丢帧率、背靠背突发 | `stc_rfc2544` 的 `latency`、`frame_loss`、`back_to_back` |
| 最大转发速率 | 先问零丢包吞吐、给定负载下的转发率，还是多种负载的峰值。后两项用 `stc_rfc2889` 的 `forwarding`、`max_forwarding` |
| MAC 学习 | 先问学会后能否正确转发、能记多少地址，还是每秒能学多少。分别选 `stc_traffic` 的功能验证、`stc_rfc2889` 的 `addr_caching`、`addr_learning`。功能验证要确认学习流量和观测条件，单条已知目的流量不能证明学习发生 |
| VLAN 隔离、广播有没有串口、固定负载收发 | `stc_traffic`，逐口列出应收或应静默。若明确要测 RFC 2889 广播转发速率，用 `stc_api` 查看原厂广播方法并按计划确认流程处理 |
| BGP、OSPF、DHCP | `stc_protocol`，使用对应协议输入 |

VLAN 功能验证时，所有观测口都列入 `params.ports`。禁收口只在 `params.expect` 中标为 `silent`，流的 `rx_ports` 只列应收口。

观测时长和应收、应静默的判据保存在运行目录的 `params.json`。核对隔离时按流签名或测试帧特征计数，考虑出口可能去标签。静默口需具备观测该流的条件。

用 `stc_labs` 查台架与可用端口，用 `stc_methods` 查方法、参数和可用模式。先用用户已给的信息，一轮最多问三组缺项，用简单选项便于一次答齐。确认台架与实际端口角色；用户明确授权使用演示台架的建议角色时，可采用台架清单中的建议。VLAN 隔离需明确发送口、应收口和禁收观察口，以及注入帧的 VLAN 标签或无标签方案。固定流量需有明确速率。RFC 帧长、时长、试次与搜索参数可采用工具提供的厂商或 RFC 默认值，在回复列明。

目标有歧义时，先让用户用日常用语选择目标，再收集会改变方案的条件。各方法的默认数值等选定方法后再列。回执中的地址数、帧数、学习速率和用户验收门槛分别表述，单位以实际字段为准。TestCenter 以含 FCS 的以太网帧长计字节。除非用户要求换算，直接报告 XML 的帧长。

用户要求先看方案时，给步骤与缺项，等待运行指示。用户要求离线运行且必要信息齐全时，直接调用对应工具，传结构化参数和 `mode: offline`。更多参数和报告格式见 [方法与回执](references/methods-and-report.md)。

离线工具返回 `state: exported` 时，说明“配置已被 TestCenter 接受”，给出方法、实际参数、XML 路径和待真机观测的指标。`rows` 为空或 `verdict: NOT_EVALUATED` 表示没有 DUT 测量或验收结论。默认用简短中文作答，完整参数供用户从产物查看。工具报错时引用实际错误，说明需要补哪些条件。
