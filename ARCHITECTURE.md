# 架构总览（ARCHITECTURE）

> 给“看架构”的人：一页说明这个项目由哪几层组成、每层边界、依赖方向、验证闸门、
> 入口语义，以及当前真机状态。规范见 `AGENTS.md` / `THIN_V0.md`，路线与决策见
> [GOAL.md](GOAL.md)，能力覆盖见 `CAPABILITIES.md`，评审后的重构建议见
> `REFACTOR_ADVICE_20261113_2120.md`。

## 1. 目标与边界

一个 Spirent TestCenter 5.18 的 AI 测试编排项目，三种使用面：

- **内部 thin 面**：8 个固定工具，覆盖“连仪表 → 预留端口 → 下发流 → 启停 → 读计数 → 急停”。
- **编排面（orchestrator）**：把一句中文需求变成追问、方法卡、可执行用例、搜索/取证、
  三态判定和中文报告；普通会话只暴露这一面。
- **高层与专家执行（toolkit）**：内部三个 HLT 工具执行厂商方法和命名配方；独立专家面提供
  16 个 catalog 工具。选择顺序是 RFC 方法 → 厂商高层 → 明确特殊目录需求。

明确不是：GUI 替代品、原始 Tcl 执行器、报告美化器。仪表事实由 server 提供，判定由编排层做，
表达由报告负责。

## 2. 三层 + 支撑

```mermaid
flowchart TD
    DSH["DSH：普通会话只见六个编排工具"] --> O["orchestrator：完整需求、用例快照、执行、判断与报告"]
    O --> R["优先：RFC 方法卡与现有 executor"]
    O --> H["其次：厂商方法与已安装高层配方"]
    O --> C["仅特殊需求：明确范围的目录计划"]
    R --> T["thin：八个工具"]
    H --> I["toolkit：三个内部 HLT 工具"]
    C --> E["toolkit：十六个目录工具"]
    T --> F["FakeBackend：离线验证"]
    T --> B["共享 TclBridge 与 TestCenter 5.18"]
    I --> B
    E --> B
```

三个执行出口都经 MCP SDK stdio。HLT 和目录 fake 只预览计划；只有 thin 复用 FakeBackend。
设备能力由对应现场证据放行，业务判据与产品阈值始终在 orchestrator。

支撑件：`orchestrator/skills/`（用例/拓扑/报告技能）、`orchestrator/agents/`（角色与交接
协议）、`orchestrator/dsh-adapter/`（DSH 连接器接线）、`docs/DESIGN-REVIEW.md`（知识/执行/
判定边界评审）。

## 3. 各层职责与依赖方向

| 层 | 位置 | 职责 | 禁止 |
|---|---|---|---|
| 8 工具面 | `src/spirent_mcp/` | 连接/预留/下发/启停/计数/急停；错误信封；状态机 | 判定、报告、RFC 算法、raw Tcl |
| 编排层 | `orchestrator/` | 需求解析、方法卡、用例 v2、搜索、取证、三态判定、报告、后台运行 | 绕过工具直连仪表；import `spirent_mcp` 内部 |
| 高层/通用执行 | `toolkit/` | 内部 HLT 生命周期与固定方法；独立 catalog 对象操作 | raw Tcl；未验证的设备操作；判断产品通过 |
| 技能/角色 | `orchestrator/skills|agents/` | 提示资产与交接协议，不含业务代码 | 复制工具实现 |
| 文档 | 根目录 + `docs/` | 契约、能力、路线、评审记录 | 第二套事实来源 |

依赖单向：`orchestrator → (stdio) → thin / toolkit`；`toolkit → bridge/config/errors`；
`server → backends → bridge`；`server → core`。反方向 import 一律禁止。

## 4. 入口语义（重构 P0 后）

- **普通会话**：DSH 只启用 `stc-orchestrator` 连接器（6 个工具：list_methods / ask /
  prepare / run / status / stop）。`spirent-stc` 与 `stc-toolkit` 默认停用，需要专家调试或
  真机复现时临时启用。
- **真机执行只认已准备用例**：`prepare` 生成 case v2（`revision` + 输入快照
  `requirement/answers`）；`run --case` / `stc_orch_run(case=…)` 校验参数漂移
  （`E_CASE_STALE`）。CLI 真机必须传 `--case`。普通 DSH 传完整需求和回答时，
  使用当前授权范围内的 `stc_orch_run` 保存快照并随即执行。
- **指标先问清**：`最大转发速率` 必须澄清是吞吐（throughput）/ 最大提供负载下的转发速率（FRMOL）/
  多负载点峰值（MFR）；`intent` 带 `metric/topology/direction/link_speed_bps/acceptance`。
- **完整需求不丢失**：结构化 requirements、已解析报文条件和执行参数共同决定方法。
  发现完整匹配的已安装高层配方后停止目录查找；未验证高层不自动转为底层写操作。
- **长测试**：`stc_orch_run(background=true)` 返回 `run_id`，用 `status` 查进度、`stop`
  协作式取消（结束当前轮 → stop → 确认 → 释放）；不做队列/恢复/checkpoint。

## 5. 验证闸门（诚实降级的核心）

- **thin native**：每个操作必须先在真机验证，证据写入 `output/native_verification.json`；
  缺失 → `E_NOT_IMPLEMENTED`，并写清缺哪条证据。`scripts/verify_native.py` 一次机箱窗口可解锁。
- **toolkit**：按 `connect / objects / commands / results / traffic / cleanup` 六组独立验证，
  证据写入 `output/api_verification.json`，并绑定 API 目录 sha256；目录变化 →
  `E_ENV_UNSUPPORTED`；旧格式/整体未通过 → 全关（fail closed）。`toolkit/scripts/verify_api.py`
  生成当前现场的证据。HLTAPI 配方通过独立的 `verify_hlt.py` 验证。
- **fake**：RFC 为 `DRY-RUN`，HLT/目录为 `PLAN_PREVIEW / NOT_RUN`，都不判断真实 DUT；
  不可执行的方法卡和未覆盖条件明确返回缺口。

## 6. 历史实施记录（2026-11-13，commit `563f2ea`）

下列是旧工作记录，不是本交付的现场证据。当前集中离线结果和未完成现场项见 handoff 最新章节。

- 测试：thin 117 / orchestrator 163 / toolkit 126，共 **406** 个用例；
  `python scripts/test_all.py` 一键跑三套；行宽 0 超限，`compileall` 通过。
- 编排面：6 张方法卡（RFC2544 吞吐/帧丢失/时延/背靠背，RFC2889 转发速率/地址缓存[partial]）；
  case v2；三态判定（execution / measurement / acceptance）；最终复测；可选预热
  （`execution.warmup_sec`）；后台 run/status/stop。
- 真机：机箱 `10.132.238.189` 曾开放；toolkit 六组闸门**已通过**；thin native 闸门待
  `scripts/verify_native.py`（其示例流参数需先改成不依赖固定 IP 的版本）；lab4 路由测试
  复现做到 TC-01 部分执行，因 P0/P1 重构暂停，待专家模式恢复。
- DSH：普通会话只启用 `stc-orchestrator`；`spirent-stc` / `stc-toolkit` 默认停用。

## 7. 目录速览

```text
src/spirent_mcp/         8 工具面（server.py ≤300 行）、bridge、backends/fake|native、
                         backends/tcl_scripts/*.tcl、core（errors/safety/flows/tcl/models）
orchestrator/src/        编排核心：intent/intake/catalog/planner/executor/verdict/
                         case/report/toolkit_case/pipeline/cli/mcp_server
orchestrator/catalog/    7 张 RFC 方法卡（JSON，含不可执行的 partial 项）
orchestrator/skills/     net-perf-testcase / net-perf-topology / net-perf-report
orchestrator/agents/     角色提示 + README（交接协议）
orchestrator/dsh-adapter/  DSH 接线（MCP 行 + skill 注册 + 普通/专家会话配置）
toolkit/src/stc_toolkit/ 16 工具（tools_meta/tools_object）、catalog、gate、lint、
                         recipes、samples、tclgen/tclparse、runtime
toolkit/recipes/         对象模型参考配方及已安装命名 HLT 配方
capabilities/            api_catalog（1378 命令/2033 类型/23950 属性）、header_catalog（30 类）
scripts/                 build_api_catalog / probe_env / verify_native / verify_api / test_all
tests/、orchestrator/tests/、toolkit/tests/   三套离线测试，当前结果见 handoff
docs/DESIGN-REVIEW.md    设计评审：知识/执行/判定三边界与契约修复记录
REFACTOR_ADVICE_20261113_2120.md  评审后的重构建议（P0/P1/P2）
```

## 8. 怎么读

1. `GOAL.md`（当前目标）→ `AGENTS.md`（工程规范）→ `README.md`（用法）→ `THIN_V0.md`（thin 契约）。
2. `CAPABILITIES.md`（能做什么/不能做什么）→ 本文架构图。
3. `REFACTOR_ADVICE_20261113_2120.md`（为什么这样重构、P0/P1/P2 清单）→
   `VISION.md` §37/§38（落地记录）→ `docs/DESIGN-REVIEW.md`（更早的契约审计）。
4. 离线复现：`python scripts/test_all.py`；环境探测和真机窗口按
   `README.md` 的“Chassis-window runbook”执行。
