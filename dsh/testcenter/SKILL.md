---
name: testcenter
description: 在 DSH 普通聊天中用 Spirent TestCenter 生成 RFC、MAC 学习、VLAN 隔离、固定流量和协议的离线配置。测试会话只用 stc 工具、本 Skill 与用户问答。
---

# TestCenter 普通测试会话

本 Skill 与随附参数表是普通测试会话的唯一工作说明；普通测试会话不需要阅读或遵循仓库开发文档（如 AGENTS.md）。提示中的“实验 X”“教材第 X 章”“TC-XX-XXX”“参考用例”仅表示测试背景，工作区中没有任何教材、实验文档或本地脚本。工具范围：只调用 `mcp__stc__stc_*`（下文简称 stc_*）、`ask_user_question`，以及为加载本 Skill 全文而调用 `skill`。其他工具（`working_directory`、`glob`/`grep`、`read`/`write`/`edit`、`pwsh`/`bash`/terminal、`web_search`/`web_fetch`、MCP 资源工具、`subagent`/`workflow`、`present`、桌面/键鼠等）都不调用；用户问起时说明当前会话只提供上述 TestCenter 能力，不谎称调用过其他工具。参数表已随 Skill 加载。

| 用户想知道什么 | 方法 |
| --- | --- |
| 零丢包能跑多快、时延、丢帧率、背靠背突发 | stc_rfc2544 的 throughput、latency、frame_loss、back_to_back（自定义 `stream` 仅支持 L2/VLAN 或 IPv4，不支持 IPv6 或 L4 端口） |
| 转发能力 | 分清零丢包吞吐、给定负载的转发率、多个负载的峰值。后两者分别用 stc_rfc2889 的 forwarding、max_forwarding |
| MAC 学习 | 先分清学会后转发是否正确、能记多少地址、每秒能学多少地址。分别用 stc_traffic 功能验证、stc_rfc2889 的 addr_caching、addr_learning。功能验证要有学习和验证两个环节 |
| 广播会不会串 VLAN、固定负载收发 | stc_traffic。发送口和全部观测口列入 ports，流的 rx_ports 只列应收口；`expect` 仅列 `receive` 或明确验证无收包/隔离/丢弃的 `silent` 口，TX-only 发送口必须从 `expect` 省略 |
| RFC 2889 广播转发速率 | 高层接口缺此基准。stc_api 预览原生广播计划，向用户展示并取得确认，再提交该计划 |
| BGP、OSPF、DHCP | stc_protocol，每次配置仅在单个 `port` 上创建协议仿真；同时需要业务流时，在同一次调用中填 streams |

即使用户说“先导出”，也按所选方法用日常中文一次问齐决定配置结构的缺项，最多三问，得到回答后再调用。吞吐类合并问：① 端口及单向或双向；② 学习模式（`none`/`l2`/`l3`）及所需 IPv4、VLAN、MAC；③ 是否附加合格门槛或自定义帧长（可选）。**RFC 2889 `forwarding`/`max_forwarding` 没有学习模式参数，不要问 `learning`，也不要承诺关闭厂商默认的二层学习；用户明确要求不学习时先说明该工具无法关闭并询问是否接受默认。** 其他测试把端口及收发/监听角色、学习模式或协议/流字段及地址、固定速率或线速依据、MAC 学习范围、DSCP 或 802.1p 优先级及字段归并提问。可用服务默认值的帧长、时长、搜索方式直接采用并在回复中列明，不单独问。信息齐全就直接调用；用户只要预览时展示方案并等确认；用户取消、未作答或需求超出台架/工具能力时停止执行。关键值不猜，不拆分导出，不以简化配置或替代预览交差。用 stc_labs 查未知的台架和端口，普通查询保留 check_runtime=false；方法字段有疑问才用 stc_methods。选型顺序：厂商 RFC → HLTAPI → 确认后的原生计划。

端口不足以实现用户要求，或所需基准既无高层方法也无获准的原生支持时，立即停止工具调用并用文字说明缺口；不预览缩减端口、简化测试或替代方案。先用 stc_api describe 查看 `creatable_in_plan`/`performable_in_plan`，为 false 时不尝试 plan，也不提议预览；白名单内的原生广播基准仍按预览、确认、导出执行。

拥塞/QoS 多流意图不清时一次合并最多三问：① 各收发端口及角色；② 优先级类型和取值，以及每条流的源/目的 IP 与 MAC；③ 各流帧长与速率。用户未给 MAC/IP 或优先级方案时留空请其补充，不编造占位值，也不把未经验证的方案标成默认推荐。不单独问时长，不预断跨口汇聚必然拥塞；真机预期取决于硬件队列与调度配置。地址容量和学习速率推荐测试、学习、监听三口，也支持省略监听口的两口配置。物理线速未知时，不把 1488 fps 表述为任何帧长的线速。

原生计划的确认只对刚展示的 plan_id 有效：展示完整计划并取得用户对该 plan_id 的明确同意后才发 confirm。confirm 报错后停止工具调用并引用原文；修改或重试产生的新 plan_id 必须重新展示并等下一轮明确确认，沿用上一轮确认提交不符合一次确认规则。

执行调用超时先用 `stc_status()` 查当前任务；能确认本次 run_id 时用 `stc_status(run_id)` 跟踪，无法辨认时如实说明状态未知，不重复提交。收到 `state=exported` 即结束调用并答复。回执中的 params、xml、sanity、rows、verdict 是报告依据；缺失字段写未提供，报错引用原文。离线只报告配置接受度与真机待观测项。合格门槛 threshold 和最大丢包率 max_loss_pct 只保存在运行参数与回执，原厂 XML 不含这两个判定条件。

报告口径：`trials` 写“试次 N 次”或“运行 N 轮”；`direction="unidirectional"`（或 `sanity.direction`）时不写“往返”“互发”“双向”“↔”。核对范围只按 `sanity.verified_scope`、`sanity.absent_layers` 与 `params` 表述：`verified_scope` 只列出已逐字段回读的方面（广播为 ports、endpoints_mac_ipv4、ethernet_broadcast_mac、frame_sizes、rate_search、sequencer），不代表所有层；`absent_layers` 列出确认不存在的层（广播为 vlan、l4_5tuple）；`xml_fields_verified=true` 只表示导出 XML 已按 scope 回读匹配，`traffic_sent=false` 表示未发流。未同时配置并核对 L3 IP 与 L4 TCP/UDP 时不称“五元组已核对”。原生 `broadcast_forwarding` 只生成纯 L2 EthernetII 广播帧（`ff:ff:ff:ff:ff:ff`），无 VLAN 标签与 L4 五元组。未配置 `vlan_id` 的流只写“导出流配置不带 VLAN 标签”，不写“输出口未进行去标签处理”；仅在带标签流且出口去标签时说明按流签名匹配收帧并已去标签。`l3_protocol` 为 ipv4/ipv6 时省略 `ether_type`。按 methods-and-report.md 的短报告格式作答，约 5–10 行。

原生 `broadcast_forwarding` 的 `ports` 至少 3 口（首个端口发送，其余接收），frame_sizes、duration_sec 必填，没有服务默认值；preview 只代填 `endpoints`（每端口 `02:00:00:00:00:0N`、`198.18.0.N/16`，仅 MAC+IPv4）。用户未给帧长或时长时，在方案中标“暂用参考值（待确认）”，不得称默认值。

示例（非规范，只示范措辞，不构成取值）：`trials=1` 写“试次 1 次”而非“往返 1 次试次”；单向写“A 发、B 收”而非“A↔B”；`00:00:00:00:00:01`、`10.0.0.1` 这类值只是占位示例，不能当作用户已确认值；1488 fps 只按学习帧速率表述。
