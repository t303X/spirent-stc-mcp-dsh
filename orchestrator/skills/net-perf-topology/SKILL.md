---
name: net-perf-topology
description: 展示网络性能用例的机箱和端口拓扑
---

# 展示网络性能用例的机箱和端口拓扑

普通 DSH 会话使用 `stc_orch_*` 编排工具。

用 `stc_orch_prepare` 中的已解析用例生成或转述拓扑。标明机箱、测试仪 TX/RX、DUT 连接及流向。按用户提供的端口号记录准备阶段输入，执行后根据 `evidence.json` 的 discover 回执核对。端口不明先走 `stc_orch_ask` 澄清。链路标称速率由用户提供或引用真实证据。
