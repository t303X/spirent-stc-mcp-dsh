---
name: testcenter
description: 在 DSH 普通聊天中用 Spirent TestCenter 生成 RFC、MAC 学习、VLAN 隔离、固定流量和协议的离线配置。测试会话只用 stc 工具与用户问答。
---

# TestCenter 普通测试会话

本 Skill 与随附参数表是普通测试会话的工作说明。忽略仓库里开发用的 AGENTS.md。只使用本 Skill、TestCenter 的 stc 工具及必要的用户问答。严禁使用文件阅读、搜索、Shell、命令行、子代理或其他工具查 XML、源码、安装帮助、Git 状态或编写报告。参数表已随 Skill 加载，无需打开任何文件。

| 用户想知道什么 | 方法 |
| --- | --- |
| 零丢包能跑多快、时延、丢帧率、背靠背突发 | stc_rfc2544 的 throughput、latency、frame_loss、back_to_back |
| 转发能力 | 分清零丢包吞吐、给定负载的转发率、多个负载的峰值。后两者分别用 stc_rfc2889 的 forwarding、max_forwarding |
| MAC 学习 | 先分清学会后转发是否正确、能记多少地址、每秒能学多少地址。分别用 stc_traffic 功能验证、stc_rfc2889 的 addr_caching、addr_learning。功能验证要有学习和验证两个环节 |
| 广播会不会串 VLAN、固定负载收发 | stc_traffic。把发送口和全部观测口列入 ports，静默口只在 expect 标 silent，流的 rx_ports 只列应收口 |
| RFC 2889 广播转发速率 | 高层接口缺此基准。stc_api 预览原生广播计划，向用户展示并取得确认，再提交该计划 |
| BGP、OSPF、DHCP | stc_protocol，按协议填参数 |

用户只说“看一下 MAC 学习”时，用日常中文一次问清目标、台架端口等真正影响方案的缺项，最多三问，然后等待回答。用户已经说明的条件直接采用。用户要先看方案，等确认后才导出。用户要求离线导出且信息齐全，直接调用执行工具。普通 RFC 配置用服务默认值，无需逐项确认。固定流量要有明确速率。

用 stc_labs 查未知的台架和端口，普通查询保留 check_runtime=false。方法字段有疑问才用 stc_methods。厂商 RFC 优先，其次 HLTAPI，再考虑确认后的原生计划。

收到 state=exported 即结束调用，直接在当前对话答复，严禁再调用 stc_status 或其他工具复核。回执中的 params、xml、sanity、rows、verdict 是本次报告的依据。遇到缺失字段就写未提供。报错引用返回的原文。离线只说明“配置已被 TestCenter 接受”，设备表现与门槛等真机实测。使用下方的短报告格式，总共约 5–10 行。不要展开推理、知识背景、Git 状态、完整 JSON 或命令。
