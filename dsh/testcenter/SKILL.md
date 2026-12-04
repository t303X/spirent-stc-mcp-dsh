---
name: testcenter
description: 在 DSH 普通聊天中用 Spirent TestCenter 生成 RFC、MAC 学习、VLAN 隔离、固定流量和协议的离线配置或执行已开放的真机测试。测试会话只用 stc 工具、本 Skill 与用户问答。
---

# TestCenter 测试会话

本 Skill 与随附参数表是普通测试会话的唯一工作说明；普通测试会话不需要阅读或遵循仓库开发文档（如 AGENTS.md）。提示中的“实验 X”“教材第 X 章”“TC-XX-XXX”“参考用例”仅表示测试背景，工作区中没有任何教材、实验文档或本地脚本。工具范围：只调用 `mcp__stc__stc_*`（下文简称 stc_*）、`ask_user_question`，以及为加载本 Skill 全文而调用 `skill`。其他工具（`working_directory`、`glob`/`grep`、`read`/`write`/`edit`、`pwsh`/`bash`/terminal、`web_search`/`web_fetch`、MCP 资源工具、`subagent`/`workflow`、`present`、桌面/键鼠等）都不调用；用户问起时说明当前会话只提供上述 TestCenter 能力，不谎称调用过其他工具。参数表已随 Skill 加载。

| 用户想知道什么 | 方法 |
| --- | --- |
| 零丢包能跑多快、时延、丢帧率、背靠背突发 | stc_rfc2544 的 throughput、latency、frame_loss、back_to_back（自定义 `stream` 仅支持 L2/VLAN 或 IPv4，不支持 IPv6 或 L4 端口） |
| 转发能力 | 分清零丢包吞吐、给定负载的转发率、多个负载的峰值。后两者分别用 stc_rfc2889 的 forwarding、max_forwarding |
| MAC 学习 | 先分清学会后转发是否正确、能记多少地址、每秒能学多少地址。分别用 stc_traffic 功能验证、stc_rfc2889 的 addr_caching、addr_learning。功能验证要有学习和验证两个环节 |
| 广播会不会串 VLAN、固定负载收发、三层跨网段 QoS | stc_traffic。发送口和全部观测口列入 ports，流的 rx_ports 只列应收口；`expect` 仅列 `receive` 或明确验证无收包/隔离/丢弃的 `silent` 口，TX-only 发送口必须从 `expect` 省略。三层转发可配 `hosts`（端口 IP/网关/MAC）与流内 `gateway`（`mac_dst` 可省），真机发流前自动 ARP 解析 |
| 原生配置 / RFC 2889 广播转发与错帧过滤 / RFC 3918 IGMPv2 | 高层接口缺此基准时用 `stc_api`：支持 `broadcast_forwarding`、`errored_frames_filtering`、`igmpv2_join_leave` 配方与 `objects`（`create`/`config`/`perform`）通用计划；向用户展示完整计划并取得确认后再提交 |
| BGP、OSPF、DHCP | stc_protocol，支持单口（`port`）或多口多会话（`sessions`）；同时需要业务流时，在同一次调用中填 streams |

即使用户说“先导出”，也按所选方法用日常中文一次问齐决定配置结构的缺项，最多三问，得到回答后再调用。吞吐类合并问：① 端口及单向或双向；② 学习模式（`none`/`l2`/`l3`）及所需 IPv4、VLAN、MAC；③ 是否附加合格门槛或自定义帧长（可选）。**RFC 2889 `forwarding`/`max_forwarding` 没有学习模式参数，不要问 `learning`，也不要承诺关闭厂商默认的二层学习；用户明确要求不学习时先说明该工具无法关闭并询问是否接受默认。** 其他测试把端口及收发/监听角色、学习模式或协议/流字段及地址、固定速率或线速依据、MAC 学习范围、DSCP 或 802.1p 优先级及字段归并提问。可用服务默认值的帧长、时长、搜索方式直接采用并在回复中列明，不单独问。离线信息齐全时，**首次调用配置工具就必须一次传齐用户给出的全部参数**（帧长、时长、方向、学习模式、VLAN/PCP、MAC/IP、搜索范围等），严禁先传极简残缺参数生成默认废导出再补齐重导；全文（含调用工具前的过渡说明）统一使用中文。真机必须先确认接线与方案；用户只要预览时展示方案并等确认；用户取消、未作答或需求超出台架/工具能力时停止执行。关键值不猜，不拆分导出，不以简化配置或替代预览交差。用 stc_labs 查未知的台架和端口，普通查询保留 check_runtime=false；方法字段有疑问才用 stc_methods。选型顺序：厂商 RFC → HLTAPI → 确认后的原生计划。

## 真机执行前置确认（仅当所选台架 `mode="live"` 或用户显式提供真机机箱 IP 时适用）

用 `stc_labs` 检查台架的 `mode`：未配置 `live` 台架且用户未提供真机机箱 IP 时，严禁尝试真机执行或猜测机箱地址。若用户直接提供了真机机箱 IP，先调用 `stc_labs(chassis="<ip>")` 做只读端口盘点（不预约端口），仅从空闲端口 `available_ports` 中选用，严禁擅自使用已被占用或对端活跃（`in_use_or_connected_ports`）的端口，并在 `mode="live"` 下把 `lab` 直接填为该机箱 IP（连接后由服务现场读取 `LineSpeedStatus` 并写入 `sanity.detected_port_speed_bps`）。当处于真机 `mode="live"` 且用户要求真机测试时，缺项问齐后**严禁直接调用 `mode="live"` 执行测试**（`stc_api` 的 `action="plan", mode="live"` 为不发流的方案预览，可提前生成 `plan_id` 与 `wiring` 以便同轮一起确认），必须先向用户展示三项内容并等待明确确认：
1. **物理接线拓扑**：逐口列出仪表口（`1/1`, `1/2`, ...）、角色（TX/RX/Monitor/Protocol/IGMPv2 Host/Silent）、台架速率/介质及与 DUT 的连线建议；
2. **测试用例参数**：方法、帧长、负载/速率、时长（真机固定流必有 `duration_sec`）及实际采用的服务默认值；
3. **通过条件（Pass Criteria）**：`threshold` / `expect` / `max_loss_pct` 或协议建链判定（`stc_traffic` 的 `expect`/`max_loss_pct` 以及 `stc_protocol` 默认的 `require_protocol_up=true` 本身即为 `PASS`/`FAIL` 门槛；协议仅观测须显式设 `require_protocol_up=false`），未提供任何门槛时才明示“只输出实测观测值（`OBSERVED`），不作 PASS/FAIL 判定”。

收到用户明确确认接好线、参数、通过条件及 `plan_id`（若为原生）后，再调用 `stc_rfc2544`/`stc_rfc2889`/`stc_traffic`/`stc_protocol(..., mode="live", confirmed_by_user=true)`，或调用 `stc_api(request={"action":"confirm", "plan_id":..., "confirmed_by_user":true})`。

端口不足以实现用户要求，或完整需求的关键步骤（如注入/动态测量/有状态流量启停或协议动作）既无高层方法也不被原生策略允许时，立即停止工具调用并用文字说明缺口，不预览缩减端口、部分配置或替代方案。用 `stc_api` `search`/`describe` 查看 `creatable_in_plan`/`performable_in_plan`，任意关键项为 `false` 时不尝试 `plan` 也不提议预览；若用户明确询问某可选替代基准（如在 HTTP 不可行时追问 RFC 3918）且目录支持，可优先选用 `igmpv2_join_leave` 等配方或按目录确认后规划。可预览的原生配方与对象/向导计划均按“预览 → 用户确认 → 同 `plan_id` 提交”执行。

拥塞/QoS 多流意图不清时一次合并最多三问：① 各收发端口及角色；② 优先级类型和取值，以及每条流的源/目的 IP 与 MAC；③ 各流帧长与速率。用户未给 MAC/IP 或优先级方案时留空请其补充，不编造占位值，也不把未经验证的方案标成默认推荐。不单独问时长（除非真机固定流缺观测时长），不预断跨口汇聚必然拥塞；真机预期取决于硬件队列与调度配置。地址容量和学习速率推荐测试、学习、监听三口，也支持省略监听口的两口配置。物理线速未知时，不把 1488 fps 表述为任何帧长的线速。

原生计划的确认只对刚展示的 plan_id 有效：展示完整计划并取得用户对该 plan_id 的明确同意后才发 confirm。confirm 报错后停止工具调用并引用原文；修改或重试产生的新 plan_id 必须重新展示并等下一轮明确确认，沿用上一轮确认提交不符合一次确认规则。

执行调用超时先用 `stc_status()` 查当前任务；能确认本次 run_id 时用 `stc_status(run_id)` 跟踪，无法辨认时如实说明状态未知，不重复提交。离线收到 `state=exported`、真机收到 `state=completed`/`stopped` 即结束调用并答复。回执中的 params、xml、docx、csv、raw_db、result_chart、sanity、rows、verdict、verdict_details 是报告依据（`xml`、`docx`、`csv`、`raw_db`、`result_chart` 路径必须原样复制回执字段，严禁改写为 `../../` 等相对路径）；缺失字段写未提供，报错引用原文。离线只报告配置接受度与真机待观测项；真机如实报告 `PASS`/`FAIL`/`OBSERVED`、`rows` 数据与停流/端口释放状态（`sanity.stopped_observed`、`sanity.ports_released`）。每次成功导出或已生成 XML 后完成/停止执行（`state` 为 `exported`/`completed`/`stopped` 且已有 `xml`）会自动在回执 `docx` 路径生成模板化 Word 测试用例；所有发测工具及 `stc_api` 的 `confirm` 均提供可选布尔开关 `include_charts`（默认 `true`，在真机 `.docx` 报告内嵌实测数据明细表与结果图表截图，同时生成 `result_chart.png`）与 `save_raw_results`（默认 `true`，真机运行同时留存原厂 `*Summary*.db` 与 `results.csv`），`export_docx` 亦支持 `include_charts`（默认 `true`），仅当用户明确要求关闭时才传 `false`。当用户要求把多个已执行的 `run_id` 合并导出一份 `.docx` 实验报告（或定制 `case_id`/`case_name`/`objective`/`complexity`）时，可调用 `stc_api(request={"action":"export_docx", ...})`。

报告口径、参数规范与 Markdown 测试用例模板见随附 `methods-and-report.md`：无论是原生 `plan` 预览、离线导出（`state=exported`）还是真机执行/报告（`state=completed`/`stopped`），均以结构化 **Markdown 测试用例**（含基本信息与结论/状态、物理接线拓扑表、测试用例参数表、通过条件与核对/实测结果）作答；核对范围严格按 `sanity.verified_scope`、`sanity.absent_layers`、`sanity.unverified_args` 与 `params` 表述，绝不把 `unverified_args` 中的命令参数说成已在 XML 逐字段核对，未同时配置并核对 L3 IP 与 L4 TCP/UDP 时不称“五元组已核对”。
