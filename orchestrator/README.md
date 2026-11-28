# stc-orchestrator — Spirent TestCenter 测试编排层

普通 DSH 会话使用六个编排工具理解需求、生成用例、执行和取证。执行顺序优先使用可执行 RFC 方法，
其次使用厂商 HLTAPI 配方，明确的特殊需求才使用目录操作。报告由编排器从原始回执生成。

## 1. 快速开始（fake 模式，不需要机箱）

```bat
REM 在发布根目录运行，先按 DSH 安装说明安装三个包

:: 1) 看有哪些方法卡
python -m stc_orchestrator list-tests

:: 2) 只打印计划（不连任何设备）
python -m stc_orchestrator run --intent orchestrator\examples\intent-fake.json --dry-run

:: 3) 真跑（FakeBackend，验证编排链路）
python -m stc_orchestrator run --intent orchestrator\examples\intent-fake.json --fake --out output\runs\demo
```

RFC fake 模式有效执行显示 `DRY-RUN / NOT_EVALUATED`，用于离线验证编排。HLTAPI 和目录
的 fake 模式只预览计划。RFC 原生计数使用现场校准过的逐流和接收口证据。按 DSH 安装说明
运行 `scripts/verify_native.py --directional`。缺少对应验证返回 `E_NOT_IMPLEMENTED`。

### 1.1 从一句需求开始（ask / prepare，不连机箱）

```bat
:: 需求模糊时先出澄清问题（不猜端口、不默认速率）
python -m stc_orchestrator ask --requirement orchestrator\examples\requirement-vague.txt --out output\drafts\demo

:: 把答案写成 JSON 后生成 intent + 用例 + 拓扑 + 计划
python -m stc_orchestrator prepare --requirement orchestrator\examples\requirement-vague.txt --answers orchestrator\examples\answers-example.json --out output\cases\demo

:: 一条命令从需求跑到报告（fake，结论 DRY-RUN）
python -m stc_orchestrator run --requirement orchestrator\examples\requirement-vague.txt --answers orchestrator\examples\answers-example.json --fake --out output\runs\demo
```

- `ask` 输出 `questions.md` + `draft.json`；缺机箱/端口/测试类型/速率、指标口径不明
  （"最大转发速率"要先问是吞吐搜索、给定负载实测还是多负载峰值）、或目的 MAC
  未明（单播还是广播）时集中追问。没有已知匹配方法时执行一次有界发现，返回厂商配方及目录线索。
  特殊目录需求仍需给出明确的高层缺口和可执行计划。
- `prepare` 输出 `intent.json` + `case.md` + `case.json` + `topology.mmd` + `plan.md`；
  `case.md` 对齐课程用例的 9 个字段（用例ID/名称/目的/复杂度/拓扑/平台/前置条件/步骤/预期结果），
  并增加 `parameters` / `pass_criteria` / `evidence_fields` / `feasibility` 四项增量。
- `run` 会在运行目录同时写 `case.md`（先定契约）与 `report.md`（后交证据）。

`case.json` 是起流契约：带 `schema_version` + `case_kind` + `revision` + `intent` +
原始需求或参数快照。CLI 真机运行使用 `run --case`。
生成后参数或需求有变 → 重新 `prepare` 得到 `rev N+1`，不要手改 case.json。
toolkit 路线的 `toolkit-case.json` 同样用 `case_kind="toolkit"` + `revision` + 输入快照。
确认过的用例可以直接交给执行器，不需要重新解析需求：

```bat
python -m stc_orchestrator run --case output\cases\demo --fake --out output\runs\demo
```

`run --case` 会用保存的 intent 重建计划并校验参数与当前方法卡/规则一致；
改过参数或旧版用例 → `E_CASE_STALE`，打印 `rev N` 和输入快照，不会出现
「确认的用例」和「实际执行的用例」不一致。CLI 真机没给 `--case` → `E_CASE_REQUIRED`。

路由协议、固定流量和特殊目录用例也可准备为 `toolkit-case.json`。
已知高层配方和具体目录计划支持真机执行，生成原始回执与 `toolkit-report.md`。
尚缺具体配方或目录计划时，执行一次离线检索提供能力线索。

VLAN 转发与隔离场景可生成单标签及无标签广播/已知单播功能方案。提供机箱、源 MAC、
帧长（含 FCS）、每流帧/秒及持续时间，并通过 `answers.vlan_broadcast_flows`
逐流填写 `flow_id`、`tx_port`、入口 `vlan_id` 和 `receivers`。
单流广播也可保留原始需求，在 `answers.vlan_reply` 逐字提交中文补答。
可解析的补答逐项明确机箱、入口及标签、源 MAC、各观察口的角色和出口标签，以及帧长、速率和时长。
其它措辞或多流场景可使用逐流结构。
入口无标签填 `null`，如果已知入口 PVID 可同时填写 `bridge_vlan_id`。
`receivers` 按观察端口索引，必收口使用 `{"role":"required","vlan_id":null}` 或填实际
出口 VLAN ID，禁收口使用 `{"role":"forbidden"}`，可用 `member_vlan_id` 记录其 VLAN。
已知单播提供不同于源 MAC 的
`dst_mac` 并核实 DUT FDB；混合帧类型逐流填写 `frame_kind`。
隔离证据需要独立的禁收观察口。两口台架可提供接线和源 MAC，必收/禁收角色仍由用例指定。
普通 fake 运行仅生成计划预览。真机执行等待对应的逐流、逐端口及停流清理证据验证。

### 1.2 在 DSH 里直接用（chat-native，无需命令行）

根据 [DSH 安装与验收](dsh-adapter/README.md) 注册普通 profile。
直接在普通聊天提出测试需求。stc-orchestrator 提供六个编排工具。
加载 DSH 适配器后，可在聊天中的「TestCenter 工具回执」查看工具摘要、原始输出和报告路径。
独立专家 profile 可注册 thin 八个工具
和 toolkit 十六个目录工具。编排器在内部子进程加载三项 HLTAPI 工具。

1. `stc_orch_list_methods` 列出 RFC 方法卡和内置高层配方。
2. `stc_orch_ask(requirement)` 负责集中梳理缺失参数与指标口径。
3. 单独查看方案时调用 `stc_orch_prepare(requirement, answers)`。
4. 得到当前测试授权且输入齐全时，使用
   `stc_orch_run(requirement, answers, fake=false, background=true)` 保存快照并执行。
   也可以传准备好的 `case`。离线验证用 `fake=true`。
5. 用 `stc_orch_status(run_id)` 取得运行状态、测量、验收和报告路径。
   中途取消时调用 `stc_orch_stop(run_id)`。观察到发生器停止后释放端口。

### 1.3 完整需求与补答

DSH 把用户明确提出的条件放入同一份 `answers.requirements`，并在 ask、prepare 和 run
之间保留它。该结构记录 `protocols`、`address_family`、`metrics`、`topology`、`constraints`；
端口、地址、负载和验收数值继续使用现有输入字段。自然语言识别只作补充，不能用一个
`test_type` 或 `recipe` 覆盖用户同时提出的其他指标。

例如用户要求 IPv4 吞吐量和工作点时延时，条件可以写为：

```json
{
  "requirements": {
    "protocols": [],
    "address_family": "ipv4",
    "metrics": ["throughput", "latency"],
    "topology": "two_port_unidirectional",
    "constraints": []
  }
}
```

这只是需求条件片段，还需实际机箱、端口、MAC 和 IPv4 地址等执行输入。
不能用仅声明 `address_family` 代替真实报文配置。无法映射到已知字段的明确条件放进
`constraints`，不要删掉条件后运行一个较小的测试。

缺必要输入时集中返回待答字段；未知字段或冲突输入返回输入错误；已知但当前方法无法
完成的条件返回方法缺口并进行一次有界发现。缺口不是反复索要同一参数的理由，也不允许
自动转为底层写操作。能力发现优先给出高层配方与厂商样例，命中语法不等于获得执行能力。
保存的 RFC 和高层用例在重载时同样核对完整需求，旧快照不能绕过这些约束。

只读发现命中完整的已安装高层配方后，运行结果返回 `continuation`，不要求 Agent
重新拼接配方定义。`continuation.arguments` 保留原始需求、已答参数与结构化条件，
并带上匹配的 `recipe=vendor` 和完整定义；仅查找用的 `search_terms` 留在原快照中，
不传给执行配方。`status=needs_input` 时在 `arguments.answers` 上合并补答，
嵌套的 `vendor_params` 也保留未改项；按 `questions` 补齐缺项，保留其余参数。
`status=ready` 时将这些 arguments 直接交给 `stc_orch_run`，或仅需看方案时交给 prepare。
`status=blocked` 则按具体输入冲突或方法缺口处理，不重跑相同查找。
后续调用仍按当前授权明确给出 `fake` 和 `background`，离线发现不会自动升级成真机执行。
现场验证由原执行入口检查，发现成功不代表设备已验证或 DUT 已通过。

## 2. intent JSON（executor 的输入）

```json
{
  "test_type": "rfc2544.throughput",
  "chassis": "10.132.238.189",
  "tx_port": "1/1/1",
  "rx_ports": ["1/1/2"],
  "src_mac": "02:00:00:00:00:01",
  "dst_mac": "02:00:00:00:00:02",
  "frame_sizes": [64, 512, 1518],
  "duration_sec": 10,
  "rate_key": "rate_pct",
  "rate_min": 1,
  "rate_max": 100,
  "loss_threshold_pct": 0
}
```

| 字段 | 必填 | 说明 |
|---|---|---|
| `test_type` | 是 | 方法卡 `method_id` |
| `chassis` | 是 | 机箱 IP / 主机名 |
| `tx_port` / `rx_ports` | 是 | 端口形如 `^\d+/\d+/\d+$`；必须来自 `stc_discover` |
| `frame_sizes` | 否 | 省略则用方法卡默认；64..9216 字节 |
| `duration_sec` | 否 | 单轮时长，(0, 86400] |
| `rate_key` | 否 | `rate_pct` / `rate_fps` / `rate_l2_bps` 三选一，**绝不默认 10%** |
| `dst_mac` | 是（prepare 必答） | 单播目的 MAC；`broadcast`/`ff:ff:ff:ff:ff:ff` 表示泛洪测试（用例与报告会标注「泛洪语义，不代表单播转发」） |
| `rate_min` / `rate_max` | 否 | 显式边界；切换速率单位时必须同时给 |
| `loss_threshold_pct` | 否 | 默认取方法卡（RFC2544 吞吐量为 0） |
| `capture_ports` | 否 | 抓包端口子集（必须属于本用例端口）；给定时 `stc_start` 开抓包、`stc_stop` 保存 PCAP，报告附录列出文件 |
| `metric` | 否 | 指标口径：`throughput` / `frmol` / `mfr` / `frame_loss` / `latency` / `back_to_back`；选 `frmol`/`mfr` 时映射到 `rfc2889.forwarding_rate` |
| `topology` | 否 | `two_port_unidirectional` / `two_port_bidirectional`；不得与 `direction` 冲突 |
| `direction` | 否 | `unidirectional` / `bidirectional` |
| `mfr_step_fps` | MFR 必填 | 每个发送端口的正整数 FPS 步长 |
| `mol_fps` | 否 | 实际可供的每发送端口上限，缺省时从仪表探测 |
| `link_speed_bps` | 否 | 链路速率（如 1e9）；只在用户明确说明链路速时填，**不当作负载速率** |
| `acceptance` | 否 | 产品验收阈值：`loss_pct_max`、`throughput_min_pct` 或时延用例的 `latency_avg_us_max`、`latency_max_us_max`（µs）；只控制产品验收 |
| `burst_repetitions` | 否 | 仅背靠背工程方法，1..100 次独立搜索；缺省沿用方法卡的 1 次。各次重新搜索、学习与复测 |

### 指标口径（MFR/FRMOL/throughput 不是一回事）

| 用户说法 | `metric` | 含义 / 报告口径 |
|---|---|---|
| 零丢包最大速率、吞吐量、RFC2544 throughput | `throughput` | 搜索型：二分找零丢包最高负载，报告搜索区间的 best load |
| 最大提供负载下转发速率、FRMOL | `frmol` | 将最大负载点的仪表计数转换为提供与接收 FPS |
| 最大转发速率、RFC2889 多负载峰值 | `mfr` | 先找零丢包基线，再按 mfr_step_fps 步进至 MOL 并报告实测峰值点 |
| 丢包率 | `frame_loss` | 给定负载下 `loss_pct`，阈值由用户给出 |
| 时延 | `latency` | 零丢包吞吐工作点的仪表全窗聚合时延 |

口径没有确认前不执行真机；`prepare` 会把口径写入 `case.md` 和报告标题。

## 3. 方法卡（catalog）

`orchestrator/catalog/*.json`，来自 RFC 原文 + errata + 公开测试方法，schema 见
`src/stc_orchestrator/catalog.py`。每张卡包含 `feasibility`（supported / partial / missing）、
`procedure_steps`、`pass_criteria`、`search_algorithm`、`provenance`（含 `confidence` 与
`errata_applied`）以及可选的 `execution`（本包扩展：把方法落成可跑的搜索参数）。

当前 7 张；本次源码已通过集中离线验收，真实设备行为仍待现场验证：

| method_id | feasibility | 说明 |
|---|---|---|
| `rfc2544.throughput` | supported | 零丢包最大速率，二分搜索（已应用 Errata 422） |
| `rfc2544.frame_loss_rate` | supported | 显式负载下的单点丢帧率工程测量 |
| `rfc2544.frame_loss_curve` | supported | RFC2544 §26.3 递减负载过程，连续两档有效零丢包结束；部分曲线保留终止原因 |
| `rfc2889.forwarding_rate` | supported | 两端口 FR、FRMOL、MFR 与分向证据 |
| `rfc2889.address_caching_capacity` | partial | 需 3 端口学习 + 老化控制，不可执行 |
| `rfc2544.latency` | supported | 工程测量，先找零丢包吞吐工作点，再读取有目的口收包证据的全窗聚合时延 |
| `rfc2544.back_to_back` | supported | 工程突发容量搜索与复测；可指定独立重复次数并汇总，仍区分收敛与受限工作点 |

新曲线默认依次使用 100%、90% 至 10% 的负载，每轮发流 60 秒、排空 2 秒，后续轮次或帧长开始前恢复 5 秒。L2 单播每个负载点前刷新地址学习并等待学习稳定。连续两档零丢帧即提前结束该帧长，不额外做吞吐量复测。请求更短时长时展示实际条件，不宣称完整 RFC 符合性。固定负载单点仍使用原 `frame_loss_rate`；曲线中发生非零丢包本身不表示方法失败。

背靠背可给 `burst_repetitions=50`。每次重复都是一次完整的独立搜索，不能用单次搜索里的
探测轮数充当重复次数。报告保留全部试验，并列出计划、完成、有效收敛和上界截断次数。
仅有效收敛值进入均值、最小值、最大值及总体标准差；上界仍零丢帧只能证明该工作点，不能
把它当成已找到的最大容量。取消、停止未知、证据不足和预算耗尽均保留实际部分结果。
这补齐了独立重复的工程算法；完整 RFC9004 的吞吐前置、最小帧间隔、接收后等待和实际发送
上限还需另外落实，`duration_sec` 在当前突发模式中只是观察窗。

时延新增逐帧长、逐方向的有效轮数、窗口均值的算术平均、极值及总体标准差，各有效轮等权。
原始样本与逐轮逐方向产品验收保留。它汇总仪表全窗时延，不等于 RFC2544 标记帧 A/B 时间戳测量。

`feasibility != supported` 或 `confidence < 0.8` 的卡不会被执行，`build_plan` 直接拒绝。

## 4. 判定语义

报告同时给出三个正交状态（`verdict.json` 与 `report.md` 头部均有）：

| 维度 | 取值 | 含义 |
|---|---|---|
| `execution_status` | `COMPLETED` / `FAILED` / `CANCELLED` | 执行是否跑完；stop 未确认会 `aborted` 终止整次运行 → `FAILED` |
| `measurement_status` | `VALID` / `INCONCLUSIVE` / `DRY_RUN` | 测量证据是否可用；fake 后端或证据不一致 → `DRY_RUN`/`INCONCLUSIVE` |
| `acceptance_status` | `PASS` / `FAIL` / `NOT_EVALUATED` | 仅在有效真机测量与明确的产品阈值均存在时给 PASS/FAIL |

CLI/报告顶部的 `status` 是滚汇总览：

| status | 含义 | CLI 退出码 |
|---|---|---|
| `PASS` | 有效真机测量满足显式产品阈值 | 0 |
| `COMPLETED` | 测量有效，产品验收为 NOT_EVALUATED | 0 |
| `DRY-RUN` | fake 模式链路验证通过（不是 DUT 结论） | 0 |
| `FAIL` | 有效真机测量未达到显式产品阈值 | 1 |
| `INCONCLUSIVE` | 执行错误 / 取消 / stop=unconfirmed / 能力缺口 | 2 |

判据实现见 `src/stc_orchestrator/verdict.py`；报告口径见
`skills/net-perf-report/references/verdict-table.md`。

执行取证顺序：每轮 `apply → start → 等待 → stop → 最终 stc_stats`；只有 stop 观测为
confirmed 才读最终计数并用它判定，停前快照保留在 `trial.stats_before_stop`。
方法卡 `execution.warmup_sec`（0–60s，默认 0）>0 时，正式搜索前先发一段**丢弃**流量
（同样的 apply/start/stop/确认流程），用于 L2 目的 MAC 学习；学习流停流未确认时终止整次运行。
丢包阈值区分两种方法：阈值 0（RFC2544 零丢包类）要求 `loss_frames == 0`，
阈值 >0（显式验收口径）按 `loss_pct <= 阈值` 判定。
**stop 未确认时不再继续下一帧**：整次运行 `aborted=True`，避免在状态不可观测的发生器上
继续叠加流量；后台收到取消后停止新试验，只有得到停止确认才释放端口。

判定依据是证据里的 `stc_env.backend`，不是 `--fake` 开关：请求 native 但服务端实际是 fake
（或反之）时直接判 `INCONCLUSIVE`，不会把 dry-run 当成结果；连接失败等 setup 错误也会产出
`report.md` + `evidence.json`（带 `E_TCL_ERROR` 原文），而不是只抛异常。

## 5. 测试

```bat
cd orchestrator
python -m pytest -q
```

测试只连 FakeBackend（真实 `python -m spirent_mcp` 子进程），不连机箱。覆盖：
unit（intent/catalog/planner/search/L2-L3 字段）、intake（澄清问题/答案合并/toolkit 路线/MAC-VLAN-IP-时延关键词）、
case（用例版本/输入快照/tampered/stale 拒绝/逐端口与抓包证据/配方建议）、
fake E2E（吞吐/单点/时延采样/stop-unconfirmed/FAIL/抓包与逐端口进报告/丢包阈值与停后快照/
stop 未确认终止整次运行/cancel/三态验收阈值/最终复测不可复现→INCONCLUSIVE）、
CLI 全链路（`ask`、`run --requirement --answers --fake`、`prepare → run --case` 版本快照校验）、
toolkit 路线（结构化用例 + 离线 runner 回执/断言/计划预览）、
复审回归（capture_ports/方法卡/verdict/report 逐端口表）与 MCP 服务面（6 个 `stc_orch_*` 工具的
ask→prepare→run 全链路、case 参数执行、后台 run→status→stop）。

## 6. 目录

```text
orchestrator/
├── pyproject.toml
├── src/stc_orchestrator/   # intake/case/intent/catalog/planner/executor/search/pipeline/verdict/report/cli/mcp_server
├── catalog/                # RFC 方法卡（JSON）
├── skills/                 # 3 个技能：net-perf-testcase / net-perf-topology / net-perf-report
├── agents/                 # 可选的角色提示词与评审参考
├── dsh-adapter/            # DSH 接线层（MCP 配置行 + 聊天回执和技能 bundle）
├── examples/               # intent 示例
└── tests/
```

## 7. 边界

- 本包不提供 raw Tcl、不做 GUI 自动化、不伪造未验证能力。
- 真机仅在实际开放且当前测试已授权时运行；离线使用 fake / dry-run。
  连接与环境检查由编排执行器内部完成，普通 DSH 继续使用六个编排工具。
- 技能目录是给智能体读的提示词资产，不是运行时代码；报告数值必须来自 `evidence.json`。
- 使用 `mcp[cli]>=1.30,<2`，最低支持并验证版本为 1.30.0。

## 通用测试路径

测试需求由 DSH 的同一套编排工具处理。优先选择符合目标的 RFC 模板。
IPv4 BGP 建邻、OSPFv2 建邻和明确固定负载/帧长的流量可使用高层 HLTAPI 配方。
支持按端口的控制和计数、产品阈值、取消、停止验证和释放回执。同一会话可在已建立的 IPv4 BGP/OSPFv2 邻接期间测量工程固定流量或吞吐。
用 `recipe=bgp` 或 `recipe=ospf`，提供对应 `bgp` / `ospf` 参数对象、
`protocol_port` 与 `ports=[发送端口,预期接收端口]`。数据流使用单向、单帧长的
`measurement=traffic` 或 `measurement=throughput`。固定流量给 `rate_pps` 或 `rate_percent`；
吞吐给 `rate_min` 与 `rate_max` 百分比。提供 `frame_size`、`duration_sec`、两端 MAC，
如需 IPv4 数据流另给两端数据地址。只有通过相同组合现场验证的端口和方向才执行。

新增厂商协议可从有界发现取得已安装的配方。用 `recipe=vendor`、完整 `vendor_recipe`、
`vendor_params`、`chassis` 和单个授权端口准备。现场验证绑定配方定义、仪表版本和站点端口；
日常参数须符合该配方约束。
特殊目录操作给出 `recipe=catalog`、`catalog_reason`、`chassis`、`ports`、`steps`、
`result_ids` 和适用的 `starts`、`stop`、`stop_checks`、`stop_targets`、`collect`、`cleanup`。
每个 perform 声明活动影响，句柄参数用本次作用域内的回执引用。只读停止观测覆盖每个活动目标。
原始回执及报告与用例同目录保存。

MFR 的 `mfr_step_fps` 为每发送端口的正整数步长。可提供 `mol_fps` 指明
每端口的已知上限，未提供时探测仪表实际可供负载。报告峰值点的设定负载、
实测提供和转发速率、方向、分辨率和结束原因。背靠背双向需单独仪表验证证据。
二层双向使用各端独立单播 MAC，三层双向要显式填写反向的 `reverse_src_mac`、
`reverse_dst_mac`。发出的学习帧作为独立回执，DUT FDB 老化仍需要现场核对。
早于 RFC schema 2.2 的用例请重新 prepare。

[DSH 安装及现场验收](dsh-adapter/README.md)


## DHCPv4 地址获取与释放

普通入口可准备 `recipe="dhcpv4"`。当前方法模拟一个授权端口上的单个客户端组，
允许多个会话，连接外部 DUT 的 DHCPv4 服务；不将服务器端地址池、续租或中继测试缩成同一用例。

```json
{
  "recipe": "dhcpv4",
  "chassis": "192.0.2.10",
  "ports": ["1/1/1"],
  "mac_addr": "02:00:00:00:00:01",
  "num_sessions": 20,
  "request_rate": 100,
  "release_rate": 100,
  "bind_timeout_sec": 60,
  "release_timeout_sec": 20,
  "acceptance": {"min_bound_sessions": 20}
}
```

需求可写“测试 20 个 DHCPv4 客户端获取地址并释放”。输入上述 answers 后生成完整用例。
使用同一 HLT 会话配置 DHCP 端口和组，发起获取，保存截止窗口的实际获取数量，再请求释放、
观察当前会话全部空闲并释放仪表端口。零或部分获取与缺失回执分开表达；产品门槛可以省略，
此时只报告测量值。fake 仅预览计划，真实执行须先有独立 DHCPv4 现场证据。

配置固定使用未打 VLAN 的 DHCPoE、MAC 每会话加一、retry_count=4、outstanding_session_count=1000、
broadcast_bit_flag=1。请求/释放速率的 1..10000 方法范围来自已有原生目录，HLT 映射须现场确认。
绑定窗口缺省 60 秒，释放等待缺省 20 秒；用例展示实际值。当前释放结论只针对仪表客户端状态，
不等于验证 DUT 已把地址放回服务器地址池。

## 厂商 RFC2544 吞吐序列

默认吞吐需求继续使用现有 RFC 方法卡。明确选择厂商 runner，或需要其试次矩阵和搜索参数时，
使用 `recipe="vendor_rfc2544_throughput"`。它调用固定的 TestCenter 吞吐方法命令和序列，
复用现有 HLT 端口会话、停止流程及报告；当前范围为两端口单向、显式静态 MAC 的流量。

```json
{
  "recipe": "vendor_rfc2544_throughput",
  "chassis": "192.0.2.10",
  "ports": ["1/1/1", "1/1/2"],
  "src_mac": "02:00:00:00:00:01",
  "dst_mac": "02:00:00:00:00:02",
  "frame_sizes": [64, 512, 1518],
  "duration_sec": 60,
  "rate_min": 1,
  "rate_max": 100,
  "search_mode": "BINARY",
  "rate_initial": 100,
  "num_trials": 2,
  "resolution_pct": 1,
  "benchmark_timeout_sec": 10800,
  "min_throughput_pct": 95
}
```

`duration_sec` 是每次搜索迭代的发流时间，`benchmark_timeout_sec` 是整个序列的等待上限。
支持 `BINARY`、`STEP`、`COMBO`，只接受对应模式实际使用的参数。负载单位为百分比线速，
方法的丢帧容限固定为零。逐迭代启用厂商 L2 学习，实际学习行为与计数隔离需现场验证。
产品阈值可省略；给定 `min_throughput_pct` 时按全部帧长和试次的最低有效吞吐值验收。

运行必须观察本次序列活动和结束，暂停会中止；取消后先停止序列且保持原 TestState，
再观察所有当前发生器停止，最后释放端口。结果只取本次专用目录的新结果文件。
保存原始列名和行，并按现场确认的列名、试次编号、单位与接收口口径解释。
缺行、重复行、错误单位或无效计数保留证据并给出不确定结论。
厂商序列成功状态与产品合格分别表达；fake 只预览。

## IPv6 数据流

基础 IPv6 固定流量使用现有 HLT 配方；IPv6 throughput 使用上述厂商吞吐序列。
显式负载点的 IPv6 丢帧率与工程时延使用下方厂商负载矩阵，各方法独立现场校准。
当前为两个端口、单向、静态单播 MAC 和固定源/目的 IPv6 地址，Ethernet II 无 VLAN。
需要路由或邻居发现时应单独明确依赖，不能把静态报文发送称为协议仿真完成。

```json
{
  "recipe": "traffic",
  "requirements": {
    "address_family": "ipv6",
    "metrics": ["traffic"],
    "topology": "two_port_unidirectional"
  },
  "chassis": "192.0.2.10",
  "ports": ["1/1/1", "1/1/2"],
  "src_mac": "02:00:00:00:00:01",
  "dst_mac": "02:00:00:00:00:02",
  "src_ip": "2001:db8:1::1",
  "dst_ip": "2001:db8:1::2",
  "frame_size": 128,
  "rate_pps": 1000,
  "duration_sec": 10,
  "max_loss_pct": 0
}
```

吞吐用例保留地址，改用厂商吞吐配方及其搜索边界、帧长矩阵和试次参数，去掉固定 PPS。
发流前读取实际 IPv6 头、地址和固定帧长；固定流停后还核对接收帧长。
仪表若自动改变短帧长度或无法提供相应证据，不得按原请求帧长出合格结论。
零接收时记录帧长未观测；一致的发送/接收计数仍可报告 100% 丢帧并评价明确的丢帧门槛。
IPv6 使用独立现场 profile，IPv4 校准不能放行它。VLAN、L4、DSCP、扩展头、双向和协议组合
尚未纳入此 IPv6 配方，明确返回缺口，不丢弃这些条件后继续运行。

## 厂商负载矩阵

`vendor_rfc2544_frame_loss` 和 `vendor_rfc2544_latency` 面向显式负载点的工程测量。
已有 RFC 模板能完整满足需求时仍优先用模板；这两条路径用于明确选择厂商方法，或当前模板
不能覆盖的自定义矩阵、基础 IPv6 报文需求。固定负载时延不等于吞吐工作点时延，
也不声称实现 RFC2544 §26.2 的 60 秒标记帧 A/B 时戳。

```json
{
  "recipe": "vendor_rfc2544_latency",
  "chassis": "192.0.2.10",
  "ports": ["1/1/1", "1/1/2"],
  "src_mac": "02:00:00:00:00:01",
  "dst_mac": "02:00:00:00:00:02",
  "frame_sizes": [128, 512],
  "load_points_pct": [20, 70],
  "duration_sec": 10,
  "num_trials": 2,
  "latency_type": "LILO",
  "acceptance": {"latency_avg_us_max": 50, "latency_max_us_max": 100}
}
```

丢帧率矩阵改用 `vendor_rfc2544_frame_loss`，去掉 `latency_type` 与时延门槛；
需要产品验收时设置 `acceptance.loss_pct_max`，不设门槛就只报告测量值。
每个帧长、负载和试次都须有对应结果，未完整执行的矩阵不能写成完成。
负载以线速百分比显式指定，报告分别保留配置值与实际提供负载。

FrameLoss 不因出现两点零丢包而提前结束自定义完整矩阵；原生 RFC 丢帧曲线仍按其方法结束。
一致的正 TX、零 RX 是有效的 100% 丢帧测量。Latency 的时延结果需要正 RX，现场单位归一为 µs，
并保存 `FIFO/FILO/LIFO/LILO` 口径；产品时延门槛逐点检查，不能只看所有点的平均数。
丢帧、时延、吞吐的现场证据分别验证，任一方法的通过记录都不会自动放行其他方法。

## 三端口地址缓存容量

地址缓存容量需求使用固定 `vendor_rfc2889_address_caching_capacity` 高层方法。
三个端口位于同一无标签广播域，分别指定测试口、学习口和监测口；普通入口不会尝试用
thin 的单一流量模板代替地址批量学习和泛洪观察。

```json
{
  "recipe": "vendor_rfc2889_address_caching_capacity",
  "chassis": "192.0.2.10",
  "test_port": "1/1/1",
  "learning_port": "1/1/2",
  "monitor_port": "1/1/3",
  "aging_time_sec": 300,
  "learning_rate_fps": 1000,
  "min_addresses": 100,
  "initial_addresses": 2000,
  "max_addresses": 4096,
  "resolution_addresses": 1,
  "frame_size": 64,
  "num_trials": 2,
  "acceptance": {"address_capacity_min": 2048}
}
```

`aging_time_sec` 必须是 DUT 实际 MAC 表老化时间；用它安排试验等待，不会修改 DUT 配置。
学习速率单位为 fps，需在表项老化前学完候选地址集合。可用 `benchmark_timeout_sec`
设置整个序列的等待上限；这与单次学习速率、产品门槛分别表达。

测试设备与学习设备使用用例中展示的固定本地管理 MAC `02:00:00:00:00:01` 和
`02:00:00:00:00:02`；变化地址由厂商向导生成。独立验证流负载、自定义 MAC、VLAN、
其他协议或多广播域不在此配方范围，不会忽略这些条件后执行。

现场结果合同可以是厂商最终容量摘要，或实际提供的逐迭代验证计数。
已校准的最终摘要可报告厂商测得容量与配置分辨率，无需在编排器重做厂商二分搜索；
达到用户设置的搜索上限时须标明截断。逐迭代结果保留通过下界和实际失败上界，
不把 `容量 + 分辨率` 冒充已经观测的失败点。产品门槛没有充分证据时保持未评价，
已有的有效测量值仍保留。

## 地址学习速率

`vendor_rfc2889_address_learning_rate` 复用测试、学习、监测三端口，固定每轮地址数量，
改变学习帧率。它与缓存容量的“固定学习速率、改变地址数量”是两个方法。
以下输入合同已通过本批集中离线验收，现场使用前须完成对应方法的验证。

```json
{
  "recipe": "vendor_rfc2889_address_learning_rate",
  "chassis": "192.0.2.10",
  "test_port": "1/1/1",
  "learning_port": "1/1/2",
  "monitor_port": "1/1/3",
  "aging_time_sec": 300,
  "mac_addr_count": 2000,
  "min_learning_rate_fps": 100,
  "initial_learning_rate_fps": 1000,
  "max_learning_rate_fps": 10000,
  "learning_rate_resolution_fps": 2,
  "frame_size": 64,
  "num_trials": 1,
  "acceptance": {"learning_rate_fps_min": 5000}
}
```

`mac_addr_count` 是固定的待学习地址数，宜不超过已测得的缓存容量。
学习速率单位为仪表学习帧 fps，未经证实不能直接解释成每秒新增地址数。
`aging_time_sec` 使用 DUT 实际值，不修改 DUT；学习与验证是否在老化前完成须由实际序列和结果说明。
厂商最终摘要可作为独立测量合同，不要求它暴露全部内部搜索轨迹；达到指定上限与测得最大能力分别报告。
产品门槛由编排器评价，没有门槛就保留测量值。
若结果只表达厂商搜索的配置档位，不能据此评价实际 fps 门槛；失败点缺少老化前完成验证的
时序证据时，也不能据此判产品 FAIL。明确要求“每秒新增地址数”的需求会保留口径缺口。

## 多端口全互联转发

`vendor_rfc2889_forwarding` 面向三口及以上、同机箱、同速全双工、无标签广播域的全互联流量。
它测量明确负载点的工程 FR 曲线，并报告这些点中的峰值；现有两端口 RFC 方法仍优先。
以下输入合同已通过本批集中离线验收，不能作为现场已通过的示例。

```json
{
  "recipe": "vendor_rfc2889_forwarding",
  "chassis": "192.0.2.10",
  "ports": ["1/1/1", "1/1/2", "1/1/3"],
  "load_points_pct": [10, 50, 90],
  "frame_sizes": [64, 1518],
  "duration_sec": 30,
  "num_trials": 1,
  "acceptance": {"aggregate_sample_peak_fps_min": 10000}
}
```

负载百分比应用于每个发送端口。每口一个仪表设备，固定本地管理 MAC 在用例中展示，
也可用 `port_macs` 指定本配方支持的逐端口地址；固定 burst size 为1。
方法默认帧长为64、128、256、512、1024、1280、1518字节，窗口30秒、一次试验，均在方案中展示。

`aggregate_sample_peak_fps_min` 检查每个帧长、每次试验中所有端口合计 FR 的样本峰值，
所有这些峰值都须达到门槛；它不是每口门槛，也不是低负载点必须达到的速率。
可选 `acceptance.loss_pct_max` 则检查所有已测点中最差的丢帧率。
实际提供负载与配置意图负载分别保留，DUT 流控导致的较低提供负载仍是有意义的测量。

正常报告允许使用独立校准的厂商聚合结果，不捏造逐路径结果。
完整 RFC2889 §5.1 的轮转/均衡，以及 §5.6 MFR 的匹配吞吐前置点、实际 MOL 和 FPS 步进，
不能由这条工程曲线替代。明确请求这些未覆盖合同的用例必须保留缺口。

### VLAN 转发和隔离的合成观测回放

在 DSH 中，要求对已保存的 VLAN 用例回放合成观测。编排入口
`stc_orch_run` 接收 `case`、`fake=true` 和 `synthetic_evidence`。有原始 JSON 时，将全文
逐字传为字符串，由工具检查重复键。已有结构化观测可传对象。
命令行使用 `stc-orchestrator replay-vlan-evidence --case <用例目录> --evidence <JSON>`，
可用 `--out` 指定产物目录。两种入口都生成 `vlan-replay.json` 和 `vlan-replay.md`。

观测对象需包含 `schema_version: "1.0"`、`source: "synthetic"`、用例的
`case_id` 与整数 `revision`、非空 `run_id`，以及按计划 `flow_id` 索引的 `flows` 对象。
每条流填写 `run_id`、`window_id`、`flow_id`、`generator_state: "STOPPED"`，
以及 `tx` 对象和按端口索引的 `rx` 对象。

- `tx` 和每条 `rx` 重复填写所属 `run_id`、`window_id`、`flow_id` 以及计划中的
  `tx_port`、入口 `vlan_id`、`src_mac`、`dst_mac`。无标签记为 JSON `null`。
- `tx.frames` 填写该窗口内的实际模拟发送帧数。每个 `rx` 填写对应 `rx_port`、
  `complete_window: true`，以及跨所有出口标签状态的该流 `matched_frames`。
  无匹配帧的端口也需填写整数 0。
- 必收口还填写 `egress_vlan_id`，值为计划的出口 VLAN 或 `null`，以及
  `expected_vlan_frames`，即具有该出口标签状态的匹配帧数。

有完整观测时，每个必收口的正确标签帧数和全部匹配帧数都须等于 TX，每个禁收口的
匹配帧数须为零。缺失观测、窗口不完整或计数矛盾时，合成结果为 `INCONCLUSIVE`。
等量漏帧与重复帧可使聚合总数相等，确认逐帧完整性需要逐帧标识。
所有回放结果的测量状态为 `NOT_MEASURED`，产品验收为 `NOT_EVALUATED`。
