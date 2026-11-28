# 执行、测量及产品验收

报告使用编排器作出的三态。RFC 结果见 `verdict.json` 与 `evidence.json`，
通用结果及原始回执见 `toolkit-result.json`，向用户提供相应报告路径。

| 维度 | 状态 | 依据 |
|---|---|---|
| 执行 | `COMPLETED` / `FAILED` / `CANCELLED` / `NOT_RUN` | 计划步骤与清理回执，通用计划预览记 `NOT_RUN` |
| 测量 | `VALID` / `INCONCLUSIVE` / `DRY_RUN` / `NOT_MEASURED` | 实际运行及可用证据，通用计划预览记 `NOT_MEASURED` |
| 产品验收 | `PASS` / `FAIL` / `NOT_EVALUATED` | 明确验收阈值与有效真机测量的比较 |

- 无阈值的有效真机运行报告 `COMPLETED / NOT_EVALUATED`。零丢包工作点是测量值。
- 进入验收使用对应方法的最终有效证据；吞吐用最终复测。搜索过程中出现丢包是定位证据。
- 真机数据按预期接收端口、实际流和方向关联。只使用仪表支持的计时。时延须有正数接收帧支持。
- 停止未确认、仪表回执矛盾或缺少对应计数时为 `INCONCLUSIVE`，连同错误和手工核查项写入报告。
- RFC fake 显示 `DRY-RUN`。通用离线显示 `PLAN_PREVIEW`，这两种离线模式的产品验收均为 `NOT_EVALUATED`。
- 特殊目录计划的数值从受控只读结果取得。写操作状态、配置回显和命令完成状态记录在执行证据中。
