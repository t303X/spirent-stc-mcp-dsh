# stc-toolkit — 通用 TestCenter 对象模型 MCP server

`stc-toolkit` 是第二个 MCP server：它不提供固定业务工具，而是把 TestCenter
自己的对象模型（create / config / get / delete / perform / subscribe / results）
暴露给 AI，由离线 API 目录（1378 个命令、2033 个配置类型、23950 个可写属性）
驱动查询和参数校验。目录匹配用于评估能力；执行仍需要具体测试步骤、作用域、状态和现场证据。

- `spirent-stc`（8 个工具）= 快路径，常见 L2/L3 测试闭环。
- 专家 profile 的 `stc-toolkit` 暴露 16 个目录工具。编排器的内部子进程另注册三个 HLTAPI 工具。
- 两者共用同一套 Tcl 桥、配置和错误信封，不复制第二份 bridge。

普通 DSH 从 orchestrator 统一执行。它启动内部 toolkit 子进程，使用真正的
`SpirentHltApi` 固定流量、IPv4 BGP 及 OSPFv2 建邻配方。现场验证通过后，
按实际端口、TestCenter/HLTAPI 版本和配方范围启用。入口使用既有 TclBridge。
厂商接口参考 [VIAVI TestCenter 官方样例](https://github.com/Viavi-TestCenter/stc-automation-sample-scripts)，
5.18 实际端口映射、状态字段和值以[现场验证](../orchestrator/dsh-adapter/README.md)为准。

目录特殊测试采用 `recipe=catalog` 和具体 `catalog_reason`。用例先声明设备、端口、
目标及判据，然后写入实际工具调用。步骤 ID 引用先前真实回执，例如
`{"ref":["port_1","handle"]}`，路径的每一段单独列出。编排器提供 `project`、
`port_1` 等本次运行对象，负责连接、预约和清理，并在结果报告保存原始回执。
验收阈值可用 `criteria` 指定 `ref` 及 `min` 或 `max`。启流/起协议要明确
`starts`、`stop`、`stop_checks` 和 `stop_targets`。每个 perform 指明 `activity`。
每个命令的句柄属性使用本次回执引用。只读等待使用
`"until":{"path":["attrs","State"],"equals":"STOPPED","timeout_sec":10}`。
可在停止后通过 `collect` 读取证据。

## 工具

| 工具 | 作用 | 是否需要机箱 |
|---|---|---|
| `stc_api_connect` | 连接机箱、建立 Tcl 会话 | 是（且需验证闸门） |
| `stc_api_disconnect` | 断开并关闭桥 | 是 |
| `stc_api_search` | 搜索命令/配置类型（名称、描述、属性名） | 否 |
| `stc_api_describe` | 查看对象属性、父子关系、枚举值；children 每页 60 个，用 `child_offset`/`next_child_offset` 翻页；标注执行所需的验证能力（`required_op`/`executable`） | 否 |
| `stc_api_help` | 读取任意类/命令的官方帮助（协议头类只能这样查） | 否 |
| `stc_api_examples` | 在官方 Tcl 样例/HLTAPI 源码里检索真实调用序列 | 否 |
| `stc_api_recipe` | 查看内置配方：常用任务的调用顺序骨架 | 否 |
| `stc_api_lint` | 静态检查 Tcl 的生命周期错误 | 否 |
| `stc_api_create` | 按目录创建对象，返回 handle | 是 |
| `stc_api_config` | 配置对象属性（可选按 object_type 校验） | 是 |
| `stc_api_get` | 读取属性原始值 | 是 |
| `stc_api_delete` | 删除对象 | 是 |
| `stc_api_apply` | `stc::apply` 下发待生效配置 | 是 |
| `stc_api_perform` | 执行命令（GeneratorStart/ReservePort/...）；区分 accepted 与 completed，失败/超时不返回成功 | 是 |
| `stc_api_subscribe` | 订阅结果对象，返回 dataset | 是 |
| `stc_api_results` | 读取 dataset 的结果句柄/属性；支持 `offset`/`limit` 分页与 `total`/`truncated`/`next_offset` | 是 |

所有写操作都支持 `dry_run=true`：只渲染将要执行的 Tcl 并返回，不连接、不执行，
可以离线审查计划。

`stc_api_perform` 的完成语义：`wait=true` 时轮询命令对象 `State`，只有观测到
`COMPLETED` 才返回 `ok=true` + `completion="completed"`；`FAILED`/`ABORTED`/
`CANCELLED` → `E_CMD_FAILED`，超时 → `E_CMD_TIMEOUT`，读不到 State →
`E_CMD_STATE_UNKNOWN`。`wait=false` 或命令没有 handle 时返回
`completion="accepted"`，不代表已完成。

协议头对象（如 `ethernet:EthernetII`、`ipv4:IPv4`、`vlans` 容器）不在
`stc::help list configTypes` 的 2033 个类型里，只在运行时用 `stc::help <Class>`
才查得到。它们已单独导出成 `capabilities/header_catalog.json`（30 个类、205 个
可写属性，见 `capabilities/README.md`）：`stc_api_create` 对含 `:` 的类型会先用
这份目录校验属性名/枚举值（EthernetII 在 5.18 运行时使用 `srcMac`/`dstMac`，兼容帮助中的 `cSrcMac`/`cDstMac`，
枚举值可写 `0800` 或 `0800 (Internet IP)`）；未收录的类只做 Tcl 转义并给出提示，
且必须提供 `parent`；也可用 `stc_api_help("EthernetII")` 现场查属性。
EthernetII 的配置和读取可通过 `object_type` 或 `ethernet:ethernetii1` 这类原厂句柄识别旧属性名。

## 样例库（让 AI 看官方脚本怎么调）

`stc_api_examples(query)` 从本机已安装产品的 `SampleScripts/`、`HltAPI/SampleScripts/`
和 `HltAPI/SourceCode/` 里抽取真实调用序列（243 个脚本），返回路径、用途、
关键 `stc::` 调用、proc 名和有序调用行。索引在本地生成并缓存到
`output/samples_index.json`（gitignore，不提交 Spirent 脚本文本）。

```text
stc_api_examples("capture")     → packetCaptureFunctions.tcl / Anatomy.tcl ...
stc_api_examples("ospf")        → HLTAPI_ScaleOSPF.tcl / ospfFunctions.tcl ...
stc_api_examples("vlan", limit=3)
```

`refresh=true` 强制重建索引。推荐顺序：`stc_api_search` 找名字 → `stc_api_help`
查属性 → `stc_api_examples` 看真实脚本 → `stc_api_recipe` 对照任务骨架 →
`dry_run` 审查 Tcl → 真机执行。

## 配方与 lint（让 AI 按正确顺序调用）

`stc_api_recipe(name="")` 返回手写配方：每个配方是一串有序的 tool 调用
（参数模板、预期结果、坑和错误提示），来源是 Spirent 自带脚本 + 离线 help。
当前 4 个配方（`toolkit/recipes/`）：

| 配方 | 用途 |
|---|---|
| `ip_flow` | 构造 IPv4 流量（StreamBlock → EthernetII → IPv4 → apply → start） |
| `per_port_stats` | 逐端口收包统计（Analyzer/AnalyzerPortResults） |
| `capture_filter` | 带过滤的抓包并保存 PCAP |
| `ospf_router` | OSPFv2 路由器仿真骨架（需真机 help 复核属性） |

配方只是顺序骨架，不是可执行脚本：属性名/取值仍要用 `stc_api_help` 和
`dry_run` 复核。`stc_api_recipe(query="capture")` 可按关键词检索。

`stc_api_lint(tcl)` 检查生成的 Tcl：句柄未创建就使用、`apply` 前启动、
`apply` 后改配置却没再次 `apply`、`create` 缺少 `-under`、`StreamBlock`
没有显式 `-Load`/`-LoadUnit`（避免落到 TestCenter 默认负载）。所有写工具的
`dry_run=true` 返回值里也带 `lint` 字段，等于每次离线渲染都自动体检。

## 快速开始（命令行 / stdio）

在发布根目录用 [DSH 安装步骤](../orchestrator/dsh-adapter/README.md) 安装三个包。
专家开发 profile 用独立[模板](../orchestrator/dsh-adapter/mcp-config.expert.example.yml)。
普通测试会话只需注册编排器，它在内部调用目录工具或 HLTAPI。

```powershell
& ./.venv/Scripts/python.exe -m stc_toolkit
```

## 安全与诚实

1. **没有 raw Tcl 入口**：AI 只能传目录里的对象类型/命令/属性名，值一律按 Tcl
   字面量转义；未知属性、只读属性、非法枚举值都会被目录拒绝。
2. **路径沙箱**：绝对路径属性必须落在 `output/` 下，否则 `E_API_PATH_DENIED`。
3. **验证闸门（per-op）**：通用层能发任意命令，所以默认不可执行；必须先在真机跑
   `python toolkit\scripts\verify_api.py --chassis <ip> --tx 1/1/1 --rx 1/1/2`。
   闸门按能力分 6 组：`connect` / `objects` / `commands` / `results` / `traffic` /
   `cleanup`，每组要求自己的一组步骤全部成功（结果非空、计数为正、观测到
   `Generator.State` RUNNING/STOPPED、清理完成），才写该组 `passed`；
   停流未确认时保留预约及对象并记录手工核查项。验证文件同时记录 catalog 的 `schema_version`
   + sha256，catalog 变了旧证据失效。未通过的组返回 `E_UNVERIFIED` /
   `E_ENV_UNSUPPORTED` 并写明缺哪条证据。
4. **审计**：每次原生操作追加一行到 `output/api_audit.jsonl`。
5. **诚实降级**：未验证的操作返回 `E_UNVERIFIED` 并写明缺哪条证据，不伪造成功。

## 厂商 HLTAPI（内部执行）

`verify_hlt.py` 核对现场版本、实际端口映射、停止和释放。两端口固定流量、IPv4 BGP、
OSPFv2 及协议保持期间的工程测量分别保存现场证据。组合试验需要在协议仍就绪时观察
定时和显式停流、预期端口逐流计数。吞吐另验证同一流的负载修改和再次启停。
现场步骤见 [DSH 安装与验收](../orchestrator/dsh-adapter/README.md)。

新增 `dhcpv4` 采用独立的具体多阶段操作，复用同一个 HltSession：配置 DHCP 端口和客户端组、
bind、采集、release、当前状态读回。允许单组多个客户端；缺少组句柄时不猜测释放目标。
累计 total_bound 用于获取计数，释放确认使用现场确定的 BlockState 与当前 bound/idle 计数。
`verify_hlt.py --recipe dhcpv4` 要求观察实际绑定、释放计数增长、全部空闲及端口释放。
该能力的离线回归已通过；没有现场通过记录。

新增 `vendor_rfc2544_throughput` 使用固定厂商方法命令、序列控制和结果查询，复用同一 HLT
会话。它限制本次两个端口和有向流；取消先确认序列空闲，再观察两个发生器停止。
原始结果保留在本次专用目录，现场验证的列映射用于解析帧长/试次矩阵。
`verify_hlt.py` 同时验证正常结束和活动期间中止，详细输入见
[DSH 厂商吞吐序列说明](../orchestrator/dsh-adapter/README.md#厂商-rfc2544-吞吐序列)。
该路径的离线回归已通过，5.18 现场验证仍待执行。

`vendor_rfc2544_frame_loss` / `vendor_rfc2544_latency` 复用上述序列生命周期，
采用显式 `LoadList` 和独立结果合同；本批离线回归通过，真实设备合同仍待现场验证。
不能把吞吐的 `Rate* / SearchMode / Resolution` 参数直接传给 5.18 的这两个 setup 命令。
FrameLoss 的短路设置、试次/帧长/负载必须落到本次实际展开序列；Project 下配置的回读
不能单独证明序列已更新。结果完整覆盖帧长×负载×试次，实际负载与单位由现场校准确认。
Latency 只表示所选边缘口径下的工程时延统计，不声称 RFC 标记帧程序已经实现。

`vendor_rfc2889_address_caching_capacity` 复用同一序列生命周期，使用测试、学习和监测三端口。
固定厂商向导生成变化 MAC，程序核对端口归属、生成流方向与监测口无发送流；
清零基线及停流后都等待订阅计数刷新。厂商最终摘要或逐迭代数据须单独校准地址口径，
产品容量门槛由编排器判断。配置和现场结果合同见
[地址缓存容量现场接入](../orchestrator/dsh-adapter/README.md#地址缓存容量现场接入)。

后续增量 `vendor_rfc2889_address_learning_rate` 与 `vendor_rfc2889_forwarding` 已接入同一
HLT 会话、序列停止和结果读取流程，已通过本批集中离线验收。前者固定地址数量并搜索学习帧率，
不把每秒学习帧直接改写为每秒新增地址。后者使用厂商全互联方法测工程 FR 曲线，
按每个帧长/试次的聚合样本峰值和全矩阵最差丢帧率分别评价，完整 MFR/FRMOL 仍另有要求。
各自使用独立现场结果合同，不能借用吞吐或缓存容量的通过记录。

全互联拓扑按实际设备/路径读回，支持识别厂商合并的多目的流块；当前校准还不能对这种
流块可靠区分每个子流的正确出口时，会明确返回缺口。单目的流的聚合校准复用现有 verifier，
以同窗口独立签名计数和一次受控 ExpectedRx 对照核对语义，不修改 DUT。
EOT 流结果在停止后刷新，再按实际对象关系和分页读取，实时发生器计数仍检查新鲜性。
详见[现场步骤](../orchestrator/dsh-adapter/README.md#全互联工程转发现场接入)。

厂商高层协议可在 `toolkit/recipes/<name>.json` 安装命名配方。配方为
`kind="hlt"`，包含 `name`、`title`、`summary`、正整数 `revision` 和 `steps`。
原四步格式由 `config`、`start`、`stop`、`state` 组成，继续使用平面参数。配置和控制使用同一厂商
`emulation_<family>_config/control`，配置项声明固定属性、具体参数类型和返回句柄字段；
`state` 声明返回对象的类型、字段、就绪和行政停止值。执行时只使用当前端口和本次产生的句柄。
用 `verify_hlt.py --recipe vendor:<name> --protocol-params <站点参数 JSON>` 实地验证。
运行用例携带配方及输入快照。现场验证绑定配方定义及修订、站点端口和软件版本。校准参数留在证据中，
日常输入按已验证的配方约束逐项校验。协议模式、地址族和实例数量等行为选项由配方固定或限定。

新增多阶段格式允许在根 `config` 与 `start` 之间声明同协议的附属配置步骤。
每步给出 `id`、固定 `command`、`attrs`、`parameters`、`handle_field`；
`handle_refs` 将需要的句柄参数绑定至先前配置步骤，例如 `{"handle":"config"}`。
运行输入按步骤 ID 分组，所有参数在预约前验证。程序按安装定义调用，用户不能传入外部句柄
或临时命令。附属对象由根协议的停止流程管理；无法确认停止时保留预约。

已安装示例 [bgp_ipv4_route_block.json](recipes/bgp_ipv4_route_block.json) 创建一个 IPv4 BGP
邻居和一条本地 `/32` 路由，随后测量邻接状态。它不验证 DUT 的路由接收、安装或转发。
多阶段定义的 `state` 只声明已知对象类型和字段；就绪、行政停止值由现场验证时填写并留证。
`coverage` 记录实际协议、地址族、指标和拓扑，命名或摘要不能替代覆盖合同。
多阶段流程已通过集中离线回归；状态与设备行为仍须现场验证。

## API 目录

`capabilities/api_catalog.json` 由 `stc::help` 离线导出：

```bat
python scripts\build_api_catalog.py
```

目录只是**语法/枚举字典**，不等于真机已验证；仪表升级后应重新导出。原始 dump
`output/api_catalog_raw.txt` 不进版本库。

## 测试

```bat
cd toolkit
python -m pytest -q
```

离线用例覆盖：目录加载/搜索/描述（含属性元数据、类型/范围校验、children 截断元数据）、
Tcl 字面量转义、路径沙箱、16 工具面、dry_run 渲染与 lint、样例索引、配方加载/检索、
生命周期检查、协议头目录、fake 桥端到端、per-op 闸门独立性、catalog 哈希失效、
perform 完成语义（失败/超时/状态未知）、results 分页、未连接错误。

## 边界

- 不替代编排层：怎么测、算不算过仍在 `orchestrator/`。
- `stc_api_get`/`stc_api_results` 返回原始 Tcl 字符串（handle、列表、计数），
  需要 AI 或编排层自行解释。
- 原生能力仍需机箱窗口验证；无窗口时 toolkit 只能做搜索/描述/dry_run。
