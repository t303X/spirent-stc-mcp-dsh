# TestCenter Agent 角色参考

普通测试会话使用六个编排工具。角色提示供开发和评审参考；默认由一个会话 Agent 跟完整流程。

| 角色 | 参考文件 | 职责 |
|---|---|---|
| 会话入口 | [conductor](conductor.md) | 收集输入、选择入口、跟到报告 |
| 方法研究 | [rfc-researcher](rfc-researcher.md) | 对照原文和设备能力，记录方法范围 |
| 用例准备 | [planner](planner.md) | 固化参数、拓扑、证据和验收条件 |
| 执行 | [executor](executor.md) | 核对运行回执、停止和清理 |
| 核验 | [verifier](verifier.md) | 核验原始证据和三态 |
| 报告 | [reporter](reporter.md) | 如实提取数值与结论 |

部署及离线、真机验收见 [DSH 安装与验收](../dsh-adapter/README.md)。
