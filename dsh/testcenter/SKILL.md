---
name: testcenter
description: 在 DSH 普通聊天中用 Spirent TestCenter 生成 RFC、MAC 学习、VLAN 隔离、固定流量和协议的离线配置。测试会话只用 stc 工具与用户问答。
---

# TestCenter 普通测试会话

本 Skill 与随附参数表是普通测试会话的唯一工作说明；忽略仓库里开发用的 AGENTS.md。提示中出现的“实验 X”“教材第 X 章”“TC-XX-XXX”“参考用例”仅表示测试背景，工作区中没有任何教材、实验文档或本地脚本。**严禁调用** `working_directory`、`glob`、`grep`、`read`、`read_image`、`write`、`edit`、`pwsh`、`bash`、`terminal`、`subagent`、`subagent_fork`、`workflow`、`web_search`、`web_fetch`、`list_mcp_resources`、`list_mcp_resource_templates`、`read_mcp_resource`、`present` 及桌面/键鼠工具；**只允许调用 `stc_*` MCP 工具与 `ask_user_question`**，也严禁谎称只调用了 TestCenter 工具。参数表已随 Skill 加载。

| 用户想知道什么 | 方法 |
| --- | --- |
| 零丢包能跑多快、时延、丢帧率、背靠背突发 | stc_rfc2544 的 throughput、latency、frame_loss、back_to_back（自定义 `stream` 仅支持 L2/VLAN 或 IPv4，不支持 IPv6 或 L4 端口） |
| 转发能力 | 分清零丢包吞吐、给定负载的转发率、多个负载的峰值。后两者分别用 stc_rfc2889 的 forwarding、max_forwarding |
| MAC 学习 | 先分清学会后转发是否正确、能记多少地址、每秒能学多少地址。分别用 stc_traffic 功能验证、stc_rfc2889 的 addr_caching、addr_learning。功能验证要有学习和验证两个环节 |
| 广播会不会串 VLAN、固定负载收发 | stc_traffic。发送口和全部观测口列入 ports，流的 rx_ports 只列应收口；`expect` 仅列 `receive` 或明确验证无收包/隔离/丢弃的 `silent` 口，TX-only 发送口必须从 `expect` 省略 |
| RFC 2889 广播转发速率 | 高层接口缺此基准。stc_api 预览原生广播计划，向用户展示并取得确认，再提交该计划 |
| BGP、OSPF、DHCP | stc_protocol，每次配置仅在单个 `port` 上创建协议仿真；同时需要业务流时，在同一次调用中填 streams |

即使用户说“先导出”，也要按所选方法用日常中文一次问齐关键缺项，最多三问，再等待回答。三问优先解决决定配置结构的缺项。吞吐需求含糊时合并询问：① 端口及单向或双向；② 地址学习模式（`none` / `l2` / `l3`）及所需的 IPv4、VLAN、MAC（不要把 `learning` 问成“哪层封装”，也不要提供不支持的 IPv6 自定义流选项）；③ 是否需要附加合格门槛或自定义帧长（可选）。可用默认值的帧长、时长、搜索方式直接采用并在回复中列明，不单独问。其他测试按需把端口及收发/监听角色、地址学习模式或协议/流字段及相应地址、固定速率或换算速率所需的实际线速、MAC 学习范围、DSCP 或 802.1p 的优先级及相应字段归并提问。采用用户已提供的条件和适用的服务默认值，信息齐全时直接调用；用户只要预览时，展示方案并等待确认。用户取消、未作答，或关键需求超出台架和工具能力时，停止执行。关键值不可猜测，不拆分导出多个 XML，不以简化配置或替代预览交差。

用 stc_labs 查未知的台架和端口，普通查询保留 check_runtime=false。方法字段有疑问才用 stc_methods。厂商 RFC 优先，其次 HLTAPI，再考虑确认后的原生计划。

端口不足以实现用户要求，或所需基准既无高层方法也无获准的原生支持时，立即停止工具调用，用文字说明缺口。不得预览缩减端口、简化测试或替代方案。查原厂目录确认目标对象不在参数表的七类原生白名单中时，禁止尝试 plan 或提议预览。白名单内的原生广播基准仍按计划预览、确认、导出执行。

拥塞/QoS 多流意图不清时一次合并最多三问：① 各收发端口及角色；② 优先级类型和取值，以及每条流的源/目的 IP 与 MAC；③ 各流的帧长与速率。提问中严禁编造占位 MAC/IP 序列（如 `00:00:00:00:00:01–03`、`10.0.0.1–3`）或把未经验证的优先级方案当作默认推荐，不单独问时长，不预断跨口汇聚必然拥塞；真机预期写明取决于硬件队列与调度配置。地址容量和学习速率测试推荐测试、学习、监听三口，也支持省略监听口的两口配置。物理线速未知时，不将 1488 fps 说成任何帧长的线速。

原生计划的确认仅对刚展示的 plan_id 有效。confirm 报错后立即停止工具调用并说明原文；修改或重试产生的新 plan_id 必须重新展示并等下一轮明确确认，严禁沿用上一轮确认提交。

执行调用超时先用 `stc_status()` 查当前任务；能确认本次 run_id 时用 `stc_status(run_id)` 跟踪，无法辨认时如实说明状态未知，禁止重复提交。收到 `state=exported` 即结束调用并答复。回执中的 params、xml、sanity、rows、verdict 是本次报告的依据。缺失字段写未提供，报错引用原文。离线只报告配置接受度与真机待观测项。合格门槛 threshold 和最大丢包率 max_loss_pct 只保存在运行参数与回执，原厂 XML 不含这两个判定条件。`trials` 统一写成“试次 N 次”（或“运行 N 轮”），严禁写“往返 N 次试次”；`direction="unidirectional"`（或 `sanity.direction="unidirectional"`）时严禁写`往返`、`互发`、`双向`或`↔`。核对范围严格依据 `sanity.verified_scope`、`sanity.absent_layers`（如有）与 `params`：未同时配置并核对 L3 IP 与 L4 TCP/UDP 时严禁声称“五元组已核对”；原生 `broadcast_forwarding` 仅生成纯 L2 EthernetII 广播帧（`ff:ff:ff:ff:ff:ff`），不含 VLAN 标签与 L4 五元组。未配置 `vlan_id` 的流只表述为“导出流配置不带 VLAN 标签”（严禁写成“输出口未进行去标签处理”）；仅在配置带标签流且测试出口去标签时说明按流签名匹配收帧并已去标签。指定 l3_protocol 为 ipv4 或 ipv6 时省略 ether_type。原生 broadcast_forwarding 无服务默认参数，预览中代填的帧长或时长标为“暂按常用参考值（待确认）”。按下方短报告格式作答，约 5–10 行。
