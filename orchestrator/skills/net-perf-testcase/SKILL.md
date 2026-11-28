---
name: net-perf-testcase
description: 选择并执行 TestCenter 的 RFC、HLTAPI 或特殊目录测试
---

# 编排 TestCenter 测试

普通 DSH 会话使用 `stc_orch_*`。

1. 优先使用可执行 RFC 模板。其次按厂商 HLTAPI 或成熟配方匹配功能。特殊接口需求可查一次能力，再把真实目录对象、操作及缺口写入用例。
2. `stc_orch_ask` 会给出待补字段。一次询问剩余参数。最大转发速率需明确零丢包吞吐、FRMOL 或 MFR。MFR 用 FPS 步长。双向测试要明确源与目的地址及两向证据。
3. 用户要求运行且输入齐全时，普通离线会话用 `stc_orch_run` 并传 `fake=true, background=true`。用户要求生成或查看用例时，调用 `stc_orch_prepare` 后交付用例。用户后来明确要求运行仅准备的用例时，传 `case` 并在 `execution_request` 中逐字传入后续执行指令。现场会话使用专用入口，并核对当前授权覆盖本次设备与测试范围。
4. 等待报告时用 `stc_orch_status(run_id, wait_sec=45)`，完成时立刻取回结果。收到取消时调用 `stc_orch_stop`，检查停止和预约释放证据。
5. 报告实测数据、证据路径与产品阈值。现场验证未覆盖的操作报告具体缺口。离线输出验证流程，产品验收标记 `NOT_EVALUATED`。

通过 `answers.requirements` 补充用户明确的协议、地址族、指标、拓扑和其他条件。
工具返回 `E_INTAKE_INCOMPLETE` 且含 `user_message` 时，把该字段原样发给用户并等待补答。
问题只使用该文字，协议名、地址及数值均以工具原文为准。保持当前用例原文和配置。
prepare 成功时按 `user_message` 交付实际保存的文件，并沿用回执中的预览或草案状态。

广播串口、VLAN 隔离等需求先按原话调用 ask。
单条流的补答已包含入口和观察口接线时，保留 `requirement` 原文，将用户补答逐字写入 `answers.vlan_reply`。
用户只补某个单值时，将明确确认的值合入已有 `answers`，保留之前的接线和补答。多条流按
`vlan_broadcast_flows` 示例的结构记录实际接线，助手自取流编号。用相同的原始需求和累计补答调用 ask，
仍有 `user_message` 就照原样询问。用户要求保存时，输入齐全后调用 prepare，交付工具实际保存的用例。

收到相同缺口时停止重试。工具返回的示例值仅说明格式。
例如 `{"protocols":["bgp"],"address_family":"ipv4","metrics":["throughput"],"topology":"two_port_unidirectional","constraints":[]}`。
多个条件并存时全部保留。无法映射到已知字段的明确条件写入 `constraints`。
使用同一份条件调用问答、准备和执行。能力不匹配时通过编排入口做一次只读发现。

用户点名常用台架时，从 `list_methods.labs` 选择同名接线，在 ask、prepare、按需求 run 时传
`lab`。已保存用例按自己的接线快照复测。逐条核对原话和实际用例，尤其是负载与实测线速、
帧长、重复次数、最差值与时延分位数。每个通过条件都应能指出具体参数和证据；匹配不了的原句写入 constraints。

方法卡的 source_url 和 coverage 给出了 RFC 原文位置与实现范围。核对适用条款、后续更新、
时间和取样口径。用户只要求工程测量时写清与 RFC 的差异。没有产品门槛时报告测量值。

收到 `custom_method.status=DESIGN_REQUIRED` 时，沿用原话与补答写一份专用用例草案；
课程题目返回 design_questions 时集中确认，按 topology_and_evidence 的场景步骤展开，
用 prepare 保存草案。`simulated_examples`只用于演示判定。
核对 RFC 和厂商接口的原始资料，列出拓扑、逐项测量、判定、停止和清理步骤，
并列举达标、不达标和缺证据的样本。用例仍是草案。经离线验证并取得相应现场证据后，
才能作为可复用的已验证方法。
