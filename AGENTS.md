# AGENTS.md — mcp_dev 全局规范

接续开发先读 [当前路线](GOAL.md)。DSH 模型理解需求并填结构化参数，TestCenter 自带的 RFC 测试和高层 API 执行。
下文和 `handoff.md` 描述 `r9-baseline` 的实现与维护约定。涉及新功能、接口选择和离线完成标准时，以当前路线为准。

## 0. 这个仓库是什么

一个由 DSH 对话入口、orchestrator、thin MCP 和 toolkit 组成的网络测试项目。
其中 **thin stdio MCP server** 把 Spirent TestCenter 5.18 的原生 `stc::` 调用暴露成 8 个工具。
AI 负责需求理解、方法选择和方案解释；orchestrator 负责确定性执行、测量计算和报告；
thin server 只负责调用、设备状态和回执，**不判断测试是否通过**，不做报告。

8 工具面的唯一契约见 `THIN_V0.md`。本文件是工程规范；涉及 thin 工具面时以其契约为准。

### 2026-11-14 通用 TestCenter Agent

- 普通 DSH profile 仅注册编排入口。编排器按可执行 RFC 模板、厂商 HLTAPI 或成熟配方、特殊目录操作的顺序选择。
- 输入不足时一次问齐。已获用户当前测试授权且参数齐备时保存具体用例并自主运行，无需逐步确认。用例采用普通修订号、执行输入快照和差异检查。
- 标准与高层均覆盖不了的明确需求才进入目录操作。记录缺口及具体步骤、作用域、结果和清理，禁止任意 Tcl。无已知配方时做一轮有界能力查找。
- “最大转发速率”明确 throughput、FRMOL 或 MFR。输出实际测量值、仪表证据、产品验收三态。fake 无产品通过或失败结论。
- 保留显式速率、端口范围、Tcl 转义、分向计数及 STOPPED 验证。未确认停流则保留预约并记录人工操作。
- 复用执行器、搜索、MCP SDK client 和 TclBridge。默认一个会话 Agent。DSH 与 TestCenter 5.18 真机行为以现场验证为准。
- 已完成基线的离线验收；后续按 GOAL.md 持续开发并编写回归，必要静态检查随开发进行，运行验收最后集中。目标 DSH 的宿主工具可见性及真机行为待现场验证。
## 1. 开工前读什么（按顺序）

先按顺序读取以下入口，再按当前任务读取相关包实现；不要无目的扫描整个仓库：

1. `THIN_V0.md`
2. `README.md`
3. `src/spirent_mcp/server.py`（thin 工具实现；编排任务主要修改 orchestrator）
4. `src/spirent_mcp/backends/base.py`、`fake.py`、`native_tcl.py`
5. `src/spirent_mcp/bridge/protocol.py`、`tcl_bridge.py`
6. `src/spirent_mcp/config.py`、`core/errors.py`、`core/safety.py`
7. `tests/conftest.py`
8. 外部规范：
   - MCP 构建指南：https://modelcontextprotocol.io/docs/develop/build-server
   - MCP Python SDK：https://github.com/modelcontextprotocol/python-sdk
   - mcp-builder skill（若客户端有）：https://github.com/anthropics/skills
   - Google Python Style：https://google.github.io/styleguide/pyguide.html
   - Ruff：https://docs.astral.sh/ruff/

**不要读**旧仓库 `D:\Qoder_Work\MCP_DEV` 的 `docs/05*`、`docs/09*`、`core/plan.py`、`core/job.py`、`core/results.py`、`core/rfc2889_*`、`scripts/probe_stc*`。那些是已冻结的重型层，读了只会诱导你重造。

## 2. thin MCP 范围（仅约束 8 工具面）

| 工具 | 作用 |
|---|---|
| `stc_env` | 版本、tclsh/lib、backend |
| `stc_discover` | connect + 端口 + license，返回 `session_id` |
| `stc_reserve` | `action=reserve\|release` |
| `stc_apply` | 下发 flows，返回 `traffic_id` |
| `stc_start` | 按 `duration_sec` 启流 |
| `stc_stop` | 停流，返回 `stopped=confirmed\|unconfirmed` |
| `stc_stats` | 读原始计数 |
| `stc_panic` | 独立急停，默认不释放端口 |

**thin 非目标**：plan 校验、plan_hash、preflight、job/checkpoint/resume、verdict/证据层、RFC2544、RFC2889、协议仿真、catalog、raw Tcl 工具、GUI 自动化、报告系统。
方法、用例、测量判定与报告属于现有 orchestrator，不能把 thin 非目标解释为全仓库禁止。

超出范围 → 返回 `E_NOT_IMPLEMENTED`，不要顺手实现。

## 3. 目录与依赖方向

```text
src/spirent_mcp/
├── server.py          # 唯一工具面；8 个 @mcp.tool()
├── config.py          # 唯一配置入口
├── bridge/            # 复用：tclsh 进程、帧协议、JobObject
├── backends/
│   ├── base.py        # 复用：接口
│   ├── fake.py        # 复用：离线状态机
│   ├── native_tcl.py  # 扩展：真实 stc:: 命令
│   └── tcl_scripts/   # 新增：每个操作一份 .tcl 片段
└── core/
    ├── errors.py      # 复用：错误信封
    └── safety.py      # 复用：端口/chassis 校验
```

依赖只能单向：`server → backends → bridge`；`server → core`。禁止反向 import，禁止 backends 调 server。

本仓库还有两个独立包，不属于 8 工具面；toolkit 复用 bridge/config/errors，
orchestrator 通过 MCP SDK stdio 调用，不导入 thin 内部实现：

- `orchestrator/`：RFC 方法卡、HLTAPI 与目录用例的执行、测量和报告，通过 MCP SDK stdio 调用相应工具，不导入 `spirent_mcp` 内部；
  **当前实现**的 `case.json`（RFC 用例）与 `toolkit-case.json`（通用 API 用例）都用
  `schema_version` + `case_kind` + `revision` + 原始需求/回答快照记录输入；
  `run --case` 用保存的 intent 重建计划并校验参数，参数过时返回 `E_CASE_STALE`；
  CLI 真机运行必须 `run --case`。普通 DSH 的 `stc_orch_run` 可接收需求和回答，在当前测试授权范围内先保存完整用例，再执行该快照。
  已移除 `spec_hash` 及按哈希审批的机制；不再新增哈希/审批层。
- `toolkit/`：通用对象模型逃生舱（16 工具），受 catalog + 真机验证闸门约束；边界见 `CAPABILITIES.md` §4.5。

`toolkit/` 是独立的**通用设备工具面**；orchestrator 另有业务编排工具面。
“只有 8 个工具”仅指 thin 服务的 tools/list，不是整个项目工具总数。toolkit 边界为：

- 专家工具面只做 catalog 里的对象/命令操作（`stc_api_create/config/get/delete/perform/subscribe/results`），
  **不提供 raw Tcl 入口**；Tcl 由固定模板 + 转义生成，用户字符串不直接进 Tcl。
- 闸门是 per-op 分组：`output/api_verification.json` 里 `connect`/`objects`/`commands`/`results`/
  `traffic`/`cleanup` 各组 `passed` 才放行对应操作，否则 `E_UNVERIFIED`；
  当前验证文件还绑定 catalog 的 `schema_version` + sha256，catalog 变了旧证据失效（`E_ENV_UNSUPPORTED`）。
  后续简化绑定机制时须同步修改 gate、验证脚本与测试，保留真实操作验证范围；不要扩散文件哈希。
  目录证据由 `toolkit/scripts/verify_api.py` 在真机窗口生成。内部 HLTAPI 用 `verify_hlt.py` 现场验证版本、端口映射和配方；其证据独立于六组目录闸门。
- 错误信封是简化的 `{ok:false,error:{code,message}}`（无 `envelope_version`）；
  thin 的 `envelope_version 1.0` 只约束 8 工具面。
- 速率规则仍适用：用 toolkit 建 `StreamBlock` 时必须显式设置 `-Load`/`-LoadUnit`，
  不得依赖 TestCenter 隐式默认值（`stc_api_lint` 会对缺失的 load 给出警告）。

## 4. 复用清单（不要重写）

| 文件 | 规则 |
|---|---|
| `bridge/protocol.py`、`tcl_bridge.py`、`job_object.py`、`boot.tcl` | 原样复用；要改先说明理由 |
| `backends/base.py` | 原样复用；新增方法可以，不要改旧签名 |
| `backends/fake.py` | 复用状态机；缺的 thin 方法加上，不要复制第二份 |
| `config.py` | 原样复用；不要新建第二个配置解析器 |
| `core/errors.py` | 原样复用；不要另造错误 JSON |
| `core/safety.py` | 原样复用；不要另写脱敏/路径检查 |
| `scripts/probe_env.py` | 只读工具；环境自检用 |

## 5. 反堆叠规则（不要造史山）

1. **单一事实来源**：thin 工具在 `src/spirent_mcp/server.py`，编排工具在 `orchestrator/src/stc_orchestrator/mcp_server.py`，通用工具在 `toolkit/src/stc_toolkit/tools_*.py`；thin Tcl 操作片段在 `backends/tcl_scripts/`，toolkit 复用现有固定模板生成器；复用各包已有配置及错误入口，不复制第二套。
2. **禁止 wrapper 套 wrapper**：`server → backend → bridge` 已经够；不要加 service / manager / repository / adapter，除非有 3 个以上真实调用点。
3. **禁止提前抽象**：3 行重复代码可以接受；不要为“以后可能”造通用框架。
4. **禁止复制重型层**：`plan/job/results/session/rfc2889` 一行都不要抄进来。
5. **禁止死代码**：不写注释掉的大段代码、不写“以后再接”的空壳、不写没有调用点的 helper。
6. **禁止顺手重构**：只改当前任务需要的文件；不要“既然来了就整理一下”。
7. **新增依赖要证明**：能用 stdlib 就用 stdlib；新增一个包要在 commit message 写一句理由。
8. **文件预算**：`server.py` ≤ 300 行；每个 backend 文件 ≤ 300 行；超了就按操作拆文件，不要按“层”拆。
9. **测试预算**：复用每个工具的基本用例和 fake 端到端；按实际行为风险补少量参数化测试，不为固定数量或覆盖率堆测试。跨包修改要覆盖相关包，根 pytest 仅覆盖 thin。
10. **文档预算**：长期规范以 `AGENTS.md` / `THIN_V0.md` / 根 `README.md` 为入口，相关包的现有使用说明按需同步。用户明确要求的评审 Markdown 可以单独交付，不将其变成第二套长期规范。
11. **不做无意义防御**：外部输入在入口校验，内部使用已解析对象；设备回执核实状态。不要层层重复同一类型检查、捕获所有异常返回默认值或自动重试有副作用操作。
12. **数据与判断**：方法参数单一来源，展示与执行使用同一解析后数据；AI 不覆盖确定性数值判据，fake 不得输出真实 DUT 的合格/不合格结论。
13. **完整需求**：`answers.requirements` 与参数共同构成输入合同。明确的指标、协议、地址族、拓扑和附加条件必须保留；关键词只能给出候选，不能覆盖结构化输入。每个接受的字段必须被实际消费；未知字段报输入错误，已知但当前方法不支持的字段报具体方法缺口，只有缺少必要值才询问。保存用例重载沿用同一解析与覆盖检查。
14. **高层扩展**：优先扩展已有方法或安装有来源的命名配方，复用当前会话、固定调用、结果引用与停止流程。配方步骤和覆盖范围须与实际能力一致；配置成功、协议邻接和 DUT 已学习路由是不同事实。现场证据可以绑定语义合同、版本、端口和配方修订，不把日常参数逐值锁定为校准参数。

## 6. 编程规范

- Python 3.10，依赖：`mcp[cli]>=1.30,<2`、pytest、ruff；其余用 stdlib。MCP SDK 最低支持并验证版本为 1.30.0。
- FastMCP 从 `mcp.server.fastmcp` 导入；**不要升 mcp 2.x**（2.x 改了 API）。
- PEP 8 + Google Python Style；4 空格；类型注解；模块/函数短 docstring；行宽 100。
- `ruff check .` 必须过；`python -m pytest -q` 必须绿。
- **stdio server 绝不 `print` 到 stdout**；日志走 stderr 或文件。
- 一个工具一个函数；参数用简单类型（`str` / `int` / `float` / `list[dict]`），不要传自定义对象。
- 异常只捕获具体类型；工具内把 `MCPError` 转成 `exc.envelope()`，不要裸抛栈。
- 用户字符串不拼进 Tcl；端口只接受 `^\d+/\d+/\d+$`；其余走白名单/固定片段。
- 并发只用一个内存 `sessions` 字典 + `threading.Lock`；不要引入队列/actor/事件总线。

## 7. 安全规则

- 速率必须显式三选一：`rate_pct` / `rate_fps` / `rate_l2_bps`；**绝不默认 10%**。
- `stc_stop` 只有观测到 `Generator.State == STOPPED` 才返回 `confirmed`；否则 `unconfirmed` + 人工步骤。
- `stc_panic` 默认只停流、不释放端口；`release_ports=true` 才释放。
- 未在真机验证的命令返回 `E_NOT_IMPLEMENTED`，写清缺哪条证据；不伪造成功。
- 测试不连机箱；只用 `FakeBackend`。
- 不暴露 raw Tcl；不提供“执行任意字符串”的入口。

## 8. 工作流

1. 读上面第 1 节；不要先改代码。
2. 用 ≤10 行写清楚：改哪些文件、复用哪些模块、怎么测。
3. 实现最小改动；先跑通 fake，再补 native 片段（未验证就 `E_NOT_IMPLEMENTED`）。
4. 代码改动跑 `ruff check .` 和 `python -m pytest -q`；跨包改动再跑 `python scripts/test_all.py`。检查无法执行时写明环境原因，不报告通过。
5. 自查：有没有第二套设备状态机？有没有重复 helper、死代码或多余 hash？thin 是否仍为 8 工具？业务编排是否仍在 orchestrator？
6. 本地 git commit，message 写清“做了什么/为什么”。

## 9. 验收

- 客户端只看到 8 个工具，名字与 `THIN_V0.md` 一致。
- fake 端到端：`discover → reserve → apply → start → stats → stop → release`。
- `stc_stop` 的 `unconfirmed` 路径有测试。
- `ruff check .` 通过，`pytest` 全绿。
- 代码里没有第二套 bridge / 配置 / 传输 / 状态机。
