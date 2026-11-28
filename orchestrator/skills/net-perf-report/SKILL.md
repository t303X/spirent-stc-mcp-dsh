---
name: net-perf-report
description: 读取网络性能运行报告和原始证据
---

# 读取网络性能运行报告和原始证据

普通 DSH 会话使用 `stc_orch_*` 编排工具。

一次运行返回 `run_id` 后，用同一个编号查询状态。`finished=true` 表示这次运行已经结束，按返回的结果与文件路径回答用户。只有用户另行要求复测时才开始下一次运行。

工具已给出 `user_message` 时，以这段原文答复本次结果，保留报告路径。只有用户另问细节时，才从该报告引用对应字段。帧长、线速换算、台架地址和真机启动条件都以对应证据为准。

回答只引用用例或报告实际采用的协议版本、单位和观察范围。抽查部分目的地址时报告样本数与结果。报告整表容量需要相应的完整表项证据。

回放合成 VLAN 观测时，调用 `stc_orch_run`，传入已保存的 `case` 和 `fake=true`。用户提供原始 JSON 时，把全文逐字作为 `synthetic_evidence` 字符串传入，保留重复键，让工具检查。用户已有结构化观测时可传对象。报告逐口聚合计数结果和缺少的端口观察，产品验收沿用工具返回值。确认逐帧完整性需要逐帧标识，因为等量漏帧与重复帧可使总数相等。

使用 `stc_orch_run` 或 `stc_orch_status` 返回的 report / evidence 路径。引用实际后端、端口、帧长、配置负载、tx/rx/loss、复测与 stop 证据。分别展示 `execution_status`、`measurement_status` 和 `acceptance_status`。有效原生测量无产品阈值时运行结果为 `COMPLETED`，验收为 `NOT_EVALUATED`；fake 一律不评价 DUT。吞吐报告最高已复测通过点与搜索终止原因。普通 FR 的宿主计时派生 fps 标明为估算。引用急停和释放回执解释取消及操作边界。
