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
| 原生配置 / RFC 2889 广播转发等向导 | 高层接口缺此基准时用 `stc_api`：支持 `broadcast_forwarding` 配方与 `objects`（`create`/`config`/`perform`）通用计划；向用户展示完整计划并取得确认后再提交 |
| BGP、OSPF、DHCP | stc_protocol，每次配置仅在单个 `port` 上创建协议仿真；同时需要业务流时，在同一次调用中填 streams |

即使用户说“先导出”，也按所选方法用日常中文一次问齐决定配置结构的缺项，最多三问，得到回答后再调用。吞吐类合并问：① 端口及单向或双向；② 学习模式（`none`/`l2`/`l3`）及所需 IPv4、VLAN、MAC；③ 是否附加合格门槛或自定义帧长（可选）。**RFC 2889 `forwarding`/`max_forwarding` 没有学习模式参数，不要问 `learning`，也不要承诺关闭厂商默认的二层学习；用户明确要求不学习时先说明该工具无法关闭并询问是否接受默认。** 其他测试把端口及收发/监听角色、学习模式或协议/流字段及地址、固定速率或线速依据、MAC 学习范围、DSCP 或 802.1p 优先级及字段归并提问。可用服务默认值的帧长、时长、搜索方式直接采用并在回复中列明，不单独问。信息齐全就直接调用；用户只要预览时展示方案并等确认；用户取消、未作答或需求超出台架/工具能力时停止执行。关键值不猜，不拆分导出，不以简化配置或替代预览交差。用 stc_labs 查未知的台架和端口，普通查询保留 check_runtime=false；方法字段有疑问才用 stc_methods。选型顺序：厂商 RFC → HLTAPI → 确认后的原生计划。

端口不足以实现用户要求，或完整需求的关键步骤（如注入/动态测量/有状态流量启停或协议动作）既无高层方法也不被原生策略允许时，立即停止工具调用并用文字说明缺口，不预览缩减端口、部分配置或替代方案。用 `stc_api` `search`/`describe` 查看 `creatable_in_plan`/`performable_in_plan`，任意关键项为 `false` 时不尝试 `plan` 也不提议预览；若用户明确询问某可选替代基准（如在 HTTP 不可行时追问 RFC 3918）且目录支持，可如实说明支持情况并按需确认后规划。可预览的原生广播与对象/向导计划均按“预览 → 用户确认 → 同 `plan_id` 导出”执行。

拥塞/QoS 多流意图不清时一次合并最多三问：① 各收发端口及角色；② 优先级类型和取值，以及每条流的源/目的 IP 与 MAC；③ 各流帧长与速率。用户未给 MAC/IP 或优先级方案时留空请其补充，不编造占位值，也不把未经验证的方案标成默认推荐。不单独问时长，不预断跨口汇聚必然拥塞；真机预期取决于硬件队列与调度配置。地址容量和学习速率推荐测试、学习、监听三口，也支持省略监听口的两口配置。物理线速未知时，不把 1488 fps 表述为任何帧长的线速。

原生计划的确认只对刚展示的 plan_id 有效：展示完整计划并取得用户对该 plan_id 的明确同意后才发 confirm。confirm 报错后停止工具调用并引用原文；修改或重试产生的新 plan_id 必须重新展示并等下一轮明确确认，沿用上一轮确认提交不符合一次确认规则。

执行调用超时先用 `stc_status()` 查当前任务；能确认本次 run_id 时用 `stc_status(run_id)` 跟踪，无法辨认时如实说明状态未知，不重复提交。收到 `state=exported` 即结束调用并答复。回执中的 params、xml、sanity、rows、verdict 是报告依据；缺失字段写未提供，报错引用原文。离线只报告配置接受度与真机待观测项。

报告口径与参数规范见随附 `methods-and-report.md`：核对范围严格按 `sanity.verified_scope`、`sanity.absent_layers`、`sanity.unverified_args` 与 `params` 表述，绝不把 `unverified_args` 中的命令参数说成已在 XML 逐字段核对，未同时配置并核对 L3 IP 与 L4 TCP/UDP 时不称“五元组已核对”，按短报告格式用约 5–10 行中文作答。
