# Spirent AI 测试架构评审与改造建议

日期：2026-11-13。评审对象：mcp_dev，源 HEAD `8a993bda0b727349f19c73161c8d44ee8b1368ee`，复制时源工作区干净。
本次交付是设计评审，不是已实现的新系统；未连接机箱、未运行真机验证脚本。

## 1. 结论

保留“少量通用操作 + API 目录”方向。dump 本身不是设计缺陷：它适合作为本机版本的可追溯接口资料，不适合直接当作完整执行契约，更不能整包塞进模型上下文。

真正需要改的是三个边界：

1. **知识与工具分开**：API 文档、对象关系、样例按需读取；工具负责稳定的操作协议，不为 1378 个命令各造工具。
2. **生成与执行分开**：AI 负责理解需求、选测量方法、组合步骤；确定性执行器负责等待、计数、超时、清理、事件记录。新场景可以生成步骤，不必先人工新增一张方法卡才能使用。
3. **能力、执行状态与测试结论分开**：API 查得到，不等于许可证允许，也不等于整个场景验证过；命令成功，不等于被测设备通过。

目标链路：需求 → 结构化用例 → 按需检索 API/样例 → 可审查执行产物 → 校验 → 执行/采集 → 确定性判定 → 有证据的报告。

## 2. 已确认的问题

以下路径相对 `snapshot/`；行号对应本次复制的代码。

| 优先级 | 证据 | 对目标的影响 | 建议 |
|---|---|---|---|
| P0 | `toolkit/src/stc_toolkit/tools_object.py:158`，perform 遇 FAILED/ABORTED/CANCELLED、等待超时或状态读取失败后仍可能返回 ok=true | 调用回执与完成状态混在一起，AI 容易继续采集或误报 | 分开 accepted/completion；明确 failed/timed_out/unknown，错误不能包装成完成 |
| P0 | `toolkit/src/stc_toolkit/gate.py:29` 只读 ops 中的 passed；`tools_meta.py:31` 用同一个 api 标记描述任意条目 executable | 基础发流通过会开放所有命令；换版本/机箱后也没有足够匹配信息 | 分开传输验证、schema 来源、场景验证和当前环境条件；不把一个 smoke test 宣称为全 API 验证 |
| P1 | `orchestrator/src/stc_orchestrator/mcp_server.py:195`，通用需求返回 TOOLKIT-ROUTE | 已识别需求，但尚未自动生成并执行可判定的通用测试 | 让 toolkit 路线也产出执行步骤，接入同一 runner、事件和报告格式 |
| P1 | `scripts/build_api_catalog.py:129` 输出 compact 时丢掉属性说明/default/relations 等已解析信息 | 属性存在，却不知道使用语义、关联关系与默认行为 | 原始 help 完整留存；详情保留语义；仅搜索摘要做压缩 |
| P1 | `toolkit/src/stc_toolkit/catalog.py:120` 校验有限；`tools_object.py:94` config 可不传 object_type | 通用入口可绕过目录校验；数字范围、对象关系与真实 handle 类型不完整 | 由运行时维护 handle→类型/归属；已知约束强校验，未知约束明确标记 |
| P1 | `toolkit/src/stc_toolkit/runtime.py:24` 一个全局 BACKEND；thin 另有 session 表 | 两个工具面不共享会话、资源所有权、对象句柄 | 迁移到唯一执行所有者；兼容工具调用同一会话内核，不直接共享裸 handle |
| P1 | `src/spirent_mcp/bridge/tcl_bridge.py:115` 死进程可重启，超时 kill 且标 retryable=true | Tcl 会话重建不代表仪表状态恢复，原句柄和副作用可能未知 | 会话 generation 失效，进入 recovery_required；禁止盲目重放 create/start |
| P2 | `toolkit/src/stc_toolkit/catalog.py:215` 子串检索；describe 限制 children 为前60条；`tools_object.py:223` results 截到最多200条且无游标 | 漏检和结果截断不易发现，大场景证据不完整 | 排序检索、属性分节、total/truncated/cursor、稳定快照分页 |

不是全部推倒：固定 Tcl 模板与转义、显式速率、STOPPED 才确认停流、fake 不宣称真机 PASS、已有 bridge 和三套离线测试都值得保留。

目录实测：1378 commands、2033 config types、23950 可写属性；1271 个属性 type 为空；2 个条目有 error。紧凑目录 2,670,670 字节。这是本次快照的统计，不是产品完整能力保证。

### 2.1 交叉复核补充：优先修复的闭环问题

- `toolkit/scripts/verify_api.py:99` 获取 generator 为空时，没有异常就被记录为成功；后续启流、计数和停止因条件不满足而跳过，`:128` 仍可能因 errors 为空写 passed。这是静态路径推导，未在设备上复现。验证脚本应校验必需步骤集合、非空结果、正计数与实际停止状态。
- `orchestrator/src/stc_orchestrator/mcp_server.py:166` 与 `:205` 分别重新解析需求，prepare 产物没有作为 run 的输入。改成 prepare 返回不可变 spec_id/version/hash，submit 消费该产物；变更生成新版本。第一步就应保证“审阅的是实际执行的内容”。
- `orchestrator/src/stc_orchestrator/verdict.py:201` 以后只要存在 best_rate 且停流确认，就返回 PASS。这能说明找到一个工作点，不能自动说明满足用户的性能目标。明确区分搜索测量成功与用户断言达标。
- `orchestrator/src/stc_orchestrator/executor.py:340` 同时要求 loss_frames==0 和 loss_pct<=threshold，非零丢包阈值不会按用户直觉生效。零丢包方法与允许损失的验收测试应显式区分。
- 同文件 `:245` 在 stop 前读取 stats；失败轮只有执行完全成功后才保存 TrialEvidence（`:265`）。应保存每一步回执，并按方法规定确认测量结束、统计稳定，再读取最终快照；不能机械认为任何 stop 后的数字都天然正确。

因此 P0 应同时包括：修复验证脚本漏检、prepare/run 绑定、失败步骤证据保存和判定语义。完整异步 runner 可以渐进实现，不能等待大改完成才修这些问题。

## 3. 推荐结构

```mermaid
flowchart TD
    U[用户需求与实验环境] --> A[AI 编写用例与执行产物]
    K[版本化 API 详情 / 官方样例 / 已验证配方] -->|按需检索| A
    A --> V[参数 / 关系 / 前置条件校验]
    V --> R[单一 Runner：执行与观测]
    R --> B[复用 Tcl bridge 与固定模板]
    B --> S[Spirent TestCenter]
    R --> E[原始事件 / 指标 / 清理证据]
    E --> J[确定性判定器]
    J --> P[AI 解释并生成报告]
```

这些是职责划分，不要求各建一层 service/manager，也不要求拆成微服务。第一版仍可运行在本机 Python 进程和持久 Tcl 进程中。

### 3.1 一份知识资料，三个读取深度

- **摘要索引**：名称、类别、协议域、简短描述、证据等级。搜索只返回少量候选与可读取引用。
- **详细条目**：类型/枚举/默认值/属性说明/父子和关系/单位与约束的来源，附原始 help 定位。不存在的约束填 unknown，不能由 AI 猜成确定事实。
- **用法证据**：官方样例片段、已验证配方、环境指纹和验证记录。配方只是一种复用方式，不是能力白名单。

采集元数据至少含 product_version、API 包标识、dump 哈希、采集器版本和时间。每次执行绑定 catalog_id；本机版本改变时旧目录不能默默继续当作当前 schema。

完整 dump 可以存文件，索引先用 JSON 或 SQLite FTS 即可。先做精确名称、关键词和中英文别名映射，再评估向量检索是否真能提升召回；不先建设向量数据库。在线 help 只对缺失/存疑条目按需补全并缓存，返回来源差异，不能静默修改已编译的运行产物。

目录仅描述已收录范围。未收录不自动等于 API 不存在；允许查本机 help/样例补充。已知不存在、许可证缺失、环境不支持则如实说明，不能承诺“所有用户请求都能实现”。

### 3.2 控制工具与知识读取

第一阶段保留现有工具名，先改变内部契约与语义，不为了整数目标重写成“恰好 8 个”。目标前台可收敛为以下职责，名称仅为建议：

| 工具/入口 | 作用 |
|---|---|
| stc_context | 本机版本、后端、资源范围与环境状态；默认只读本地，硬件探测必须显式 |
| stc_search | 跨对象、命令、样例、配方检索，摘要 + 分页 |
| stc_describe | 指定条目和章节，返回完整详情的可分页视图 |
| stc_validate | 对执行产物做静态检查，返回错误/未知约束/预计影响；不宣称验证了硬件 |
| stc_submit | 绑定 session、资源、执行产物哈希，返回 run_id；异步运行 |
| stc_status | 执行状态、最后事件、恢复要求 |
| stc_cancel | 请求取消，等待并记录实际停流结果；不能把请求已受理当作已停止 |
| stc_artifacts | 分页读取事件、指标和报告引用 |

会话创建/关闭可以是明确动作或独立工具，按真实使用复杂度拆分。底层 create/config/get/delete/perform 等保留为统一执行器可调用的原语；调试入口若对 AI 开放，也必须走同一资源、校验和审计路径。

MCP tools/list 分页解决协议枚举，并不保证客户端只把相关工具放入上下文。Resources 可承载文档，是否自动提供给模型由 Host 决定；因此保留 search/describe 工具作为可移植入口，不依赖特定客户端的延迟加载行为。

### 3.3 AI 生成什么

一个用例至少包含：目标、拓扑与角色、资源绑定、输入与单位、准备条件、测量窗口、指标定义、断言、清理步骤、方法来源及偏离项。

执行产物单独保存：具体 API 对象与属性、符号引用、步骤依赖、等待条件、超时、采样方式和收尾动作。case.md 从同一份结构化数据生成，避免文字用例与实际脚本相互漂移。

**第一版用结构化操作列表，复用现有搜索/扫描执行代码。** 支持 create/config/apply/perform/read/wait，以及有限次数的 sweep/repeat。步骤用逻辑引用，不让模型猜 native handle。不做任意表达式语言，不试图重新实现 Python；复杂算法先作为受测的 Python 方法模块接入。

如果后续确实需要 AI 自由写 Python，可新增隔离 worker + 受控 SDK 的路径，仍由同一个执行内核取得设备权限、记录事件和管理资源。AST 检查/隐藏内置函数不是真正的安全边界；实现进程级隔离和权限边界之前，不开放任意代码执行工具。当前阶段无需 raw Tcl 逃生口。

### 3.4 可靠执行需要的最小状态

- 唯一会话所有者，资源键包含 chassis + slot + port；单次会话内修改串行化。
- 每个 handle 绑定 session_id/generation/type/owner。进程重建后旧代句柄拒绝使用。
- 操作 journal 记录请求、已发送、回执、观测状态和状态未知；提交的 request_id 用于去重，但不能因此宣称仪表端具备 exactly-once。
- 超时后先观察/对账，再决定重试。只读可按策略重试；create/start/故障注入不能盲重放。
- runner 独立于模型下一轮响应完成等待和收尾；长测试 submit→status，不占用一次聊天工具调用等待数分钟。
- 正常结束和失败都执行清理；清理必须区分 stop_requested、stop_confirmed、release_confirmed。仪表状态不明时保留资源并报告恢复要求。
- 初期用本地单 worker + SQLite journal 或等价可靠存储，不引入分布式队列。多个进程/客户端访问同一机箱时必须有跨进程资源所有权，不能只靠各自内存字典。

取消并不保证堵塞的 Tcl 调用能立刻被中断。优先使用仪表支持的限时发流和 stop 路径；应急恢复能力单独验证，桥死后未观测停止就标 unknown，不宣称“独立急停已保证成功”。

### 3.5 验证能力采用多维度记录

不要用一个 executable 布尔值概括全部能力，也不要要求手工给每条 API 建通过章。

- schema：本机帮助已发现 / 来源缺失 / 部分约束未知。
- transport：create/config/read/perform 等基本调用链通过了哪些检查。
- environment：当前软件、固件、板卡、许可证和端口是否满足本次需求。
- recipe：特定测量流程在特定环境与参数范围是否被验证。
- execution policy：本次操作是否在用户授权资源与测试范围内。

既有授权覆盖的低风险试验可用于验证新组合；未验证的高影响操作应受环境策略约束。API 实现、实验性运行与正式方法验证不能混为一谈。错误使用 E_UNVERIFIED/E_ENV_UNSUPPORTED/E_SCHEMA_UNKNOWN 等具体含义，避免全部叫 E_NOT_IMPLEMENTED。

### 3.6 测量与判定

独立保存 execution_status、measurement_validity、verdict、cleanup_status。一个成功执行的测量在没有验收阈值时可以返回测量值与 NOT_EVALUATED；缺失必要证据则 INCONCLUSIVE。fake 结果显式标明来源，不能给出 DUT PASS。

每项指标绑定源结果对象、端口/流/角色、单位、开始结束时间、计数基线和是否清零。原始数据不可被 AI 改写；摘要必须可追溯。批量读取应尽可能来自同一快照，若仪表不提供原子快照，保存读取时间窗并披露偏差。

RFC 方法卡需要描述符合性前提和偏离项；“参考 RFC 的快速试验”与“符合 RFC 方法的测量”使用不同标识。现有测试框架跑通，不能作为 RFC 符合性或真实测量正确性的证据。

## 4. 一个 OSPF 收敛需求怎样走完全程

1. AI 澄清 DUT/仪表角色、拓扑、地址、故障触发点、收敛指标定义和阈值。控制平面邻接恢复时间与数据平面断流时间不是同一个指标。
2. 检索 OSPF 配置、协议状态、流量统计、事件时间戳相关条目与官方例子。检索成功后仍检查实际环境支持情况。
3. 生成用例与操作列表：配置 → 等邻接稳定 → 建立流量基线 → 施加已定义的故障 → 采集恢复过程 → 判定 → 清理。
4. 若故障需要操作 DUT，而项目只有 Spirent 控制能力，则显式使用受授权的 DUT 控制适配器或记录外部事件；不能假装仪表 API 已完成 DUT 配置。
5. 若仪表只提供轮询状态，报告采样分辨率及时间不确定性；不能用 1 秒轮询声称测出毫秒级收敛。
6. runner 把同一份步骤交给底层通用 API，产出事件和指标；确定性判定器比较预先给出的阈值；报告附实际测量定义。

这条路径不要求预先把“OSPF 收敛”做成一个 MCP 工具，但要求相关 API 的实际存在性、环境支持和测量依据都得到验证。

## 5. 渐进迁移顺序与验收

| 阶段 | 最小改动 | 完成标准 |
|---|---|---|
| P0 语义修正 | tools_object 的完成/超时语义；闸门不再宣称全 API 已验证；类型校验绕过问题 | failed/timeout/unknown 不会变成成功；新增场景不被基础发流通过冒充已验证 |
| P1 知识修正 | build_api_catalog 保留完整详情、版本/hash；search/describe 分页；采集脚本纳入维护 | 可从条目追溯原 help；升级能检测不匹配；超出首屏仍能读取所有条目 |
| P2 单一执行内核 | 统一 session/handle/resource owner；thin 保留兼容入口；加最小 journal/异步 run | 两个工具面不会独立操纵同一测试；崩溃后拒绝旧句柄；能查询并取消长测试 |
| P3 通用闭环 | 让 toolkit 路线产出可执行步骤并接入 runner/evidence/verdict/report | 一个现有 L2 场景 + 一个协议场景走完全程；缺能力时准确停在对应步骤 |
| P4 能力扩展 | 基于成功案例积累配方与检索评估；有真实需求再加 Python worker | 新场景无需新增 MCP 工具；有证据证明检索与生成质量提升 |

保留 bridge/config/errors/固定模板/fake 场景/已有方法代码。合并的是会话所有权与执行语义，不是把所有包塞进 server.py；不复制旧仓库重型 plan/job 框架。先更新现有 AGENTS/THIN 的职责边界，再在源项目实施这份经评审的设计。

关键验收用例：未知 API 可被定位并补全；版本不匹配；关系类型错误；命令失败；等待超时；发流后断桥；重复 submit；结果超过一页；缺计数基线；取消停流未确认；fake 不出 DUT PASS。检索评估用固定需求集，记录候选召回、实际消耗上下文和端到端完成率，不仅统计工具数量。

## 6. 关于替换 Tcl、REST 或 OTG

暂时不建议仅为减少工具数量切换传输。现有固定 Tcl 模板和 bridge 已有投入，API 语义与执行闭环问题换成 REST 仍存在。Spirent 官方资料确实介绍 native 多语言、REST、OTG 等接口，但这不能证明本机 TestCenter 5.18 的具体版本、许可证和功能覆盖都满足目标。后续按真实场景做适配比较，再决定是否迁移。

官方依据（读取于 2026-11-13）：
- [MCP Tools 规范](https://modelcontextprotocol.io/specification/2025-06-18/server/tools)：工具定义与 tools/list 分页；不保证特定 Host 的上下文装载策略。
- [MCP Resources 规范](https://modelcontextprotocol.io/specification/2025-06-18/server/resources)：资源提供上下文，装载由应用决定。
- [Spirent TestCenter Automation and APIs](https://assets.ctfassets.net/wcxs9ap8i19s/2mMCs3H31wnMgDvaZvN33V/c5e1db461814c4a5b64581d879f10490/DS_Spirent_TestCenter_API.pdf)：对象化 API、语言接口、REST 与 OTG 介绍；不是本机 5.18 兼容性证明。

## 7. 本次文件

- `snapshot/`：145 个项目代码、测试、目录与文档文件；`snapshot-manifest.json` 记录复制时 SHA-256。
- `reference-dumps/`：原始 API/header help 和对应采集脚本，共 5 个文件；仅复制，不执行。
- `api-review.md`、`execution-review.md`：两个 gpt-6.1-sol 子代理的专项评审；与本文有建议差异时，本文为主推荐方案。
- `validation.md`：本次离线验证记录与边界。

