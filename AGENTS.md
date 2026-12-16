# TestCenter 助手开发约定

本文件用于修改仓库的开发任务。普通测试会话按 TestCenter Skill 使用 MCP，向用户报告配置及观测项。Git 增删和开发验收统计用于项目交付。

## 工作边界

当前工作副本位于 `D:\DSH_WORK\mcp_dev`，以 Git 记录版本；`E:\GPT_WORK\MCP_Dev\spirent-dsh-deploy-20261127\project` 为历史部署路径。R9 基线为 `r9-baseline`。原始方向文档《给Agent的方向指引_TestCenter.md》的历史路径为 `E:\DSH_WORK\MCP_Dev\`。当前范围为离线配置。实验台和现场网络须待用户开放。版本目录或 ZIP 仅在用户提出交付需求时处理。

## 分工与方法顺序

1. DSH 模型借助 [Skill](dsh/testcenter/SKILL.md) 理解意图、追问、选择方法，用中文解释结果。缺项一次集中询问，最多三问。自然语言保留在对话中，MCP 接收结构化参数。工具说明只描述参数及作用范围。Skill 和工具须适用于不同模型。
2. 先用厂商 RFC 测试，再用 HLTAPI 或原厂样例。增加能力前先查本机 `HltAPI/SourceCode`、`HltAPI/SampleScripts`、`SampleScripts` 和 `capabilities/api_catalog.json`，记录依据。RFC 搜索、学习、计时和结果计算由 TestCenter 完成。可用标准或原厂默认值时，回复中列明实际取值。
3. 高层能力有明确缺口时才使用原生 API。先展示步骤、端口、负载和预期产物，等用户确认该计划，再通过同一服务提交。普通广播和 RFC 2889 广播转发基准须区分。
4. DSH 注册一个 FastMCP 服务，普通工具最多十个。复用现有 TclBridge、原厂会话、端口范围和 Tcl 转义。禁止在服务内套 MCP、用正则解析用户意图、自写 RFC 算法或重建审批、任务队列和哈希放行框架。

## 验证与结果

- 端口取自台架允许范围，固定流量必须给出速率。静默口列入观察范围与 `expect`，流内 `rx_ports` 只列应收端口。用户给出的门槛保留为判定条件。
- 离线执行走真实 `sth::connect -offline 1` 与 `SaveAsXml`，比对导出配置的关键字段、端口与序列绑定。保留厂商错误。离线只报告配置是否被接受及待测项；吞吐、隔离、协议状态和产品判定均须有实测证据。
- 停止任务须以观测到的状态作答。真机阶段另行验证端口预约、实际发流与停流确认。当前禁止访问机箱和现场网络。
- `ruff check .` 和 `pytest` 从项目根目录运行。新增测试优先覆盖真实输入边界、原厂 XML 回读、错误路径及实际入口。不要用 FakeBackend 回归数量代替厂商验证。
- 每轮用一页以内说明实际变化、Git 增删、验收证据和剩余边界。阶段 5 按 `tests/data/stage5-prompts.json` 的 30 条需求逐条记录选型、追问及 XML 一致性。
