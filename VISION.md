# VISION — AI 驱动的 Spirent 测试编排（任务备忘）

> 历史规划记录（2026-11-12）；当前持续目标以 [GOAL.md](GOAL.md) 为准。
> 本文件记录**用户目标与路线图**，不属于 `THIN_V0.md` 契约；MCP 工具面仍以 `THIN_V0.md` 为准。

> 当前操作与状态以 [根 README](README.md) 和 [DSH 安装与验收](orchestrator/dsh-adapter/README.md) 为准。
> 下列实施记录含当时的接口、历史结果和已替代的验收语义。

## 0. 一句话目标

让 AI 听懂一句自然语言需求（例如“帮我测试交换机的最大转发速率”），
自动完成 **理解需求 → 出测试方案 → 真机执行 → 采集证据 → 判定 → 出报告/拓扑图/用例文档** 的全流程；
其中 **MCP server 只是“调真机”的那一环**，其余能力由编排层和各类 skill 承担。

## 1. 最终用户体验（验收场景）

```text
用户：帮我测试交换机的最大转发速率，机箱 10.x.x.x，端口 1/1/1 和 1/1/2。

AI：
  1) 复述需求并确认关键参数（帧长、时长、判定标准、是否允许起流）
  2) 给出测试方案（RFC 2889 forwarding rate：二分/步进找零丢包最大速率）
  3) 展示拓扑图（DUT、机箱、端口、流量方向）
  4) 人工确认后，自动执行多轮试探，每轮留证据（tx/rx/loss、Generator.State）
  5) 输出：最大转发速率结果表 + 判定结论 + 报告（含拓扑图、参数、原始数据）
```

通用性要求（不写死测试类型）：

```text
用户：帮我按 RFC 2544 测一下这台交换机的吞吐、时延和丢包率，端口 1/1/1 ↔ 1/1/2。

AI：
  1) 先查本地测试方法目录；没有则去 rfc-editor.org 取 RFC 2544 原文
  2) 抽取四项测试的步骤/参数/判定标准，写成结构化 catalog 条目（带 RFC 出处与版本）
  3) 后续流程同上：方案 → 拓扑 → 人工闸门 → 执行 → 证据 → 判定 → 报告
```

## 2. 分层架构

```text
┌─────────────────────────────────────────────────────────────┐
│ L1 意图层       自然语言 → TestIntent(JSON)                  │
│                解析测试类型/DUT/机箱/端口/参数/判定标准        │
├─────────────────────────────────────────────────────────────┤
│ L2 编排层       多 agent：Conductor / Planner / Executor / Verifier   │
│  · 把 intent 展开成步骤（plan），维护状态机                   │
│  · 决定调用哪个 skill / 哪个 MCP 工具                         │
│  · 搜索算法（如二分找最大速率）、重试、失败恢复                │
│  · 安全闸门（起流前人工确认、panic、清理）                    │
│  · 依据证据判定 pass/fail（MCP 不判定）                       │
├─────────────────────────────────────────────────────────────┤
│ L3 能力层                                                    │
│  · MCP server（本仓库 mcp_dev）：8 个真机原语                 │
│  · Skill：测试用例生成 / 拓扑图 / 报告 / 数据分析 …           │
├─────────────────────────────────────────────────────────────┤
│ L4 证据与产物层                                              │
│  · MCP 回执（session/traffic id、错误信封、Generator.State）  │
│  · 原始计数、每轮试验记录、最终报告、图、用例文档              │
└─────────────────────────────────────────────────────────────┘
```

## 3. 职责边界（最重要的设计原则）

| 组件 | 该做什么 | 不该做什么 |
|---|---|---|
| MCP server | 连接/发现/占用/下发/起停/读计数；返回回执与原始证据；未验证命令诚实报 `E_NOT_IMPLEMENTED` | 不判断测试通过、不做 plan 校验、不做搜索算法、不出报告、不提供 raw Tcl |
| 编排层 | 理解需求、生成计划、执行搜索/重试、判定、调度 skills、安全闸门 | 不直接拼 Tcl、不绕过 MCP 操作设备 |
| Skills | 用例文档、拓扑图、报告、数据分析等“内容生产” | 不直接碰设备 |
| 用户 | 确认方案、批准起流、最终决策 | — |

一句话：**MCP 提供“事实与动作”，编排层提供“决策”，skills 提供“表达”。**

## 4. 以“最大转发速率”为例的完整流程

1. **意图解析**：识别测试类型（RFC 2889 forwarding rate）、DUT、机箱 IP、端口、帧长矩阵
   （64/128/512/1518）、单轮时长、判定标准（零丢包）、速率搜索范围。
2. **方案生成**：测试用例 skill 产出 `plan.md`（步骤、参数、预期、风险、清理方式）。
3. **拓扑图**：拓扑 skill 产出 `topology.mmd` / `topology.svg`（机箱—端口—DUT—流量方向）。
4. **预检**：`stc_env` → `stc_discover`（端口/license）→ 校验端口 allowlist 与占用情况。
5. **人工闸门**：展示方案 + 拓扑 + 预检结果，用户确认后才允许起流。
6. **执行循环**（编排层算法，MCP 只执行单轮）：
   `stc_reserve` → `stc_apply`(rate) → `stc_start`(duration) → `stc_stats` → `stc_stop`；
   每轮记录 `{rate, tx, rx, loss, generator_state, stopped}`；二分/步进收敛到“零丢包最大速率”。
7. **异常处理**：任一步失败 → 按错误信封 `next_actions` 处理；必要时 `stc_panic`（默认不释放端口）。
8. **清理**：停流 → 释放端口 → 关闭会话（失败也要保证清理）。
9. **判定**：编排层按证据判定（如 loss=0 且达到目标速率），MCP 不参与。
10. **报告**：报告 skill 汇总结果表、判定、拓扑图、原始数据、复现命令 → `report.md`。

## 5. 现状盘点（2026-11-12；数字为当时快照，当前见 §29）

**已完成（mcp_dev v0，当时）**

- 8 个工具全部实现，fake 模式全链路验证通过；真实 MCP 客户端 SDK 联调通过；当时 18 个测试全绿
  （当前三套共 300：thin 117 / orchestrator 106 / toolkit 81）。
- native 后端：`stc::connect` 引导真实可用（本机 tclsh 8.6.10 + TestCenter 5.18 已确认），
  其余操作当时按契约返回 `E_NOT_IMPLEMENTED`；现在 13 个 native 方法都已实现，仍受
  `output/native_verification.json` 闸门约束（真机窗口期跑 `scripts/verify_native.py` 解锁）。
- 安全规则落地：速率显式三选一、stop 证据化、panic 默认不释放、端口/机箱校验、错误信封。
- 当时 6 个本地 commit，工作区干净（当前提交见 `git log --oneline`）。

**缺口（当时）**

- native 打流未实现、未在真机验证（本机到默认机箱网络不通）。
- 没有编排层、没有 TestIntent schema、没有 skill 契约、没有判定与报告流水线。

## 6. 路线图

| 阶段 | 内容 | 验收标准 |
|---|---|---|
| **P0（已完成）** | thin MCP v0 骨架 + fake 全链路 | 18 tests 绿；客户端只见 8 工具 |
| **P1 设备层打通** | native：connect / discover / inventory / licenses / reserve / release | 真机 `discover` 返回真实端口与 license |
| **P2 打流层打通** | native：apply（最小 L2 流）/ start / stop（证据）/ stats | 真机单流 E2E，stop 返回 `confirmed` + 证据 |
| **P3 编排 MVP** | 单场景“最大转发速率”：intent schema + 多 agent 编排（Conductor/Planner/Executor/Verifier）+ 搜索算法 + 人工闸门 + 报告/拓扑 skill；先在 fake 后端跑通 | 一句自然语言 → 完整报告（含图、证据、判定） |
| **P4 泛化** | 测试目录（RFC2544 throughput/latency/loss、RFC2889 forwarding rate…）、目录缺失时 RFC 官网检索/抽取/缓存、参数模板、失败恢复、并发/资源锁 | 新增测试类型只需加目录条目 + 用例，不改 MCP |
| **P5 产品化** | DSH 集成打包（MCP 连接 + skills + agents 一键安装）、审计日志、CI、权限/审批、多用户/多机箱、文档 | 可交给他人使用，出问题可追溯 |

## 7. 关键决策与待定问题

**已定的方向**

- MCP 保持 thin：**不把 RFC 测试逻辑塞进 MCP**。搜索、判定、报告都在编排层/skills，
  这样 MCP 可复用于任何测试场景，测试方法论可以独立演进。
- MCP 的 `E_NOT_IMPLEMENTED` 是特性不是缺陷：真机验证一条、放开一条，绝不伪造成功。
- 起流前必须有人工确认闸门；panic 始终可用。
- **通用优先（2026-11-12 拍板）**：测试方法不写死。内置常用方法目录（RFC2544/2889…）；
  目录里没有的，AI 运行时去 RFC 官网（rfc-editor.org）检索原文、抽取步骤/参数/判定标准，
  结构化校验后再执行；检索结果缓存进本地目录，逐步沉淀。
- **机箱按“稀缺资源”设计（2026-11-12 拍板）**：机箱 10.132.238.189 平时不可达，只在少数窗口开放。
  因此默认 fake/dry-run 全流程可跑；真机执行必须可在拿到窗口时一键切换、快速验收；
  所有真机结果必须留证据与时间戳，未验证能力继续诚实报错。
- **多 agent 编排（2026-11-12 拍板）**：编排层不是单个 agent 工具循环，而是角色分工的多 agent
  （Conductor / RFC Researcher / Planner / Executor / Verifier / Reporter），见第 11 节。
- **交付形态（2026-11-12 拍板）**：不做独立 GUI 应用；做“可移植编排包 + DSH 原生集成
  （skills/agents/MCP）”，DSH 插件只作为后期分发外壳，见第 11 节。

**待定（需要拍板）**

1. 首批测试场景清单：只做“最大转发速率”，还是同时做 RFC2544 四项？
2. TestIntent schema 的字段与版本策略（JSON Schema？谁维护？）。
3. Skill 的 I/O 契约：报告/拓扑/用例分别产出什么文件（md / mermaid / svg / json）；
   现成公开 skill 的复用清单正在由 subagent 调研，结论出来后定。
4. 判定标准来源：用户口述、用例模板，还是知识库？如何版本化。
5. 资源与并发：同一机箱多用户/多任务如何加锁；端口 allowlist 如何下发。
6. 机箱可达性：从哪台机器跑（本机网络到实验室机箱不通），是否需要跳板/远程执行；
   拿到开放窗口后由谁值守、失败时如何人工接手。

## 8. 下一步（30 天内可执行）

1. **确认范围**：首批场景 + DUT/机箱/端口 + 判定标准（见第 7 节待定问题）。
2. **打通 P1**：拿到可达机箱后，按 `discover → reserve → release` 顺序真机验证并放开 native。
3. **定义契约**：写 `TestIntent` JSON Schema；定义用例/拓扑/报告三个 skill 的输入输出。
4. **做 MVP**：先选一个场景（建议“最大转发速率”），编排层先用 fake 后端跑通全流程，
   再切 native 真机验收；过程中补齐 P2 打流操作。
5. **安全与清理**：人工闸门、panic、失败清理、审计日志，从 MVP 第一天就带上。
6. **演示与复盘**：用真实需求跑一遍，记录耗时、失败点、人工介入次数，再决定 P4 范围。

## 9. 整体验收（目标达成定义）

- 用户一句自然语言 → AI 给出可审阅的测试方案（含拓扑图、用例、参数、风险）。
- 人工确认后，AI 自动完成真机执行与清理，全程留证据、可追溯。
- 输出报告：结果、判定、原始数据、复现步骤；失败时能说明卡在哪一步、如何人工接手。
- 新增测试类型不需要改 MCP server（只加编排配置/用例模板）。
- 任何时刻 `stc_panic` 可一键停流；端口占用可查、可释放。

## 10. 与本仓库的关系

- `mcp_dev` 是 L3 的一个组件，**不要**把 plan/判定/报告逻辑加回这个仓库（`THIN_V0.md` 明确非目标）。
- 编排层、skills、测试目录建议放在独立目录/仓库，通过 MCP 协议与本仓库解耦。
- 本仓库继续遵守：8 工具、单一事实来源、文件预算、`E_NOT_IMPLEMENTED` 诚实原则。

## 11. 交付形态与多 agent 编排（2026-11-12 拍板）

### 11.1 为什么不是独立应用，也不先做 DSH 插件

| 形态 | 优点 | 代价 | 结论 |
|---|---|---|---|
| 独立 GUI 应用 | 可视化、可演示 | 重复实现聊天/审批/流式输出；前后端两套；迭代慢；用户已有 DSH GUI | 不做 |
| 纯 DSH 插件 | 一键安装、原生入口 | 插件能贡献 tools/skills/commands/preset/UI，但全插件化会把业务绑死 DSH 版本、跑在 Host 进程内无沙箱、换包需重启；本机 npm 可达但安装/UI 未验证 | 只做薄适配 bundle（接线），不做全插件化 |
| **可移植编排包 + DSH 集成** | 今天就能在 DSH 聊天里用；同一套核心也能在 Claude Code/Cursor/CI 跑；fake 模式可离线全链路测试；技能/角色可独立演进 | 需要维护一个 MCP 连接配置和 skill 安装说明 | **选它** |

一句话：**能力放在可移植的编排包与 skills 里，DSH 只是第一等公民入口；插件是以后的一键安装壳。**

### 11.2 交付物结构（目标仓库布局）

```text
stc-orchestrator/
├── mcp/                     # 本仓库 mcp_dev（thin MCP server，8 工具）
├── orchestrator/            # Python 编排核心（可脱离 DSH 运行）
│   ├── intent.py            #   自然语言/结构化 → TestIntent
│   ├── catalog/             #   RFC 测试方法目录（json + 来源 URL + 版本）
│   ├── rfc_research.py      #   目录缺失时的 RFC 检索/抽取/校验/缓存
│   ├── planner.py           #   TestIntent → TestPlan（步骤、参数、闸门、清理）
│   ├── executor.py          #   调 MCP 执行、重试、证据落盘
│   ├── search.py            #   二分/步进等速率搜索算法
│   ├── verdict.py           #   证据 → pass/fail/inconclusive（MCP 不判定）
│   └── report.py            #   证据 + 结果 → report.md / 拓扑 / 原始数据
├── agents/                  # 多 agent 角色定义与交接协议（prompt 文件）
├── skills/                  # 可复用 skill：rfc-research / test-case / topology / report
├── cli/                     # headless 入口：stc-orch run / plan / replay
└── docs/                    # 安装、接入 DSH/Claude、演示脚本
```

`mcp/` 可以保持独立仓库，通过 MCP 协议解耦；编排包只依赖 MCP 工具面，不 import 其内部模块。

### 11.3 多 agent 角色（DSH Agent Teams 直接可用）

| 角色 | 职责 | 产出 |
|---|---|---|
| Conductor（Lead） | 解析需求、编排、人工闸门、汇总 | TestIntent、任务分派、最终答复 |
| RFC Researcher | 目录缺失时检索 RFC 原文、抽取方法、写目录条目 | `catalog/<test>.json` + 出处 |
| Planner | 出测试方案、参数、拓扑草案、风险与清理 | `plan.md`、`topology.mmd` |
| Executor | 按 plan 调 MCP：reserve/apply/start/stats/stop/release，逐轮记录 | `evidence/*.json` |
| Verifier | 计算丢包/速率、搜索收敛判定、pass/fail/inconclusive | `verdict.json` |
| Reporter | 汇总结果表、判定、图、复现步骤 | `report.md` + 图 + 原始数据 |

规则：Executor 不判定，Verifier 不碰设备，Reporter 只读证据；任何起流前 Conductor 必须过人工闸门。

### 11.4 两种运行模式

1. **DSH 聊天模式（日常）**：用户一句话 → Conductor 用 Agent Teams 拉起上述角色 → 产出方案/证据/报告；
   适合探索性测试、需要人确认的窗口期。
2. **headless CLI 模式（回归/CI）**：`python -m stc_orchestrator run --intent intent.json --backend fake`，
   确定性执行已知目录里的方法，适合回归、批量、无人值守（起流仍受显式参数控制）。

### 11.5 DSH 集成方式（调研结论，2026-11-12）

- **MCP 不需要插件**：DSH 的 MCP 连接是纯 YAML 配置（本机已有零 JS 的 bundle 实例），
  直接登记 `python -m spirent_mcp`（stdio）即可；注意 DSH 会清洗 stdio 子进程 env，
  必须用**绝对路径 + 显式 env**（`STC_BACKEND`、`STC_TCLSH` 等）。
- **skills 用 bundle patch 注册**：DSH bundle 是声明 `dsh.bundle.patch` 的 npm 包；
  一个 ≤300 行、零依赖的适配 bundle 即可：patch 里加一条 MCP 连接（serverName=stc，
  绝对 python 路径）+ 约 20 行 JS 注册 3 个 SKILL.md；可选 agent preset 收窄工具面。
- **解释器限制**：本机系统 Python 3.10 已有 mcp 1.30.0，DSH 托管的 Python 3.12 没有；
  因此**不能加 pip 依赖、不能用托管解释器**，MCP server 必须用系统 Python 绝对路径。
- **npm 可达、pypi 不可达**：bundle 可走 npm/file:/link: 安装，但 `install_bundle` 落盘、
  UI 渲染、MCP 实连尚未验证（approvals 关闭，未安装）。
- 结论：**全插件化否决**（业务绑死 DSH 版本、插件跑在 Host 进程内无沙箱、换包要重启）；
  适配 bundle 只做“接线”，核心能力仍在 Python 包里。

### 11.6 交付边界（据此修订第 10 节）

- `mcp_dev`（本仓库）继续只做 thin MCP server，不吸收 plan/判定/报告。
- 编排核心、skills、agents、catalog 放在独立目录/仓库，通过 MCP 协议解耦；
  若放在同一工作区，也必须是独立包、独立依赖，不 import `spirent_mcp` 内部模块。

## 12. P3 落地记录（2026-11-12）（历史记录，数字不维护；当前值见 §24）

第 11 节的形态已落地为 `orchestrator/`（与 thin MCP server 同工作区、独立包）：

| 层 | 产物 | 状态 |
|---|---|---|
| 方法卡 | `catalog/` 3 张（后续增至 5 张，见 §19）：RFC2544 throughput（supported）、RFC2889 FR（partial）、RFC2889 地址缓存（partial，不可执行） | 完成；schema 与 errata 见 `output/research/rfc-methods.md` |
| 编排核心 | `src/stc_orchestrator/`：intent / catalog / planner / search / executor / verdict / report / mcp_client / cli | 完成，21 个测试全绿 |
| 执行 | 真实 stdio 子进程 `python -m spirent_mcp`（FakeBackend）；`--dry-run` 不连设备 | fake 端到端通过 |
| 判定 | PASS / FAIL / INCONCLUSIVE / **DRY-RUN**；fake 干净跑完只能是 DRY-RUN | 完成，报告不得比证据乐观 |
| 报告 | `report.md`（7 段中文）+ `evidence.json` + `topology.mmd` + `verdict.json` | 完成 |
| skills | `net-perf-testcase`、`net-perf-topology`、`net-perf-report`（含 references 与 render.py） | 完成 |
| agents | 六角色提示词 + 交接协议（Conductor/RFC Researcher/Planner/Executor/Verifier/Reporter） | 完成 |
| DSH 接线 | `dsh-adapter/`：MCP 配置行 + 可选 bundle 骨架（只接线，不做业务） | 文件完成；安装/UI 未验证 |

验证记录：`cd orchestrator && set PYTHONPATH=src && python -m pytest -q` → 21 passed；
`python -m stc_orchestrator run --intent examples/intent-fake.json --fake` → `DRY-RUN`，
退出码 0，7 段报告与证据文件齐全。

仍未完成（按路线图）：

- **P1 native 设备层**：只有 connect 是真实现；discover 的端口/许可枚举、reserve/release 仍需真机验证。
- **P2 native 流量层**：apply/start/stats/stop 全部 `E_NOT_IMPLEMENTED`；机箱只在少数窗口开放，
  需要在窗口期按 `backends/native_tcl.py` 的缺口清单逐条取证。
- **P4 泛化**：运行期 RFC 检索（当前方法卡是静态 JSON）；更多测试类型（latency/B2B/地址学习）。
- **P5 产品化**：DSH bundle 真正安装、skill 自动路由、CI 化。

一句话现状：**编排链路已通、可离线复现、可诚实降级；真机性能结论仍受 P1/P2 限制。**

## 13. P3.5 需求→用例落地（2026-11-12）

在 P3 基础上把入口从「手写 intent.json」前移到「一句自然语言需求」，补齐了整条链路：

```text
需求原话 ──ask──► questions.md（缺机箱/端口/类型/速率时必须追问）
        ──prepare──► intent.json + case.md + topology.mmd + plan.md（不连机箱）
        ──run --requirement──► case.md + evidence.json + verdict.json + report.md
```

| 层 | 产物 | 状态 |
|---|---|---|
| 需求澄清 | `src/stc_orchestrator/intake.py`：解析机箱/端口/帧长/时长/速率/测试类型；缺项生成 ≤3 个问题；时延/背靠背/路由协议/L4-7 直接拒绝 | 完成，8 个测试 |
| 用例生成 | `src/stc_orchestrator/case.py`：课程 9 字段 + 参数/判据/证据字段/可行性 4 项增量；8 段中文 case.md + case.json + topology.mmd | 完成，2 个测试 |
| CLI 全链路 | `ask` / `prepare` / `run --requirement`；运行目录同时写 case.md（先定契约）与 report.md（后交证据） | 完成，2 个 CLI 子进程测试 |
| 方法卡 | 4 张（后续增至 5 张，见 §19）：RFC2544 throughput（supported）、RFC2889 FR / 地址缓存（partial）、RFC2544 latency（partial，仅供澄清与拒绝） | 完成 |

课程资料研究结论（`output/research/course-overview.md` 330 行、`course-labs.md` 355 行）：

- 课程用例只有 9 个字段、参数内嵌在步骤里、预期结果只写「正常/不正常」；我们的 case.md 保留其字段并补
  参数表、判据表达式、证据字段、可行性，报告仍是表格口径（课程禁止结果贴图，兼容）。
- 课程 15 个用例按当前 8 工具可行性：**1 个直接可做、3 个降级可做、11 个不可做**。不可做集中在
  MAC/IP/VLAN 流构造、逐端口统计、时延/抖动、协议仿真、路由收敛（后者本身无 RFC 方法学）。
- 最小升级（ROI 最高）：flows 增加 `src_mac` / `dst_mac` / `vlan_id`，`stc_stats` 增加 per-rx-port 统计
  → 可解锁实验 1 的全部 3 个用例；时延需 P2 原生层时间戳。
- 速率口径注意：`rate_pct` 上限 100，超速丢包类用例必须用 `rate_fps` / `rate_l2_bps`。

验证记录：`cd orchestrator && python -m pytest -q` → 33 passed；`mcp_dev` 18 passed；
`ask` 对模糊需求输出 3 个问题 + 默认假设；`prepare` 生成 5 个文件；`run --requirement … --fake`
→ `DRY-RUN`（64B/512B 均 100 rate_pct），case.md 94 行、report.md 105 行、证据齐全。

真机降级验证（2026-11-12）：对不可达的 `10.132.238.189` 跑 native → **INCONCLUSIVE**，退出码 2，
`report.md`/`evidence.json` 落盘并保留 TestCenter 原文
`E_TCL_ERROR: Failed to connect to chassis 10.132.238.189`。这次验证还抓到一个真实 bug：
MCP Python SDK 在 `env=None` 时会清洗子进程环境变量，导致 `STC_BACKEND=native` 没传进去、
native 请求静默跑成 fake 并误判 PASS；已修复为 CLI 显式传 `STC_BACKEND`，且判定必须以
`stc_env.backend` 实测值为准（请求/实测不一致 → INCONCLUSIVE），并补了 4 个测试（37 passed）。

一句话现状：**「需求 → 追问 → 用例/方法/拓扑 → 执行 → 证据 → 报告」已可离线全链路跑通并诚实降级，
只差把 native 层接到真实 Spirent 仪表（P1/P2）。**

## 14. P3.6 聊天内直连（DSH 连接器，2026-11-12）

用户要求「不用命令行，集成进 harness」。落地方案是**两个 MCP 连接器**，不装插件、不改 DSH 代码：

| 连接器 | 进程 | 工具 |
|---|---|---|
| `spirent-stc` | `python -m spirent_mcp`，cwd=`mcp_dev\src`，env `STC_BACKEND=fake` | `mcp__spirent-stc__stc_*`（8 个薄工具） |
| `stc-orchestrator` | `python -m stc_orchestrator.mcp_server`，cwd=`orchestrator\src` | `mcp__stc-orchestrator__stc_orch_*`（4 个编排工具） |

编排工具即聊天入口：`stc_orch_list_methods` → `stc_orch_ask`（缺项追问）→ `stc_orch_prepare`
（case.md / topology.mmd / plan_summary，不连机箱）→ `stc_orch_run`（默认 fake=DRY-RUN；真机
窗口期显式 `fake=false`）。DSH 会清洗 stdio 子进程环境变量，连接器必须用绝对 `command`/`cwd`
并显式给 `PYTHONUTF8=1`；编排器连接器再给 `PYTHONPATH=<repo>\src`。已验证：两个连接器均
「已连接」，工具发现为 4 个 `stc_orch_*` + 8 个 `stc_*`；`python -m stc_orchestrator.mcp_server`
的 stdio handshake 与 ask 调用通过；测试 43 passed（新增 6 个 MCP 服务面测试）。

边界不变：连接器只是接线；fake 结论仍是 DRY-RUN；真机结论仍取决于 P1/P2 native 层。

## 15. P1/P2 native 层实现：诚实闸门，不是技术上限（2026-11-12）

用户问「native 只有 connect 是真的，其余 E_NOT_IMPLEMENTED，这个不能做到吗」。结论：**能做到**。
`E_NOT_IMPLEMENTED` 是 AGENTS.md §7 的诚实规则（未在真机观测过的命令不得伪造成功），不是能力上限。
做法是先离线把 API 挖清楚，再把代码写完，最后用一次真机观测来解锁：

- **离线取证**：本机 TestCenter 5.18 自带 `stc::help`（1378 条命令、2033 个 configType）和官方
  `SampleScripts\`，不需要机箱就能确认 `ReservePort` / `GeneratorStart` / `stc::subscribe` 等语法与
  返回字段；所有 Tcl 片段按此写成。
- **实现**：`backends/tcl_scripts/` 10 个片段（inventory/licenses/reserve/release/apply/start/stop/
  stats/panic/abort）+ `NativeTclBackend` 全部 13 个方法 + `native_support.py`（Tcl 字面量、证据文本、
  人工步骤）。`native_tcl.py` 286 行、`native_support.py` 41 行，均 ≤300 预算。
- **验证闸门**：`NativeTclBackend` 读取 `output/native_verification.json` 的 `ops.<name>.status`；
  没有 `passed` 的操作返回 `E_NOT_IMPLEMENTED`，并在错误里写明缺哪条证据。机箱窗口期执行
  `python scripts/verify_native.py`（connect → inventory → licenses → reserve 2 端口 → apply 64B
  10% 流 → start 2s → stats → stop → release → disconnect），成功即写回证据，对应操作自动解锁。
- **安全例外**：`panic` 不受闸门限制，永远尝试真实 `GeneratorStop` 并报告观测到的
  `Generator.State`；观测不到就返回 `unconfirmed` + 人工步骤，绝不谎报已停。
- **测试**：新增 14 个 stub-bridge 用例（未验证即拒绝、验证文件解锁、CSP 渲染、apply/start/stats/
  stop 往返、stop unconfirmed、未预留端口拒绝、panic 默认不释放端口）；`pytest -q` 32 passed。

现状边界：真机仍不可达（10.132.238.189 平时关闭），所以现在 native 操作仍会返回
`E_NOT_IMPLEMENTED`——但缺的不再是代码，而是一次机箱窗口内的观测。窗口期跑一次
`scripts/verify_native.py` 即可翻闸门；之后 native 的 discover/reserve/apply/start/stats/stop
就是真命令，报告结论从 DRY-RUN 升级为可判 PASS/FAIL。

## 16. 时延等原始测量：从「没有」到「有测量、无编排」（2026-11-12）

用户问「为什么没有时延之类的？」。原因有两层，不是 TestCenter 不支持：

1. thin v0 的 `stc_stats` 契约只冻结了 tx/rx/loss 原始计数；`apply.tcl` 也只订阅了
   `TxStreamResults` / `RxStreamResults` 的 `FrameCount`，时延需要另一类结果对象。
2. native 层整体在真机验证闸门后，所以即使加了字段，也要机箱窗口才真正产出数据。

离线查证（`stc::help` + 结果对象帮助页，无需机箱）后确认正确对象是
`RxStreamSummaryResults`（父对象 StreamBlock，自动创建），只读字段
`TotalLatency` / `AvgLatency` / `MinLatency` / `MaxLatency`（单位微秒），
`RxStreamResults` 的帮助里明确写「不要用这个对象取结果，请用 RxStreamSummaryResult」；
按端口聚合则用 `PortAvgLatencyResults`。时延时间戳依赖 `apply.tcl` 已经开启的
`-insertSig true`，无需额外配置。

本次落地：
- `apply.tcl`：RX 订阅改为 `RxStreamSummaryResults`，属性
  `{FrameCount TotalLatency AvgLatency MinLatency MaxLatency}`。
- `stats.tcl`：在原有 `tx/rx/states` 后追加 `avg/min/max` 微秒；`avg = TotalLatency / rx`，
  min/max 取各 handle 的非零极值；输出格式 `tx\trx\tstates\tavg\tmin\tmax`。
- `native_tcl.py`：解析新字段，`stc_stats` 返回 `latency_avg_us` / `latency_min_us` /
  `latency_max_us`（无接收帧时为 `null`）；单流时 per_flow 同步带时延。
- `fake.py`：`FakeScenario.latency_us`（默认 100）模拟确定性时延，
  `avg = latency_us + frame_size/32`、`min = avg-10`、`max = avg+20`，用于离线验证链路。
- orchestrator：`report.md` 的结果表在有时延数据时增加「平均时延 (us)」列；
  `rfc2544.latency` 卡片从 `missing` 改为 `partial`，说明测量已可用、但
  RFC 2544 §26.2 的「先测吞吐、再在吞吐速率下 ≥120s、第 60s 打标」尚未自动串接，
  仍不提供 execution，planner 继续拒绝执行。
- 文档：`THIN_V0.md` / `README.md` 的 `stc_stats` 行补上可选时延字段。

边界不变：这是**原始测量**，不是判定；阈值（如 `latency_ms <= threshold`）必须由需求方给出，
没有证据不得判 PASS。逐帧时间戳、抖动/丢包模式分析、RFC 2544 完整时延流程仍在后续路线图。

补充（同一次改动）：抖动（jitter）也来自同一个 `RxStreamSummaryResults` 对象
（`AvgJitter` / `MaxJitter` / `MinJitter`，微秒），`stc_stats` 现在同时返回
`jitter_avg_us` / `jitter_min_us` / `jitter_max_us`；报告结果表增加「平均抖动 (us)」列，
fake 后端按帧长模拟确定性抖动。背靠背（B2B）、时延直方图、逐帧时间戳仍未实现。

## 17. 抓包能力：从「做不了」到「窗口内可抓、证据落盘」（2026-11-12）

用户问「假如测试中涉及到抓包，不就做不了了吗」。结论：能做，TestCenter 原生支持，
之前只是没暴露。离线查证（`stc::help` + `SampleScripts/Anatomy.tcl`，无需机箱）：

- 抓包对象挂在端口下：`stc::get <portHandle> -children-capture`；
- 配置：`stc::config $capture -mode REGULAR_MODE -srcMode TX_RX_MODE`
  （可选 `BufferMode` WRAP/STOP_ON_FULL、`SliceMode` 等）；
- 控制：`stc::perform CaptureStart -captureProxyId $capture` / `CaptureStop`；
- 落盘：`stc::perform CaptureDataSave -captureProxyId $capture -FileName <path>.pcap
  -FileNameFormat PCAP -IsScap FALSE`；
- 计数：`stc::get $capture -PktCount`。

本次落地（不新增第 9 个工具，保持 8 工具契约）：

- `stc_start(traffic_id, duration_sec, capture_ports=[])`：启流前对指定端口
  `capture_start`，返回 `capture: {ports, state: CAPTURING}`；
- `stc_stop(traffic_id)`：停流后自动 `capture_stop`，返回
  `capture: {ports, files, pkt_count, source}`，PCAP 落到 `output/captures/`；
- backend 协议新增 `capture_start(ports)` / `capture_stop(ports, out_dir, stem)`；
  fake 写合法 PCAP（3 个零填充帧，`source=fake`）；native 用
  `capture_start.tcl` / `capture_stop.tcl`，受真机验证闸门（新 op `capture`，
  需 `scripts/verify_native.py` 在真机观测到 CaptureStart/Stop/DataSave 并写出
  PCAP 才放行）；
- 抓包只在 start→stop 窗口内，避免端口长期处于抓包态；
- 边界：暂不支持过滤器/指定帧范围/实时解码/按端口多文件策略（当前每端口一个
  文件）；PCAP 是否包含预期报文仍需人工或后续分析 skill 判断，不做自动判定。

验证：`python -m pytest -q` → 33 passed（新增 capture 用例）；orchestrator
43 passed；宽度检查 0 行 >100；fake E2E 的 `stc_stop.capture` 含 `source=fake`、
文件存在且以 PCAP magic 开头。

## 18. P3.7 通用对象模型层（`toolkit/`，2026-11-12）

用户提出「MCP 需要让 AI 可以干 TestCenter 的所有事情」。结论：不追求把 1378 个
命令逐个包成固定工具，而是暴露 TestCenter 自己的对象模型，由离线 API 目录驱动。

- 目录：`output/_dump_catalog.tcl` 离线导出 `stc::help`（无需机箱）→
  `output/api_catalog_raw.txt`（6.59 MB / 162119 行）→ `scripts/build_api_catalog.py`
  解析为 `capabilities/api_catalog.json`（1378 commands / 2033 configTypes /
  23950 writable attrs；2 个解析错误，1271 个旧格式属性无 Type 视为未知标量）。
- 第二个 MCP server：`toolkit/`（包名 `stc-toolkit`，FastMCP "stc-toolkit"），
  初始 12 个工具（后续扩至 16，见 §19–§21）：connect/disconnect/search/describe/create/config/get/delete/apply/
  perform/subscribe/results；复用 `spirent_mcp` 的 TclBridge、CONFIG、MCPError，
  不复制 bridge。
- 安全：目录校验（未知/只读/枚举/大小写）、Tcl 字面量转义（无 raw Tcl 入口）、
  绝对路径限制在 `output/` 下、`output/api_audit.jsonl` 审计、`dry_run` 离线渲染。
- 验证闸门（历史记录；现行 per-op 分组语义见 §34）：原生操作默认 `E_NOT_IMPLEMENTED`；
  `toolkit/scripts/verify_api.py` 在真机跑通闭环后写入
  `output/api_verification.json`（早期为 `ops.api.status=passed`）才解锁。
- 离线验证：`toolkit` 21 个测试通过；stdio 客户端实测 12 工具、search/describe、
  create dry_run、路径拒绝、`ReservePort.Location` 可写属性均正常。
- 边界：目录 ≠ 真机验证；`stc_api_get`/`results` 返回原始 Tcl 字符串；通用层不
  替代编排层；真机能力仍需机箱窗口（P1/P2 验证同样受此限制）。
- 下一步：机箱窗口先跑 `scripts/verify_native.py` 与 `toolkit/scripts/verify_api.py`；
  再把 toolkit 的工具接进 orchestrator（协议仿真/L4-7 类用例改由 toolkit 驱动，
  方法卡标 `feasibility=supported` 时需同时记录 toolkit 验证证据）。

## 19. P3.8 离线增量（2026-11-12）

在无真机窗口的前提下，把不依赖仪表配合的能力补齐：

| 项 | 状态 | 说明 |
|---|---|---|
| thin flow L2 字段 | 完成 | `stc_apply` 每条 flow 支持 `src_mac` / `dst_mac` / `vlan_id`（单层 VLAN）；MAC 接受冒号/短横/点分格式并归一化；fake 忽略 L2，native `apply.tcl` 创建 `ethernet:EthernetII` + `vlans`/`Vlan` |
| 编排层抓包 | 完成 | `TestIntent.capture_ports` → `stc_start(capture_ports=…)` → `stc_stop` 保存 PCAP；`case.md` 增抓包端口/证据字段，`report.md` 附录列抓包文件与包数；需求文本含「抓包」时 intake 自动默认抓全部 RX 端口 |
| toolkit 协议头 | 完成 | 新增 `stc_api_help`（13 工具）：协议头类（`EthernetII`/`Vlan`/`IPv4`）不在 `stc::help list configTypes` 中，只能按类名查帮助；`stc_api_create` 接受 `ethernet:EthernetII` 等前缀类型，跳过目录校验但保留 Tcl 转义/路径沙箱，并要求 parent |
| 方法卡 | 完成 | 新增 `rfc2544.frame_loss_rate`（supported，单点 100% 负载测丢帧率，阈值默认 0）；intake 关键词补「丢包率/丢帧率/frame loss」；课程 15 用例可行性表落到 `skills/net-perf-testcase/references/course-cases.md` |

验证：mcp_dev 35、orchestrator 45、toolkit 24 个测试全绿；改动文件 0 行超过 100 列。
仍受真机窗口限制：`scripts/verify_native.py` 与 `toolkit/scripts/verify_api.py` 未跑通前，
native 操作不可执行（当时统一返回 `E_NOT_IMPLEMENTED`；toolkit 现行 per-op 语义见 §34）。



## 20. P3.9 让 AI 更熟练：官方样例库（2026-11-12）

「AI 会用 TestCenter API」不只是把字典给它，还要让它看到官方脚本怎么调。本机
TestCenter 5.18 自带 422 个 Tcl 脚本（34 个 `SampleScripts`、88 个 HLTAPI 样例、
242 个 HLTAPI 源码），这是最真实的用法语料。新增离线样例库：

| 项 | 状态 | 说明 |
|---|---|---|
| 索引构建 | 完成 | `toolkit/src/stc_toolkit/samples.py` 扫描 `SampleScripts/`、`HltAPI/SampleScripts/hltapi/`、`HltAPI/SourceCode/`，抽取用途、`stc::` 调用统计、proc 名、结果指标（Latency/FrameCount…）和有序调用行；当前索引 243 个脚本、约 180 KB |
| 检索工具 | 完成 | `stc_api_examples(query, limit=5, refresh=False)`（第 14 个工具，离线）；按路径/用途/调用/proc/指标/调用行加权排序，返回真实脚本片段 |
| 缓存与许可 | 完成 | 索引只写 `output/samples_index.json`（gitignore），不提交 Spirent 脚本文本；`refresh=true` 重建 |
| 测试 | 完成 | toolkit 28 个测试（新增样例库构建/检索/缺目录报错/工具返回），mcp_dev 35、orchestrator 46，0 行超过 100 列 |

下一步（让 AI 从「看样例」升级到「照配方」）：配方库（`stc_api_recipe`）、
生命周期 lint（对 dry_run Tcl 检查 create/config/apply/start 顺序）、真机报错
驱动的自修复循环。真机验证闸门不变（历史表述；现行 per-op 语义见 §34）：
`scripts/verify_native.py` 与 `toolkit/scripts/verify_api.py` 跑通前，原生/通用操作不可执行。

## 21. P3.10 让 AI 更熟练：配方库与生命周期 lint（2026-11-13）

样例库解决「见过官方怎么调」，配方库解决「知道该按什么顺序调」，lint 解决
「调用前先自己挑错」。本批全部离线可验证：

| 项 | 状态 | 说明 |
|---|---|---|
| 配方库 | 完成 | `toolkit/recipes/` 4 个手写 JSON 配方：`ip_flow`（IPv4 流量）、`per_port_stats`（逐端口统计）、`capture_filter`（带过滤抓包）、`ospf_router`（OSPFv2 骨架）；含前置条件、参数模板、预期结果、失败提示 |
| 配方工具 | 完成 | `stc_api_recipe(name="", query="")`（第 15 个工具，离线）：按名返回完整配方、按关键词排序返回摘要、空参数列出全部 |
| 生命周期 lint | 完成 | `toolkit/src/stc_toolkit/lint.py` + `stc_api_lint(tcl)`（第 16 个工具）：句柄未创建就使用、apply 前启动、apply 后改配置未再次 apply、create 缺 `-under`；所有写工具 `dry_run` 返回值自动带 `lint` 字段 |
| 测试 | 完成 | toolkit 46 个离线测试（新增配方加载/检索/未知/坏文件、lint 6 条规则、工具面 16、dry_run 带 lint、对象模型工具桩），mcp_dev 43、orchestrator 48，0 行超过 100 列；stdio 实测 16 工具、4 配方、lint 命中 |
| 诚实边界 | 保持 | 配方只是顺序骨架，属性名/取值仍要 `stc_api_help` + `dry_run` 复核；lint 是警告不是结论；真机闸门不变 |

下一步（第 4 层）：真机报错驱动的自修复循环——保留原始错误文本，让 AI 迭代，
成功序列沉淀成新配方；以及把配方接进 orchestrator 方法卡，让「需求→用例→执行」
自动引用配方。

## 22. P3.11 审计与修复（2026-11-13）

用户要求开 subagent 审查「架构是否合理 / 有没有重复造轮子 / 有没有潜在问题」。四路只读审查
（架构、正确性/安全、轮子复用、需求/文档一致性）落在 `output/review/*.md`，本批修复：

| 项 | 状态 | 说明 |
|---|---|---|
| P0 伪造成功（executor 把 tx=0/缺字段判 PASS） | 已修 | `executor._run_frame` 缺 `tx/rx/loss/loss_pct` → `E_STATS_INCOMPLETE`；`tx<=0` → `E_STATS_EMPTY`；新增 2 条回归测试 |
| P0 panic 假释放 | 已修 | `panic.tcl` 真正 `stc::release` 并回传观测到的 TRUE/FALSE；native 仅在观测到释放时清 reservations；新增 4 条 native 回归测试 |
| P1 第二次 `stc_stop` 用缓存 | 已修 | 删除缓存短路，每次真实读 `Generator.State`；未观测到 STOPPED 时状态回到 RUNNING |
| P1 `stc_discover` 泄漏 tclsh | 已修 | 同机箱重连先 `disconnect()` 旧会话；`atexit` 统一收尾 |
| P1 panic 杀 bridge 前丢 pcap | 已修 | `stc_panic` 先停抓包再急停；`_stop_capture` 仅成功后清 `capture_ports` |
| P1 生成器状态未校验 | 已修 | native `start` 要求观测到全部 `RUNNING`，否则 `E_TRAFFIC_STATE` |
| P1 验证脚本弱于闸门 | 已修 | `verify_api.py` 真正 GeneratorStart→读 FrameCount→GeneratorStop；`verify_native.py` 只有 `stopped=confirmed` 才记 passed |
| P2 路径沙箱绕过 | 已修 | toolkit 只检查路径类属性名，拒绝 UNC/反斜杠，解析后必须位于 `output/` 下 |
| P2 双份基础设施 | 部分收敛 | 新增 `core/tcl.py`（统一 Tcl 字面量）、`core/runtime.py`（guard/后端工厂/会话收尾）、`core/models.py`；`native_tcl.py` 拆出 `native_control.py`；`_REQUIRED_TOOLS` 去重 |
| 文件预算 | 已修 | `server.py` 299 行、`native_tcl.py` 265 行（均 ≤300） |
| 文档漂移 | 已修 | 方法卡 5 张（2 supported / 3 partial）、toolkit 16 工具、DSH 3 个连接器（Host 状态可能 refused，以 tools/list 为准）、覆盖计数 9/6/11 已同步到 README/CAPABILITIES/本文件 |
| 轮子复用 | 保持 | 官方 `StcPython` 只支持 Python 2.6–3.6（`_StcIntPython36.pyd` 需 python36.dll），且无超时/信封/进程隔离 → 自写 Tcl bridge 有明确理由；stdlib/jsonschema 不引入 |
| 测试 | 完成 | mcp_dev 43、orchestrator 48、toolkit 46 全绿；0 行超过 100 列 |

已知未修（记录在案）：`rfc2889.address_caching_capacity` 需要三端口 + 设备仿真，当前不可执行；
toolkit 的对象工具只在 stub 桥下测过，没有真机 e2e；三套测试已可用 `scripts/test_all.py`
一键运行（CLI 与 MCP server 的流水线已抽到 `orchestrator/src/stc_orchestrator/pipeline.py`）。

## 23. P3.12 协议头目录（2026-11-13）

`stc::help list configTypes` 的 2033 个类型里没有协议头类（`EthernetII`/`Vlan`/`IPv4`/…），
它们只在运行时通过 `stc::help <Class>` 暴露。离线导出后解析成
`capabilities/header_catalog.json`（30 个类、205 个可写属性）：

| 项 | 结果 |
|---|---|
| 导出方式 | `output/_dump_headers.tcl`（41 个候选类）→ `output/headers_raw.txt` → `scripts/build_header_catalog.py` |
| 成功类 | EthernetII、Vlan、IPv4、IPv6、Tcp、Udp、Sctp、Igmpv2、Arp、Gre、Ppp、PPPoESession、VxLAN、FCoE、FIP、Custom、Ospfv2Hello、Ospfv2RouterLsa、Ldp、Rsvp、Mpls、Dhcpv4、Dhcpv6、6 个 IPv6 扩展头、SrHeader |
| 本机缺失 | Icmpv4、Tcp6、Udp6、BgpV4、Ospfv2LsaUpdate、Ospfv3Hello、IsisLsa、DnsQuery、HttpRequest、RadiusAccessRequest、Pw（`stc_api_help` 可现场确认，目录不伪造） |
| 校验 | `stc_api_create("ethernet:EthernetII", attrs=...)` 按目录校验属性名/枚举；EthernetII 按实际 5.18 API 发送 `srcMac`/`dstMac`，兼容帮助名称 `cSrcMac`/`cDstMac`；枚举值同时接受 `0800` 和 `0800 (Internet IP)`；未知属性 `E_API_UNKNOWN_ATTRIBUTE` |
| 未收录类 | 仍可创建（Tcl 转义 + `parent` 必填），返回 note 说明未做目录校验 |
| 测试 | toolkit 新增 `tests/test_headers.py` 8 例，总数 54 |

边界：协议头目录同样只是语法字典，不代表真机行为；DLL 里的 PDU 元数据无法离线穷举，
新增类可重新跑一次导出脚本。



## §24 P3.12 离线增量：IP 字段与逐端口统计（2026-11-13）

- **thin flows 增加 IPv4 字段**：`src_ip` / `dst_ip` / `ip_ttl`（必须成对出现，TTL 1..255，默认 64）；`apply.tcl` 在 EthernetII 下创建 `ipv4:IPv4`；fake 的 L2 计数不受影响；新增校验与 fake 透传测试。
- **`stc_stats` 增加逐端口计数**：返回 `per_port: [{port, tx_frames, rx_frames}]`。native 侧新增 `AnalyzerPortResults`（`TotalFrameCount`，RX）与 `GeneratorPortResults`（`GeneratorFrameCount`，TX）订阅，`stats.tcl` 把结果句柄按 analyzer/generator 句柄映射回端口位置；fake 侧按流的 tx 端口与 rx 端口生成确定性计数。编排层 `report.md` §5 增加「逐端口计数（最后一次采样）」表，`case.md` 证据字段增加 `per_port`。
- 依据：离线 `stc::help` 确认 `AnalyzerPortResults` 有 142 个只读属性（含 `TotalFrameCount`），`GeneratorPortResults` 有 60 个（含 `GeneratorFrameCount`）；不存在 `PortResults` 类。
- 验证：mcp_dev 103 passed（IP 字段校验/透传、per_port 解析、IPv4 头渲染、自动停止后 apply、嵌套 Tcl 列表）、orchestrator 79 passed（逐端口表 + 配方建议 + L2/L3 intent）、toolkit 81 passed；0 行超 100 列；compileall OK。
- 边界：native 仍受真机验证闸门控制；逐目的（per-destination）统计仍缺；`per_port` 的句柄到端口映射是 best-effort，真机验证时需核对。

## §25 P3.13 复审修复：嵌套 Tcl、自动停止、类型校验、L2/L3 intent（2026-11-13）

- **修复 `core/tcl.py::tcl_value` 嵌套列表**：原实现把内层 list 渲染成 Python repr 字符串，`native_tcl.apply` 的 flow 行（list-of-lists）会让 Tcl `lassign` 解析错；现递归渲染为 `[list [list ...] ...]`，并补单测与 native apply 脚本断言。
- **修复 fake 自动停止后的误报**：`FakeBackend.stop_evidence()` 先 `_refresh` 所有 traffic；`server.stc_apply` 在下发前用 `stop_evidence()` 刷新 RUNNING 视图，避免时间片流量自动停止后仍报 `E_TRAFFIC_RUNNING`。
- **flow 未知字段错误更可诊断**：`E_FLOW_INVALID` 消息现在同时列出非法 key 与允许 key。
- **toolkit 头属性类型校验**：`catalog._normalize` 对 `MACADDR` / `IPV4ADDR` / `INTEGER` 做格式校验（坏 MAC/IP/TTL → `E_API_BAD_VALUE`），减少 dry_run 通过但真机失败的脚本。
- **orchestrator intent 支持 L2/L3**：`TestIntent` 新增 `src_mac` / `dst_mac` / `vlan_id` / `src_ip` / `dst_ip` / `ip_ttl`（MAC 归一化、IP 成对、TTL 1..255），`planner` flow 模板透传，`case.md` 参数表展示，`intake` 解析需求里的 MAC/VLAN/IP/TTL 关键词。
- **subagent 复审产出**：`tests/test_review2_thin.py`（52 例）、`orchestrator/tests/test_review2_pipeline.py`（20 例）、`toolkit/tests/test_review2_toolkit.py`（19 例）；Lead 自写 `toolkit/tests/test_toolkit_e2e.py`（fake 桥端到端 2 例）。
- 验证：mcp_dev 103、orchestrator 79、toolkit 81 全绿；0 行 >100；compileall OK。
## §26 P3.14 复审修复：per_port 口径、报告列、映射与校验（2026-11-13）

- **P0（复审）嵌套 Tcl**：`core/tcl.py::tcl_value` 已递归渲染；新增真实 tclsh 测试
  （`test_tcl_rows_are_parsed_by_real_tclsh`），确认 11 字段行能被 `lassign` 正确解析。
- **P1-1 per_port 口径**：`stc_stats` 增加 `per_port_level="port"`，明确 per_port 是端口级
  `AnalyzerPortResults`/`GeneratorPortResults` 计数，不是流级 rx；报告不再把端口级差值当丢包。
- **P1-2 报告“丢帧”列**：删除该列，改为脚注“端口级计数，不是流级丢包；判定以 §5 流级结果为准”。
- **P1-3 映射失败可观测**：`stats.tcl` 增加 `U	<unmapped>` 行，`stc_stats` 返回
  `per_port_unmapped`；`verify_native.py` 在 unmapped>0 时判失败。
- **P1-4 验证闸门覆盖**：`verify_native.py` 的 flow 增加 IP/TTL，stats 断言
  `per_port` 非空、至少一个端口 rx>0、unmapped=0，并核对抓包文件真实存在；
  `EVIDENCE["stats"]` 文案改为包含 AnalyzerPortResults/GeneratorPortResults 与映射证据。
- **P2**：`stats.tcl` 对 `::mcp_locations`/`::mcp_gens` 加 `info exists` 保护；`native_tcl.stats()`
  显式注入 locations；`apply.tcl` 展开 analyzer/generator 列表后再建映射（避免整串当键）；
  IPv4 头按官方样例建在 `$sb`（StreamBlock）下；报告逐端口表标题带帧长/速率/采样轮次；
  fake E2E 的逐端口断言改为真实行匹配；`case.md` 的配方提示注明需 `stc-toolkit` 连接器。
- **P3**：删除 `report.py` 未用 `Any`；`stats.tcl` 全部行 ≤100 列；`flows.py` 用
  `"src_ip" in raw` 判断显式字段、IPv4 拒绝前导零（保留首尾空格裁剪）；`fake.py` 类型注解、
  端口数值排序、`tx==0` 时 `loss_pct=None` 与 native 一致；`stc_stats` docstring 补 per_port。
- 验证：mcp_dev 104、orchestrator 80、toolkit 81 全绿；0 行 >100；compileall OK。
## §27 P3.15 RFC2544 §26.2 时延两步流程（2026-11-13）

- 方法卡 `orchestrator/catalog/rfc2544.latency.json`：feasibility `partial → supported`，新增
  `execution`（rate_pct 1..100、二分搜索、7 个帧长、60s/次、`latency_samples=20`）。
- `catalog.Execution` 新增 `latency_samples` 字段（0..100 校验）；`TestPlan` 透传；
  `--dry-run` 的 plan summary 会打印“时延采样: 每个帧长 N 次（RFC2544 §26.2）”。
- `executor.py`：每个帧长先做 §26.1 吞吐搜索，得到 `best_rate` 后追加 `latency_samples` 次
  采样（apply→start→wait→stats→stop），把 `latency_avg/min/max_us`、丢包率、stop 确认写入
  `FrameSeries.latency_samples`；采样中 stop 未确认 → 该帧 INCONCLUSIVE；缺时延字段 →
  记录 `E_LATENCY_MISSING` 错误（不伪造）。
- `report.py` §5 新增“时延采样（RFC2544 §26.2，best_rate 下重复发流）”表（帧长/样本/速率/
  平均/最小/最大/丢包率）与口径脚注；`verdict.py` 在 notes 里说明采样次数，时延不参与
  吞吐 PASS/FAIL。
- `intake.py`：`时延/延时/latency` 从 unsupported 能力表移入测试类型关键词
  （`rfc2544.latency`）；unsupported 仍覆盖背靠背/路由协议/L4-7。
- 验证：mcp_dev 104、orchestrator 83、toolkit 81 全绿；0 行 >100；compileall OK。
- 边界：时延阈值必须由需求方给出；RFC 2544 §26.2 建议 120s 测试段/第 60s 打标，本实现默认
  60s/次 × 20 次，短时长只适合 fake/快速验证；native 仍受真机验证闸门控制。

## 28. P3.16 突发调度：B2B 的地基（2026-11-13）

`stc_start` 新增可选参数 `burst_size`（整数 1..10000）：给定后每流只发一个
`burst_size` 帧的突发，而不是按时长发流。

- fake：`FakeScenario.max_burst_frames`（默认 20）模拟设备突发容量；突发模式
  立即结束，`tx_frames = burst_size`、`rx_frames = min(tx, max_burst_frames)`，
  超过容量的部分记为丢帧，供 B2B 二分搜索使用。
- native：`start.tcl` 在 `burst_size` 非空时配置
  `-DurationMode BURSTS -BurstSize <N> -Duration 1`；仍受 `start` 真机验证闸门。
- 契约：`duration_sec` 保留为必填（API 兼容），突发模式下仅作为回执字段。
- 验证：新增 10 个用例（参数校验 6 + fake 突发 2 + native 渲染 2），
  mcp_dev 114 passed；width/compileall 通过。
- 下一步：`rfc2544.back_to_back` 方法卡（在 best_rate 下二分最大无丢包突发）
  与报告中的突发长度结论。

## 29. P3.17 RFC2544 §26.4 背靠背突发（2026-11-13）

| 项 | 状态 | 说明 |
|---|---|---|
| thin 突发调度 | done | `stc_start(..., burst_size=N)`；native 写 GeneratorConfig `-DurationMode BURSTS -BurstSize N`；fake 用 `max_burst_frames=20` 模拟容量 |
| 方法卡 | done | `rfc2544.back_to_back`（§26.4）：速率固定线速，`search_variable=burst`，二分搜索 1..1000 帧的最大无丢包突发 |
| 搜索/执行 | done | `Execution` 增加 `search_variable/burst_min/burst_max`；planner 要求 burst 模式 `rate_min == rate_max`；executor 复用二分框架，丢帧为 0 则提高下界 |
| 报告/判定 | done | 表格列「突发帧数」、结论「最大无丢包突发 N 帧」；B2B 与吞吐结论不混报 |
| 验证 | done | mcp_dev 114 / orchestrator 87 / toolkit 81；fake 演示 `DRY-RUN — rfc2544.back_to_back；64B: 20 帧`（fake 容量），report/case/evidence 均含突发字段 |

边界：真机 B2B 仍受 native 闸门限制（`scripts/verify_native.py`）；fake 的 20 帧只是模拟容量，不能当作 DUT 指标。

## 30. P3.18 RFC2889 转发速率扫描 + B2B 复审修复（2026-11-13）

| 项 | 状态 | 说明 |
|---|---|---|
| RFC2889 FR 扫描 | done | `rfc2889.forwarding_rate` 改为显式负载点扫描（10%..100%），报告「提供负载 + 实测帧速率 + fps」；2 端口近似 4 端口全互联，已在卡上标注 |
| B2B 复审 P0 | done | `start.tcl` 的 BURSTS 配置改为失败即返回 `ERR CONFIG_FAILED` 并回读 `-DurationMode/-BurstSize`；`native.start` 对 burst 接受 RUNNING/STOPPED 并记录独立 `burst` 验证项 |
| B2B 复审 P1 | done | 突发搜索最小步长 1 帧、重复提案去重、失败点之上的通过点不作数（取最低失败点以下的最高通过）、intake 关键字优先级（背靠背先于吞吐）、显式 B2B 速率固定为发流速率、报告改为「测试上限内最大无丢包突发」且证据引用指向最优 trial、case.md 的 M3/M4 改为 `burst_size=N` 语义 |
| 验证脚本 | done | `scripts/verify_native.py` 增加 burst 试次（记录 `burst` 证据），`EVIDENCE` 增加 burst 条目 |
| 验证 | done | thin 115 / orchestrator 90 / toolkit 81 全绿；0 行超 100 列；compileall OK；Tcl 语法检查全 OK |

方法卡：6 张（5 supported：throughput / frame_loss_rate / latency / back_to_back / forwarding_rate；1 partial：address_caching_capacity）。

## 31. P3.19 B2B 复审 P2/P3 清理（2026-11-13）

| 项 | 状态 | 说明 |
|---|---|---|
| 报告口径 | done | B2B §4 改为「突发后等待 + 1 帧分辨率 + 丢包阈值」；B2B 不再打印「单轮时长/端口接收速率 fps」；逐端口快照优先取最优 trial |
| case.md | done | B2B 参数行改为「突发后等待 / 固定速率 / 突发帧数范围 / 搜索分辨率 1 帧」，去掉硬编码「线速突发」；B2B 不再触发 <60s 警告 |
| catalog 校验 | done | burst 模式强制 `search_kind=binary`、禁止 `latency_samples`、必须显式给出 `burst_min/burst_max` |
| 运行时 | done | burst 试次只等待 0.2s+drain（不再 sleep duration）；`E_STATS_BURST_MISMATCH` 增加 `expected/actual` 字段 |
| 安全 | done | `stc_reserve(action=release)` 在流量 RUNNING 时返回 `E_TRAFFIC_RUNNING`（fail closed） |
| fake 模型 | done | burst 超容量时叠加 `loss_pct` 模拟 |
| 验证 | done | thin 116 / orchestrator 94 / toolkit 81 全绿（新增 release 守卫、catalog 校验、min_span 测试）；0 行超 100 列；compileall OK |

仍然只能等真机窗口：`scripts/verify_native.py`（含 burst/capture/per_port）与 `toolkit/scripts/verify_api.py`。

## §32 P3.20 参数语义加固（2026-11-13）

| 项 | 状态 | 说明 |
| --- | --- | --- |
| dst_mac 必答 | done | `parse_requirement` 在缺少目的 MAC 时生成 `dst_mac` 问题（单播 MAC vs 广播）；「广播/泛洪」关键词或 `broadcast` 答案映射为 `ff:ff:ff:ff:ff:ff` 并记录假设；native 示例改为单播 + 60s |
| 假设可审计 | done | `Draft.assumptions` 传入 `build_case`，case.md 新增「假设（未确认，不阻塞执行）」；draft.json/intent.json 随 run 落盘 |
| 报告防过度解读 | done | case.md 对未指定/广播目的 MAC 给出警告；`verdict.notes` 增加「泛洪语义，不能据此判断单播 FDB 转发」 |
| fake 丢包模型 | done | `FakeScenario.loss_above_rate_pct`：超过阈值的 `rate_pct` 流量 rx=0；新增 thin 单元测试 |
| 下降分支测试 | done | 新增 `_LossAboveClient` + `test_bisection_descends_and_finds_the_loss_boundary`，证明二分搜索真的会下降 |
| 验证 | done | thin 117 / orchestrator 97 / toolkit 81 全绿；示例 prepare 的 case.md 只出现一次假设段；fake run 的 report.md 含泛洪语义附注 |

仍然只能等真机窗口：`scripts/verify_native.py`（含 burst/capture/per_port）与
`toolkit/scripts/verify_api.py`。

## 33. P3.21 第二次离线评审：转发速率场景（2026-11-13）

- 方法：让 subagent 在独立工作区（`agent_runs/forwarding-rate-sweep/`）按真实用户口吻跑
  「转发性能」场景，主跑 fake（DRY-RUN）、再跑 native（无真机 → INCONCLUSIVE），自行核对数字、
  映射、诚实性与文档一致性，输出 `07-gaps.md`。
- 结果：13 个问题（G1–G13）。高优先级项已修：fake 逐帧 PASS、sweep 抓包参数、帧长区间展开、
  Oload/FR 口径与显式速率拒绝、方法选择可见、IP 时延按测量语义映射（仅 ping/逐跳拒绝）、native 失败指引、逐端口分帧展示、
  扫描失败最佳值一致、`_parse_macs` 去重、skill 文档口径。
- 已知未修（记录在案）：CLI 无 `--chassis` 快捷参数、用法错误与 INCONCLUSIVE 同为 exit 2；
  case.md 默认假设已按显式 answers 过滤。
- 验证：thin 117 / orchestrator 106 / toolkit 81 全绿；0 行超 100 列；compileall OK。

## P3.22 不拒绝原则与 toolkit 路线（2026-11-13）

用户原则："AI 不应该拒绝用户的请求，假如可能用 API 实现的话。"

落地：把原来的"路由协议/L4-7/安全 → 直接拒绝"改成 **toolkit 路线**：
`intake.TOOLKIT_ROUTES` 识别能力、给出 API 依据（catalog 计数）与检索关键词；
`ask` 输 `toolkit_routes`/`toolkit_steps`，`prepare`/`run` 写
`toolkit-plan.md` 并返回 `route="toolkit"`（MCP 里 `status="TOOLKIT-ROUTE"`），
不再生成无意义的 RFC 用例。真正无 API 对象的 IP ICMP echo / traceroute
仍拒绝，但附替代方案；native 闸门解释为"证据要求"，不是能力拒绝。

验证：thin 117 / orchestrator 106 / toolkit 81 全绿；演示
`prepare --requirement "测一下 OSPF 路由收敛…"` 生成 `toolkit-plan.md`。

## 34. P3.23 设计评审契约修复（2026-11-13）

外部评审 `docs/DESIGN-REVIEW.md`（源自 `D:\大二课程\GPT_WORK\spirent-design-review\DESIGN.md`）
的判断："dump 可以保留，真正的问题是「接口知识」和「可靠执行测试」之间缺少完整契约"。
按 A–E 五块修复：

| 块 | 修复内容 | 验证 |
|---|---|---|
| A | catalog schema 1.1：23950 个可写属性全带 type/description/default（22689 个带 default），保留 values/sequenceable/parents/children/relations；文件 4.89 MB | 重新导出 + toolkit 目录测试 |
| B | `stc_api_perform` 拆 accepted/completed：观测到 COMPLETED 才 ok=true；FAILED/超时/读不到 State → `E_CMD_FAILED` / `E_CMD_TIMEOUT` / `E_CMD_STATE_UNKNOWN` | 3 个新测试 |
| C | 闸门 per-op 分组 `connect/objects/commands/results/traffic/cleanup` + catalog sha256 绑定（`E_UNVERIFIED` / `E_ENV_UNSUPPORTED`）；verify 脚本重写为「必有步骤全过 + 结果非空 + 计数为正 + 观测 RUNNING/STOPPED + cleanup」；results 分页、describe 截断元数据、类型/范围校验 | toolkit 91 个测试 |
| D | case 契约：`case.json` 加 `schema_version`/`intent`/`spec_hash`；`run --case` 校验后直接执行，篡改 → `E_CASE_HASH_MISMATCH`；MCP `stc_orch_run(case=...)` | case/CLI/MCP 新测试 |
| E | toolkit 路线结构化：`toolkit-case.json`（步骤=工具调用 + 断言 A1–A5 + 证据规格）+ 确定性离线 runner（检索/describe/help/examples/recipe），产出 `toolkit-result.json` / `toolkit-report.md`，状态 `TOOLKIT-DRY-RUN` / `INCONCLUSIVE` | 4 个 runner 测试 + 真子进程演示（26 回执，EXIT=0） |

边界：catalog 仍是语法/枚举字典，不等于真机行为；per-op 闸门只是「证据要求」，
真机窗口仍要跑 `scripts/verify_native.py` 与 `toolkit/scripts/verify_api.py`；
toolkit 路线离线只做知识检索与 dry-run，不给 DUT 结论。

验证：thin 117 / orchestrator 115 / toolkit 91（323）全绿；0 行超 100 列；compileall OK。

## 35. P3.24 执行语义收尾：丢包阈值与停后快照（2026-11-13）

设计评审 §2.1 剩余的 executor 语义两条：

| 问题 | 修复 | 验证 |
|---|---|---|
| `loss_frames == 0 and loss_pct <= threshold` 使非零验收阈值失效 | 阈值 >0 时按 `loss_pct <= threshold` 判定；阈值 0（零丢包方法）仍要求 `loss_frames == 0` | `test_explicit_loss_threshold_is_honoured`（1 丢包 + 1% 阈值放行；0 阈值拒绝） |
| 判定用停流前计数，证据只在成功路径保存 | 每轮 `stc_stop` 观测 confirmed 后再读一次最终 `stc_stats` 作为判定证据；停前快照保留到 `TrialEvidence.stats_before_stop`；sweep 分支同序 | `test_final_stats_snapshot_is_read_after_confirmed_stop` |

边界：fake 的停后计数是冻结值（`stopped_at - started_at`），所以这条顺序在离线时也能验证；
native 的真实计数仍要等真机窗口。

验证：thin 117 / orchestrator 117 / toolkit 91（325）全绿；0 行超 100 列；compileall OK。

## 36. P3.25 设计评审 P0/P1/P2 修复（2026-11-13）

第二轮（DESIGN.md 契约评审）的审计报告指出：闸门可能被跳过、`ok:true` 可能与真实完成状态不符、
toolkit 用例不是可直接执行的合同、统计来源在失败时被掩盖。本轮修复：

| 编号 | 问题 | 修复 |
|---|---|---|
| P0-1 | `stc_api_perform` 在空 handle/失败/超时时仍可能 `ok:true` | 空 handle + `wait=true` → `E_CMD_STATE_UNKNOWN`；失败/超时/状态未知 → `E_CMD_FAILED`/`E_CMD_TIMEOUT`/`E_CMD_STATE_UNKNOWN`；`ok:true` 只在 `completion=completed` 或显式 `verified=false` 的 accepted |
| P1-1 | `traffic`/`cleanup` 闸门分组无调用点 | `GeneratorStart/Stop` 等 10 个流量命令额外要求 `traffic`；`stc_api_delete` 要求 `cleanup` |
| P1-2 | verify 只写 `ops[*].status`，部分失败仍可解锁 | 验证文件加顶层 `status`；`load_verified` 非 `passed` 一律返回空集（旧格式也拒绝） |
| P1-3 | `toolkit-case.json` 无 `spec_hash`，`run --case` 拒绝 | 增加 `case_kind=toolkit` + 规范化 `spec_hash` + `validate_toolkit_case`；CLI/MCP `run --case` 自动分派离线 runner |
| P2 | 最终统计失败仍按通过、catalog 哈希绑错文件、每轮重算 4.89MB sha、断言未评估、步骤 id 重复、toolkit 失败无产物 | `stats_source=post_stop/pre_stop_fallback`（fallback → 该帧 INCONCLUSIVE）；catalog 路径来自实际加载目录 + `(path,mtime,size)` 缓存；A1–A5 断言结果写 `assertion_results`；每命中对象独立 receipt id；错误时也写 `result_stub` 产物 |
| P2 | 时延采样先读统计再停流；sweep 先判定后检查停流；零发送顺序 | 统一 stop → confirmed → final stats；sweep 先 stop 校验再判定；`tx_frames=0` 优先报 `E_STATS_EMPTY` |
| P3 | `validate_case` 只查 5 个字段、MCP 返回用例目录、A4 断言漏 connect 组 | 校验全部 `_SPEC_KEYS`；返回 `case.json` 文件路径；A4 文案补齐六组 |

补充收尾（P3.26）：`stc_api_describe` 的 children 支持 `child_offset` 分页（`next_child_offset`
指示下一页）；`_judge_stats` 要求停流后的统计 `generator_state` 为 `STOPPED`，否则记
`E_STATS_STATE` 且不判 PASS。

测试：thin 117 / orchestrator 145 / toolkit 121（383 个用例）；其中本轮新增 48 个契约测试
（toolkit 29 + orchestrator 19）另加 Lead 的 hash/CLI/MCP 回归用例。
`python scripts/test_all.py` 全绿；width/compile 通过。

## 37. P3.27 评审后重构 P0：入口与用例语义（2026-11-13）

依据 `REFACTOR_ADVICE_20261113_2120.md` 的第一阶段（入口与语义），本轮只改运行代码的
入口/语义，不动执行器测量逻辑：

| 项 | 之前 | 现在 |
|---|---|---|
| 真机入口 | `run --requirement ...` 可在运行时重新解析需求并直接起流 | 真机必须 `run --case <prepared case>`；自由文本只允许 `--fake`，否则 `E_CASE_REQUIRED` |
| 用例契约 | `case.json`/`toolkit-case.json` 带 `spec_hash`，`run` 重建后比哈希 | `schema_version=2.0` + `case_kind` + `revision` + `created_at` + intent + 原始需求/回答快照；无哈希 |
| 篡改/过时 | 哈希不符 → `E_CASE_HASH_MISMATCH` | 用快照重建计划并校验参数；参数过时 → `E_CASE_STALE`；旧版用例 → `E_CASE_INVALID` |
| 指标口径 | "最大转发速率"硬映射到 RFC2544 throughput | 先问 `metric`：`throughput`（零丢包搜索）/ `frmol`（给定负载实测）/ `mfr`（RFC2889 多负载峰值）；不默认映射 |
| chassis / 端口解析 | 取第一个 IPv4 当机箱；按端口出现顺序猜方向 | 只有 `机箱/仪表/chassis` 标注的 IPv4 才是机箱；裸端口没方向时问 `port_orientation` |
| 负载 vs 链路速率 | Gbps/Mbps 一律当负载速率 | 仅当上下文是交换机/链路/接口/端口速率/带宽/设备时视为 `link_speed_bps`，不混入 `rate_l2_bps` |
| 工具暴露 | 普通会话可同时看到 thin/toolkit/orchestrator 工具 | 文档与 DSH 适配层明确：普通会话只暴露 orchestrator；thin/toolkit 是内部执行器/开发入口（宿主裁剪，不靠提示词） |

新增 intent 字段（合并进现有 `TestIntent`，不建同义词）：`metric`、`topology`、`direction`、
`link_speed_bps`、`acceptance`（`loss_pct_max` / `throughput_min_pct` / `note`）。
`docs` 同步更新：`AGENTS.md`、根 `README.md`、`orchestrator/README.md`、
`orchestrator/agents/conductor.md`、`dsh-adapter/README.md` §0.1、`CAPABILITIES.md` §8。

边界：本轮没有实现 run/status/stop 的长任务接口，也没有改 verdict 的三层状态（execution/
measurement/acceptance）；这些属于下一阶段 P1/P2。真机验证仍未做，DSH 宿主侧的工具裁剪
需要在现场 profile 上确认。

## 38. P3.28 评审后重构 P1：测量与判定（2026-11-13）

依据 `REFACTOR_ADVICE_20261113_2120.md` 第二阶段（测量与判定），本轮改动：

| 项 | 之前 | 现在 |
|---|---|---|
| 判定模型 | 单一 `PASS/FAIL/INCONCLUSIVE/DRY-RUN` 滚总 | `Verdict` 增加三态：`execution_status`（COMPLETED/FAILED/CANCELLED）、`measurement_status`（VALID/INCONCLUSIVE/DRY_RUN）、`acceptance_status`（PASS/FAIL/NOT_EVALUATED）；`report.md` 头部与 `verdict.json` 同源输出，滚总 `status` 仅作总览 |
| 停止未确认 | 记录错误后继续下一帧长 | 整次运行 `aborted=True` 终止：execution=FAILED、measurement=INCONCLUSIVE，理由写入 notes（避免在状态不可观测的发生器上继续叠加流量） |
| 取消 | 无 | `Executor(cancel_event=…)` 在每轮搜索/扫描的安全边界检查；`RunResult.cancelled` → execution=CANCELLED、acceptance=NOT_EVALUATED |
| 长测试 | 一次 `stc_orch_run` 调用阻塞到结束，可能超 MCP 调用超时 | `stc_orch_run(background=true)` 立即返回 `run_id`；`stc_orch_status(run_id)` 查进度/三态/产物；`stc_orch_stop(run_id)` 置取消标记并等待到安全边界（协作式，不是硬中断） |
| 验收阈值 | 只有方法判据 | `intent.acceptance`（`loss_pct_max` / `throughput_min_pct`）参与 acceptance；现有交付版本未提供阈值时 acceptance=NOT_EVALUATED，有效真机测量照常输出；fake 永远不作 DUT 结论 |
| 参数来源 | case.md 展示值与执行值可能不一致 | case.md/plan/executor 共用 `plan` 字段（时长、帧长、速率范围、轮数），单一来源 |
| 最终复测 | 无 | 搜索得到工作点后按同参数复跑一次（`final_check`）；不一致 → 该帧 INCONCLUSIVE（结果不可复现），报告 §6 增加「最终复测」列 |
| 预热（学习） | 无 | 方法卡可选 `execution.warmup_sec`（0–60s，默认 0）：正式搜索前发一段丢弃流量并确认停流，等待 ARP/路由收敛；预热停流未确认同样终止整次运行 |
| 测试 | 144（orchestrator） | 163（新增 stop 未确认终止整次运行、cancel_event、三态、验收阈值、最终复测、预热、后台 run/status/stop）；三套合计 thin 117 / orchestrator 163 / toolkit 126（406 个用例）全绿 |

边界与未完成：`run/status/stop` 是**进程内最小实现**（`_RUNS` 字典 + `asyncio` 任务，宿主重启
即丢失，不做队列/恢复/checkpoint）；「学习」目前只有预热流量（地址学习容量属于 RFC2889 方法卡，
P2 再做）；真机与 DSH 现场验证仍未做（本机没有真机窗口时只用 fake 验证入口语义）。
