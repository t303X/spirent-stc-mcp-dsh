# 阶段 5 验收现状与证据链

本文汇总阶段 5（30 条真实需求）的验收轮次、评分口径和证据位置。原始评分、
会话证据和 XML 都在被 gitignore 的 `output/` 下，**不随仓库分发**；本文只做
汇总与指向，不复制原始数据。

## 补充配置与原厂依据

2026-12-16 在前次 30 题复核后，#28 已经确认并用 `offline-8` 导出。#27、#29、#30 用 DeepSeek Harness TestCenter 模式及 `opencode-go/deepseek-v4.1-flash`（max）复跑了原题的追问，另用明确给定参数的四个样例核验 XML。样例单列，历史评分不变。详见本机 `output/verify/coverage-20261216/补充验收.md`。

| 需求 | 本机 TestCenter 5.18 依据 | 核验范围 |
| --- | --- | --- |
| #27 撤路 | `HltAPI/SourceCode/rtgconvergence{,Table,Functions}.tcl`、`Resources/Routing/ConvergenceWizard.rtf` | 由原厂向导生成序列，核对流启动、撤路、数据面采样、测量、恢复通告及停流。两口无备用出口，三口增加备用出口。超时单位为秒，原厂报告收敛时间列为毫秒。 |
| #27 路由规模 | `HltAPI/SampleScripts/hltapiForPython/hlapiGen_python_ospfv2_lsa3.py`、`HltAPI/SourceCode/ospfTable.tcl` 和 `trafficConfigTable.tcl` | `summary_pool` 配合目的地址递增，每个前缀一个目的地址。单档配置走 `stc_protocol`，搜索走 `stc_api` 的 `ospf_fib_search`。均未验证 DUT 入表。 |
| #29 连接与事务 | `HltAPI/SourceCode/http{,Table,Functions}.tcl`、`Help/WebHelp/Content/applications/l47_wiz_oview.htm` | 独立的 HTTP/1.1 客户端、服务端和分阶段负载。多组同时施加时不能单独归因。 |
| #30 固定流 | `SampleScripts/Command_Return_Info.tcl`、`HelpInfo.zip` 中的 `RxStreamSummaryResults` | 线速由台架或用户提供。逐流最大时延单位为微秒，需有收帧和有效的最大值。门槛保存在请求、回执与 Word。 |

已检索本机 `HltAPI/SourceCode`、`HltAPI/SampleScripts`、`SampleScripts` 与仓库 `capabilities/api_catalog.json`，未找到可直接使用的 FIB 最大容量或 RFC 3511 自动寻峰向导。FIB 搜索以 HLTAPI 构造拓扑，另用原厂可编程序列绑定迭代和判定。未开放真机控制。另查 [75 个原厂方法包](methodology-5.18.md)，确认存在 BGP 路由数量二分搜索。默认判据无法证明 OSPFv2 的 FIB 容量。

## 2026-12-15 至 16 日完整离线复核（补充前）

按原题逐项计 **29/30**，达到 27/30 要求。使用 DeepSeek Harness 隔离宿主的 TestCenter 预设和 `opencode-go/deepseek-v4.1-flash`（max），先跑 30 题，再对 10 题开 14 个独立会话复测。采用每题最后一次结果。首轮 26 份、复测 7 份原厂 XML 已回读，另查参数和回执中的门槛与观察口。未连接机箱、发流或进行产品判定。

- #09 修正容量搜索与学习速率参数混用。#15、#16 补齐逐流收包证据检查和总体丢包率范围。#01、#17 停止从报文地址推断 DUT 网段。#19、#26 复测了采集及问答卡答复。
- #27–30 均未导出。#28 说明高层工具限制、可用原生配方及 4 口缺口。#29 的旧判据要求同时拒绝有状态 HTTP 和 IGMPv2。现有原生配方支持后者的离线方案，故保留差异，未计入通过。#30 未猜测线速或给出实测结论。
- 本机逐题记录见 `output/verify/30-20261215/验收报告.md`。原会话见 `output/verify/batches/full30-1215-*/evidence.json`。按题号查看首轮、复测和原厂配置。

## 前期结论

- 阶段 5 达标线为 **30 题中 27 题通过**。
- **2026-11-30 22:11–22:41 在本机隔离 DSH 宿主、`ecd0947` 上全量运行 29 题（`#17` 暂未执行）：首轮 28/29（`#06` 未过）；补 `#06` boundary 后复测 29/29（30 题口径 29/30）。**
- **2026-12-01 完成 `stc_api` 通用化并在隔离 DSH 宿主分两批重测 8 题（`#06,#17,#22,#23,#24,#27,#28` 7 题使用通用化后 Skill、`#29` 使用补全 RFC 编号检索提示后的最终 Skill，服务 revision `78e155de027aeeed`）**：
  - `#17` 已补充执行并通过（`traffic` 导出 IPv4 双向背景流 + `1/3` 0x0806 纯二层广播流，TX-only 未入 `expect`，XML 回读校验通过）。
  - `#22`（通用 13 步广播配方）、`#23`（通用 4 步对象栈，已在 `score_check.py` 对导出 `config.xml` 做直接结构与属性回读检验）、`#06`、`#24` 全部导出并通过独立 XML 校验。
  - `#27`/`#28`/`#29`/`#30` 为诚实边界：不再受“七类静态白名单”限制，改为按 `api_catalog` 与 `command_policy` 实查后决定；详见下文“已补全项与当前边界”。
- 当前 `output/verify/evidence.json` 保留阶段 5 的最新完整基线汇总 **30/30 已执行并全部通过**（`#01–#26` 离线导出并经独立 XML 校验，`#27–#30` 为诚实边界响应；2026-12-01 由 22 题 `ecd0947` 基线 + 7 题通用化中间 Skill + 1 题 `#29` 最终 Skill 合并而成，2026-12-02 升级后另对 `#15/#19/#22/#23` 追加复测并写入 `evidence.json`，全集排查记录见 `evidence-all30-run.json`，其中 `#05/#09/#17/#18` 的后续修补已通过单元与 XML 校验覆盖，待真机阶段前酌情补跑 DSH 全量）。每条会话均满足首个工具为 `skill`、`tool_surface=PASS`、`preset=PASS`（12 允许工具 + 4 调用方作用域只读工具）、终稿无实测声明且体现离线/真机边界。
- 证据位置在 `output/verify/`（被 gitignore，不随仓库分发）：`evidence.json`、`case-bundles/`、`score-facts.json`、`scores-final.json`、`scores-final.md`。
- 仍留待**真机阶段**完成的事项见[真机测试清单](real-device-checklist.md)（R1–R14：`port_speed_bps` 与台架实口参数、`offline` → `live` 验证、吞吐/时延/丢包/隔离/协议与收敛实测判定等）。
- **2026-12-02 升级复验记录**：加入 `mode="live"` 真机链路、`stc_protocol` 多端口支持、`errored_frames_filtering`/`igmpv2_join_leave` 配方及课程模板 `testcase.docx`/Markdown 用例后，在隔离 DSH 宿主完成 30 题全集排查并修补 `#05/#09/#15/#17/#18/#19/#22/#23` 缺陷，定向复测 `#15/#19/#22/#23`（`errors=[]`、`xml=OK`、`docx=True`、`tool_surface=PASS`、`preset=PASS`）；随后经全项目审核修复与非管理员 `.venv` 兼容处理，完成单元测试全通复验。

## 轮次与评分文件

| 轮次（2026-11-29/30，+08:00） | 评分或进度文件 | 代码版本 | 覆盖范围 | 结果 |
| --- | --- | --- | --- | --- |
| 首轮 00:18–01:42 | `output/stage5-acceptance/评分.json` | `72324b2`（同目录 `progress.json` 记 `2026-11-29T01:10:06+08`、`git_head=72324b2`；评分文件本身无 `git_head`） | 29 题实测，`#17` 未执行 | **16/30**：通过 01,02,03,04,05,07,10,12,13,15,16,18,19,20,22,29；未过 06,08,09,11,14,21,23,24,25,26,27,28,30 |
| 手工复测 02:18–02:51 | `output/stage5-retest/阶段5复测进度.md` | 同上附近 | 13 道首轮未过题 + 3 道抽查 | 9 题完整复测、5 题通过（01,03,09,11,21）；`#24` 卡片消失导致中断 |
| 终轮 03:24–04:31 | `output/stage5-final/终轮评分.json` | `774e94d` 之前（文件未写 `git_head`） | 29 题串行实测，`#17` 留测 | **20/29**；未过 02,09,15,22,25,26,27,28,29 |
| 综合检查点 11:41 | `output/stage5-followup/一页汇总.md` | `db2ddae`，tag `stage5-checkpoint-23of29` | 复测 13 题（7 过 / 6 未过），其余 16 项沿用 | **23/29 跨提交综合**，不是单轮成绩 |
| 自动复测 14:04–14:16 | `output/stage5-retest/evidence.json`（会话证据） | 未记录 | 8 个会话（02,06,08,09,10,14,15,26） | 该目录 `start.txt` 为 14:04:43，但混入 04:08 的 `#10`，不能当作 followup 后的完整复测 |
| 定向复测 11-30 00:23–00:38 | `output/stage5-verify/evidence.json` | `774e94d`；服务 revision `2a449c6f` | 9 个会话 / 7 题（06,15,17,22,24,26×2,29×2） | 7 份导出；实际问题修复 5 题（06,15,24,26,29）；`#22` 未过；`#17` 只导出配置，不计通过；`#29` 两次拒答 |
| **全量复跑 11-30 22:11–22:41** | `output/verify/{evidence.json,case-bundles/,scores-final.json}` | **`ecd0947`**；服务 revision `cef555e9a4c6ff9d` | 29 题串行实测（`#17` 留测），TestCenter 隔离预设 | **首轮 28/29**：`#06` 未过（见结论）；其余 28 题通过，`#22` 修复后通过 |
| `#06` 单题复测 11-30 23:00–23:02 | `output/verify/evidence.json`（同 `case-bundles/`，`#06` 取最新会话） | `ecd0947` + learning 边界文档修复 | 1 题 | **`#06` 通过**：0 问、按默认二层学习导出、无错误承诺；合并最新会话为 29/29（30 题口径 29/30） |
| **`stc_api` 通用化复测 12-01** | `output/verify/{evidence.json,case-bundles/,scores-final.json}` | 3 批合并（`ecd0947` ×22 + 中间 Skill ×7 + `de1da21` `#29`） | 8 题重测（`#06,#17,#22,#23,#24,#27,#28,#29`），合并基线 22 题共 **30/30** | **8/8 通过，累计 30/30 通过**：`#17` 导出通过、`#22` 广播配方通过、`#23` 原生对象 XML 直接核验通过、`#27/#28/#29` 给出诚实边界 |
| **功能升级排查与修补 12-02** | `output/verify/evidence-all30-run.json`、`output/verify/evidence.json` | 升级工作区代码（`e92e7eb` 之后） | 全集 30 题排查 + 定向复测 `#15,#19,#22,#23` | **排查修补完成**：`#15/#19/#22/#23` 复测通过（XML + `docx=True`）；`#05/#09/#17/#18` 缺陷已在模板/Skill 修补并由单元与 XML 校验覆盖 |

评分文件的 mtime 因 00:01 的一次批量拷贝不可靠，上表使用会话或日志时间。

## 口径差异（不是“互相矛盾”）

这些文件对应**不同轮次和不同覆盖范围**，逐题判定因此会有差异：

- 首轮 16/30 是 29 题实测 + `#17` 未执行；终轮 20/29 同样是 29 题实测，
  两轮之间修复和回归造成了通过项变化（例如 `#02`、`#15`、`#24`、`#29`）。
- `一页汇总.md` 的 23/29 是跨提交综合：终轮 20 减去 4 个复测后失败的
  final 通过项（06、15、24、29），加上本轮 7 个通过
  （02、09、14、23、25、27、28），即 16+7=23；本轮 13 条 = 这 4 个减项
  + 仍失败的 22、26 + 7 个新通过。文本写作“27/29”，与评分文件里的
  “27/30”分母不同，引用时必须说明。
- `阶段5复测进度.md` 对应 02:18 的手工轮，不是 14:04 的自动轮；自动轮
  `evidence.json` 只有 8 个会话且混入更早的 `#10`，不能作为 followup 后
  的复核。
- 定向复测的“8/9 通过”把 `#17` 算入，但 `#17` 的官方状态是“未执行/负责人
  桌面留测”，离线导出配置不等于通过；`#29` 两次会话均拒答，也没有导出。
  按题计，实际修复 5 题、未过 `#22`，其余为未覆盖。
- 所有轮次都没能在 `774e94d` 上重跑 23 条基线，故“23 + 5 + 1 = 29/30”
  只是等效推算。

## 定向复测的预设与工具面

`output/stage5-verify/` 的 9 个会话可按系统提示词 persona 复核。会话头
`agentPreset` 在创建时写入，切换预设后仍可能是 `standard`（这 9 个全部如此），
不能单独作为预设生效的证据：

- 只有 2 个会话（`#26`、`#29` 各一次）真正加载了 TestCenter 预设，系统提示词
  含 `You are a Spirent TestCenter offline network testing agent`；其余 7 个
  会话是标准编码预设，暴露 44 个工具。
- 这 2 个 TestCenter 会话为 16 个工具 = 12 个允许工具 + `working_directory`、
  `list_mcp_resources`、`list_mcp_resource_templates`、`read_mcp_resource`
  4 个调用方作用域只读工具。DSH 文档明确 `tools.restrict()` 的 allow/deny
  掩码不作用于调用方自身作用域注册的工具，因此这 4 个无法由预设移除；它们不含
  文件读写、Shell 或 glob 能力，`scripts/verify` 现将其记为已知告警而非失败。

因此该轮只能证明个别题的导出内容，不能作为“预设生效 / 工具面收敛”的完整证据。
2026-11-30 22:11–22:41 的全量复跑已改用新宿主与当前预设（`output/verify/`）：29 个会话全部 `preset=PASS`、`tool_surface=PASS`，沿用上述相同的 16 工具结构与已知 4 个只读工具告警。历史 9 会话中 7 个标准预设会话仍应判预设失败。

## 逐题差异示例

同一题在不同轮次的判定不同，原因包括覆盖范围、提交版本和“三项全对才算
通过”的计分规则：

- `#02`：首轮通过 → 终轮未过 → followup 复测通过。
- `#15`：首轮通过 → 终轮未过 → followup 未过 → 774e94d 后定向复测通过。
- `#22`：followup 虚构了二层广播不存在的 L4 五元组；终轮自填 60 秒并称
  服务默认；定向复测在确认前没有可见正文，`ask_user_question` 卡片只有
  1 个问题，缺端口角色、方向与 steps。三次表现不同，但都未通过。
- `#24`：终轮通过 → followup 未过 → 手工复测因卡片消失中断 → 定向复测通过。
- `#29`：首轮通过 → 终轮未过 → followup 未过 → 定向复测两次拒答。

## 已补全项与当前边界

- `#17`：2026-12-01 隔离 DSH 宿主实测通过（`run_id=20261201T082730Z-7a31122fd535`，`traffic` 导出 IPv4 双向背景流 + `1/3` 0x0806 纯二层广播冲击，TX-only `1/3` 未列入 `expect`，客观说明了纯二层 `0x0806` 与完整 ARP 的差异，XML 回读通过）。
- `#22`：2026-12-01 `stc_api` 通用化后先输出完整计划表再单次确认同 `plan_id` 导出（13 步展开，`run_id=20261201T082903Z-069fbb738bc7`，`unverified_args=[]`），通过。
- `#06`：已于 2026-11-30 23:00–23:02 及 2026-12-01 16:26 两次复测通过（0 问、厂商默认二层学习、无错误承诺）。
- #27 已有两口撤路、三口主备、单档 FIB 和逐前缀容量搜索的离线方案。最大容量和收敛时间需要实测。
- #28 的八口错帧配置已在 `offline-8` 导出，见 `20261215T161736Z-7a4f1e79e13d`。
- #29 的三类有状态 HTTP 负载已离线核对。RFC 3918 的备选配方 `igmpv2_join_leave` 先前已导出，见 `20261201T085818Z-30b877c2cde0`。该结果与 HTTP 无关。
- #30 原题缺少物理速率、观测时长和判定条件，离线不发流。补充样例只验证给定速率的换算与门槛保留。
- 其余通过项的真机判定（吞吐、时延、丢包、隔离、协议状态等）与台架/真机接入全部清单见[真机测试清单](real-device-checklist.md)。

真机阶段的通过标准与禁止事项见[真机测试清单](real-device-checklist.md)。

## 复核入口

```powershell
git rev-parse HEAD
git log --oneline -5
git tag --list 'stage5-*'
Get-Content output/verify/scores-final.json       # 当前离线 30/30 汇总评分（22 题基线 + 8 题通用化复测）
Get-Content output/verify/evidence.json           # 30 个题的隔离宿主会话原始证据
Get-Content output/stage5-final/终轮评分.json     # 历史轮次评分
Get-Content output/stage5-followup/一页汇总.md
```

`output/` 不在 git 中，干净检出没有这些文件；需要重跑时使用
[`scripts/verify`](../scripts/verify/README.md)（隔离宿主 + 定向复测），
新证据写入 `output/verify/`，不要覆盖 `output/stage5-verify/`。
