# DSH 安装与验收

部署包用户可运行根目录的 `install.ps1 -RegisterDshDesktop`，同时注册普通离线连接器和聊天适配器。手动安装时可导入生成的普通连接器或加载原生 DSH 补丁。
以下开发安装和验收步骤适用于直接使用源码的环境。历史验收日志见根目录 `handoff.md`。

在 DSH 电脑上解压到固定目录，打开 PowerShell 并切换至根 `pyproject.toml` 所在目录。
使用 Python 3.10 可编辑安装三个项目，方法卡和工具目录继续从发布目录读取。
MCP SDK 的最低支持并验证版本是 1.30.0，依赖范围为 `>=1.30,<2`。
已有环境也应执行下面的安装命令，让 pip 按新版声明更新旧 SDK。

```powershell
py -3.10 -m venv .venv
$python = (Resolve-Path .venv/Scripts/python.exe).Path
& $python -m pip install -e '.[dev]' -e ./orchestrator -e ./toolkit
$env:PYTHONUTF8 = '1'
& $python -m ruff check .
& $python scripts/test_all.py
& $python -m pytest orchestrator/tests/test_mcp_transport.py -k stdio_dialog -v
```

三套 pytest 均离线。最后一条命令单独重跑普通入口的 stdio 验收。它启动当前源码的六工具编排器，
使用 fake 流量和工具包的本地目录查询，覆盖输入快照、HLT 预览、DHCP 发现、并发、过期用例和
传输错误报告。可用 `--basetemp ./output/dsh-offline-check` 保留本次测试文件，指定一个专用目录，
因为 pytest 会重建该目录。目标 DSH 的工具可见性、Agent 对话及真机试验按下文验收。

## 注册普通测试入口

把[普通连接器模板](mcp-config.example.yml) 加入 DSH profile 的 `cordis.patch.yml` 根数组，
或在宿主界面注册相同配置。将 `command` 指向本次解压目录的虚拟环境解释器，
将 `cwd` 指向本次解压根目录，将 `env.PYTHONPATH` 指向同一目录下的 `orchestrator/src`。
普通离线入口保留 `STC_OFFLINE_ONLY=1`，编排器会在执行前拒绝真机调用。
编排器会从当前源码位置推导子进程的源码路径，将 `src` 和需要的 `toolkit/src` 放在继承路径之前。
停用普通 profile 中旧的 `spirent-stc` 和 `stc-toolkit` 连接项。重启或刷新后新开会话，
确认只看到下面六个编排工具。需要专家开发时单独使用[专家模板](mcp-config.expert.example.yml)。
专家 thin 的 `PYTHONPATH` 指向解压目录的 `src`。专家 toolkit 依次使用 `toolkit/src` 和 `src`，
Windows 上以分号分隔两条绝对路径。显式指定这些路径可避免 Python 导入之前的 editable 安装。

- `stc_orch_list_methods`
- `stc_orch_ask`
- `stc_orch_prepare`
- `stc_orch_run`
- `stc_orch_status`
- `stc_orch_stop`

将以下约束加入普通 Agent 的宿主指令。可按[技能 bundle 的安装步骤](bundle/README.md)
在已经注册普通连接器的 profile 加载技能和聊天回执，然后在实际会话中验证调用。
适配器加载后，在普通聊天里的「TestCenter 工具回执」可以查看编排工具的摘要与原始输出。

> 接到测试先识别意图、设备端口、流量与阈值。优先可执行 RFC 模板，其次厂商 HLTAPI
> 或成熟配方。确认两者都覆盖不了具体需求时，说明缺口并用编排入口准备目录用例。
> 缺必要输入时一次问齐。在用户当前会话授权包含这次测试时，输入齐全即保存用例并运行，
> 在普通离线入口传 `fake=true, background=true`，跟到最终报告。现场另用获准的真机入口。
> 若只查看方案，使用 prepare。状态失败或中断时核对证据和清理回执，避免重复启流。
> 明确标记实际完成范围、条件、测量数值和产品验收。高层能力未现场验证时报告验证项，
> 无需降级为目录写操作。普通对话只调用 stc_orch_*。

宿主还需把明确的协议、地址族、全部指标和拓扑写入 `answers.requirements`，无法映射的
条件放入其中的 `constraints`。后续补答合并原条件，避免选了方法后遗失原需求。
字段与示例见[完整需求与补答](../README.md#13-完整需求与补答)。

只读发现返回 `continuation` 时，保留其中 `arguments` 的原需求和全部已答参数，
在 `arguments.answers` 上合并补答，嵌套 `vendor_params` 保留未改项。
`ready` 后直接交给 `stc_orch_run`，沿用当前测试授权并
显式给出运行模式，无需再次发现、人工搬配方定义或重复批准；`blocked` 按具体错误处理。
查找本身不连接设备，也不会改变后续真机入口的现场验证要求。

## DSH 离线对话验收

1. 输入“测一下交换机的最大转发速率”。确认 Agent 集中澄清机箱、端口和 throughput、
   MFR 或 FRMOL。补齐后验证计划中的方法和负载。MFR 提供 `mfr_step_fps`。
   使用 `fake=true, background=true` 运行后检查最终报告。
2. 输入固定流量需求并给出两端口、两端 MAC、帧长、持续秒数和 PPS。检查 HLTAPI
   配方、用例快照、`PLAN_PREVIEW` 和 `acceptance_status=NOT_EVALUATED`。
   同样准备 IPv4 BGP 或 OSPFv2 建邻及邻接保持期间的工程固定流量/吞吐用例。
3. 给出高层接口确实缺少的专有字段读取需求。准备具体目录步骤，检查错误或真实回执的
   格式、端口范围、等待上限和清理。未命中方法时核对一次有界发现及高层线索。
   目录回显不可列为实际测量，只读停止检查须覆盖每个启动目标。
4. 在一条耗时试验中提交第二个用例，预期 `E_RUN_BUSY`。调用 stop 并观察后续没有新启流。
   修改已保存用例中的计算参数，预期 `E_CASE_STALE`。
5. 在离线 stub 中让首次 MCP 连接失败或在启流后注入 SDK/传输错误。核对报告落盘、
   原始错误、停流尝试及停止未确认时 `released=false` 和现场核查项。
6. 给出“1000 字节 IPv4 吞吐量和工作点时延”，核对自定义帧长、两个指标和报文地址均被保留。
   再分别加入 IPv6、HTTP、多邻居或未支持的附加条件，确认不会因为显式选择 throughput
   而把条件丢掉。保存后重载用例也应保持同一需求范围。
7. 准备丢帧率曲线，核对每档学习、实际发送时长、连续两档有效零丢包及部分曲线终止原因。
   准备 DHCPv4 多客户端用例，核对获取期限、部分计数与释放当前状态分别表达。
   这些新增流程的离线报告不作真实 DUT 验收结论。
8. 输入“测全互联最大转发速率，负载20%，要求零丢包”，给出机箱和三个以上端口。
   确认澄清包含 `forwarding_rate_curve` 工程选项，并说明完整 MFR/FRMOL 的差异。
   选择工程曲线并补聚合样本峰值门槛后，检查负载仍为20%、零丢包条件仍在，
   不显示旧的固定10%到100%扫描假设。明确要求严格 RFC 时不能静默改做工程曲线。
9. 按下方示例准备地址学习速率，使用“初始 128 fps，搜索最低 64 fps，搜索最高 512 fps”。
   核对这些数字进入学习速率字段，帧长仍为模板64字节；明确补“帧长128字节”才改变帧长。
   对这两种新配方使用 `fake=true` 仅验收输入、计划、保存重载和预览，不作 DUT 判定。
10. 提出“BGP 本地路由块配置与邻接观测”，通过普通 run 做只读能力发现。
    完整命中已安装配方后核对 `continuation`，补齐厂商参数，再直接 run fake 预览。
    原需求、已有机箱/端口/协议条件应保留；配方命中后不得继续扫描底层目录。

## TestCenter 5.18 现场验证

在当前授权的测试端口内执行。设置 `STC_TCLSH`、`STC_TCL_LIB_DIR` 及
`STC_PORT_ALLOWLIST`。如 HLTAPI 独立安装，设置 `STC_HLTAPI_DIR` 指向 5.18 可加载
`SpirentHltApi` 的 Tcl package 目录。

### RFC 原生试验与正确目的口计数

将两个明确授权的端口直连。下面 IP 和端口均为示例，替换成现场值。

```powershell
& $python scripts/probe_env.py --json
& $python scripts/verify_native.py --chassis 192.0.2.10 --tx 1/1/1 --rx 1/1/2 --directional
```

单向、双向原生 RFC 测量都需要本校准。核对单流方向与正确目的口、两个不对称流、实际 STOPPED、
已释放以及 TxDuration 与两种仪表定时的关系。接入 DUT 后，先执行已授权的短小用例。
检查双向独立计数与损失、MFR 的基线和上限、FRMOL 的实际最大提供负载，以及端口释放。
分别核对固定负载丢包、工作点全窗时延与单突发容量的工程报告名称和实际条件。
时延产品阈值可给 `latency_avg_us_max`、`latency_max_us_max`，单位均为 µs。
L2 学习帧的发送有独立回执。现场还需核对 DUT FDB、老化时间及测试路径。
停流未确认时预期编排器保留预约并给出现场核查项。
本版 MFR/FRMOL 使用两端口二层单播；应用 RFC 2889 结果时，实际目的 MAC 与
测试端口之外的泛洪须用现场抓包或 DUT 证据复核。

### 厂商 HLTAPI

目录与 HLTAPI 各自使用现场证据。目录证据绑定目录 schema 和已有摘要；HLTAPI 绑定站点、版本、物理映射、配方和组合计数口径。

先在本机 TestCenter 确认三段输入位置对应的 HLT 地址以及 `Port.Location` 读回值。
`--port` 与 `--location` 同时用作校准，禁止推算三段、两段地址间的关系。
两个参数各自使用 `仓库位置=真实值`。固定流量使用隔离、可零丢包转发的端口对。
`verify_hlt.py --help` 会列出参数。以下命令展示参数格式，实际值以现场为准。

```powershell
& $python toolkit/scripts/verify_hlt.py --chassis 192.0.2.10 --recipe traffic `
  --port '1/1/1=1/1' --port '1/1/2=1/2' `
  --location '1/1/1=//192.0.2.10/1/1' --location '1/1/2=//192.0.2.10/1/2' `
  --config './traffic-config.json'
```

`traffic-config.json` 示例。需要验证反向或不同帧头、速率单位、优先级组合时，用该
组合的显式配置重新校准。双向需 `--reverse-config` 且两向 PPS 或百分比不同。
脚本先观察短时试验异步进入 RUNNING，并在未调用 stop 的情况下按时进入 STOPPED。
随后另启试验，观察显式 stop 后的停止状态与计数。任一停止验证失败都不记录新的通过证据。

```json
{
  "l2_encap": "ethernet_ii",
  "l3_protocol": "none",
  "mac_src": "02:00:00:00:00:01",
  "mac_dst": "02:00:00:00:00:02",
  "frame_size": 128,
  "rate_pps": 1000
}
```

基础 IPv6 数据面使用同一固定流或厂商吞吐验证流程，但应独立验证其 profile。
流量配置用 `l2_encap="ethernet_ii"`、`l3_protocol="ipv6"`、`ipv6_src_addr`、
`ipv6_dst_addr` 及 `ipv6_src_mode="fixed"`、`ipv6_dst_mode="fixed"`，继续显式填写 MAC、
帧长及 PPS 或百分比负载。当前只覆盖单向无 VLAN 的基础头。
现场核实 `children-IPv6` 的真实地址字段、实际固定帧长及接收帧长口径，特别检查签名短帧是否
被仪表改变。IPv4 证据不能放行 IPv6。普通用例示例见[IPv6 数据流](../README.md#ipv6-数据流)。

独立 BGP 或 OSPFv2 验证使用单个授权端口，`--recipe bgp|ospf` 与现场邻居 JSON。
另传 `--state-field`、`--ready` 和 `--stopped`。字段和值从 5.18 实际设备核实，
其中 stopped 必须为行政停止状态。脚本核对启动前、对端已建立和停协议后三个阶段。
如果失败，保留命令和原始输出。厂商构建、协议插件或字段值差异需要现场确认。

同会话组合使用 `--recipe bgp_traffic` 或 `ospf_traffic`，给出两端口的地址和读回映射。
参数顺序为发送端口、预期接收端口。现场证据区分方向。传 `--protocol-port`（两端口之一）、协议 `--config`、
`--state-field`、`--ready`、`--stopped` 及 `--traffic-config`。组合校准以逐流计数和
物理端口签名计数互证，保留邻接进入就绪、启流期间、停流后的观察。校准工程吞吐时，
用显式百分比负载配置数据流，再传不同的 `--modified-rate-percent`；校准第二次启停、
同流计数变化及邻接保持。独立协议和独立流量的证据没有组合放行作用。

```powershell
& $python toolkit/scripts/verify_hlt.py --chassis 192.0.2.10 --recipe bgp_traffic `
  --port '1/1/1=1/1' --port '1/1/2=1/2' `
  --location '1/1/1=//192.0.2.10/1/1' --location '1/1/2=//192.0.2.10/1/2' `
  --protocol-port '1/1/1' --config './bgp-peer.json' `
  --state-field 'RouterState' --ready '<实测就绪状态>' --stopped '<实测行政停止状态>' `
  --traffic-config './traffic-percent.json' --modified-rate-percent 2
```

厂商额外协议配方可安装到 `toolkit/recipes/<name>.json`。使用
`--recipe vendor:<name> --protocol-params ./site-params.json` 和单个授权端口映射。
验证调用使用已安装配方，并核对同一设备上的就绪和行政停止字段。通过后记录版本、完整配方步骤、
校准参数和端口映射。日常用例可使用配方约束内的不同参数值。修改配方定义、端口映射或软件版本后，
重新现场验证。字段格式见 [工具包说明](../../toolkit/README.md)。

新增的 `vendor:bgp_ipv4_route_block` 采用两段配置，`--protocol-params` 文件示例：

```json
{
  "config": {
    "local_ip_addr": "198.51.100.1",
    "remote_ip_addr": "198.51.100.2",
    "next_hop_ip": "198.51.100.2",
    "local_router_id": "198.51.100.1",
    "local_as": 65001,
    "remote_as": 65002,
    "netmask": 24
  },
  "route_block": {
    "prefix": "203.0.113.5",
    "next_hop": "198.51.100.1"
  }
}
```

替换为实际邻居和本地路由参数，使用单个授权端口及其真实映射。
验证命令在原 vendor 选项外增加 `--ready '<实测就绪值>' --stopped '<实测行政停止值>'`。
安装定义指定 `BgpRouterConfig.V4RouterState`，不能猜状态枚举。核对两段配置各自返回本次
唯一句柄、邻接建立、停止和释放后才记录通过。此用例只评价仪表侧邻接，DUT 路由另测。
普通 DSH 通过编排入口的一轮能力发现取得完整已安装定义，用 `recipe=vendor`、
`vendor_recipe=<该定义>`、`vendor_params=<上述分组参数>` 准备和运行；无需注册底层工具。

### DHCPv4 高层方法

DHCPv4 新增方法在同一最终现场窗口中单独验证。先确认客户端组句柄直接对应
`Dhcpv4BlockConfig`、其当前结果对象关系及真实空闲枚举，再使用：

```powershell
& $python toolkit/scripts/verify_hlt.py --chassis 192.0.2.10 --recipe dhcpv4 `
  --port '1/1/1=1/1' --location '1/1/1=//192.0.2.10/1/1' `
  --config './dhcp-config.json' --dhcp-results-relation '<已观察到的结果关系>' `
  --dhcp-idle-state '<已观察到的空闲状态>'
```

配置 JSON 为 `mac_addr`、`num_sessions`、`request_rate`、`release_rate` 四项。
结果关系目前只支持 `children-Dhcpv4BlockResults` 或 `resultchild-Targets`，不能凭名称猜选。
脚本要求实际获取、当前计数变化、释放计数增长、全组空闲和端口释放；失败不写 passed。
普通用例的输入示例见[编排说明](../README.md#dhcpv4-地址获取与释放)。
离线先检查 20 客户端、零/部分获取、缺结果、取消及配置中途失败的报告和资源保留。

### 厂商 RFC2544 吞吐序列

先按[厂商吞吐输入示例](../README.md#厂商-rfc2544-吞吐序列)准备用例。
现场校准至少使用两个不同帧长、每帧两个试次；正常跑完一次，再验证活动期间取消。
两个 `--port` 按发送、接收顺序给出。下列参数中的列名和编号基数必须来自真实结果表。

`--config` 是含 `traffic` 与 `settings` 的 JSON，可从已准备的用例直接取出配置步骤，
保持校准输入与展示一致：

```powershell
$caseData = Get-Content './toolkit-case.json' -Raw | ConvertFrom-Json
$configure = $caseData.execution.steps | Where-Object { $_.id -eq 'configure_benchmark' }
@{ traffic = $configure.args.params.attrs; settings = $configure.args.params.settings } |
  ConvertTo-Json -Depth 20 | Set-Content './benchmark-config.json' -Encoding utf8

& $python toolkit/scripts/verify_hlt.py --recipe vendor_rfc2544_throughput `
  --chassis 192.0.2.10 --port '1/1/1=1/1' --port '1/1/2=1/2' `
  --location '1/1/1=//192.0.2.10/1/1' --location '1/1/2=//192.0.2.10/1/2' `
  --config './benchmark-config.json' --timeout 10800 `
  --throughput-column 'frame_size_bytes=<实测帧长列>' `
  --throughput-column 'trial=<实测试次列>' `
  --throughput-column 'throughput_pct=<实测百分比线速列>' `
  --throughput-column 'tx_frames=<实测发送帧列>' `
  --throughput-column 'rx_frames=<实测预期接收口帧列>' `
  --throughput-trial-base 1
```

基数可为 0 或 1，不能照抄示例。核实吞吐单位为百分比线速、接收计数只代表指定目的口，
矩阵逐行对应本次帧长与试次。还需观察 TrafficList 流绑定、逐迭代 L2 学习、RUNNING 到 IDLE、
取消时 TestState 未被强制改成 PASSED，以及两个发生器 STOPPED 后释放。
未给列映射时可保留原始表用于检查，但验证脚本不会写入 passed。
证据绑定该站点、方向、报文类型和搜索模式；普通用例不能自行传入“已验证”的列映射。

### 厂商丢帧率与时延矩阵

输入示例见[厂商负载矩阵](../README.md#厂商负载矩阵)。
这两条路径已通过集中离线回归，以下是尚待执行的现场接入合同。
配置文件仍从 `configure_benchmark` 的 attrs/settings 导出，端口按 TX、RX 顺序传入。
至少使用两个帧长、两个负载、两个试次，核对矩阵维度、逐点实际负载及预期接收口。
现场脚本须显式给足 `--timeout`：它默认只有 60 秒，不继承用例的
`benchmark_timeout_sec`。上面的最小矩阵若每点 10 秒，仅发流就需 80 秒，
还须计入学习、配置和结果收集；可按完整序列预算沿用 `--timeout 10800`。

现场脚本按方法选择 `--recipe vendor_rfc2544_frame_loss` 或 `vendor_rfc2544_latency`，
使用 `--benchmark-column FIELD=OBSERVED_COLUMN` 映射 `frame_size_bytes`、`trial`、
`configured_load_pct`、`offered_load_pct`、`tx_frames`、`rx_frames`，并给出
`--benchmark-trial-base 0|1`。列名必须来自实际结果，负载列必须为线速百分比。
`--offered-tolerance-pp` 是现场核实的实际负载允许偏差，范围 0.001..1 个百分点，
不使用普通用例的产品丢帧门槛代替它。

Latency 另映射 `latency_min`、`latency_avg`、`latency_max`，并用
`--latency-unit ns|us|ms` 明确实际单位。不同 `LatencyType` 的测量口径须在站点验证范围内。
核实本次实际序列参数，正常跑完及活动期间取消均需观察序列空闲、所有发生器 STOPPED 和端口释放。
缺少列、单位、有效时延或完整矩阵时保留原始回执，不写方法的 passed 证据。

若现场 FrameLoss 的完整矩阵因实际丢帧而使序列终态为 `FAILED`，可在已复核该语义的
校准运行中使用 `--frame-loss-completes-failed`。脚本必须实际看到完整矩阵、正丢帧和
该终态才记录此合同；普通用例不能传这个选项来放行错误。原始序列状态仍保留，
测量完整与产品丢帧门槛分别判断。

### 地址缓存容量现场接入

先按[三端口用例](../README.md#三端口地址缓存容量)准备输入。
本方法需要同一广播域内的学习/测试/监测三端口；校准 `--port` 按测试、学习、监测顺序给出，
每个端口均有对应 `--location`。`--recipe` 使用 `vendor_rfc2889_address_caching_capacity`，
`--config` 文件为 `{"settings": 配置步骤里的settings}`。固定设备 MAC 已在用例里展示。
同样须为现场脚本显式设置 `--timeout`，它与用例的 `benchmark_timeout_sec` 分开。
示例的老化时间 300 秒、两个试次，仅计划下限就为 604 秒，不能沿用脚本的 60 秒默认值；
实际预算还要覆盖地址搜索与结果收集。

首次可不提供 `--caching-readback`，保存本次实际 `QueryResult` 表供核对，此时不会写通过记录。
现场再提供结果列和语义 JSON：区分最终容量摘要与逐迭代结果、试次编号、总地址与变化地址
口径、是否包含固定测试地址，确认真实端口角色、老化与学习流程。不可从旧示例猜列名或固定偏移。
单试次且确实只有一条最终摘要的站点可以校准无试次编号的摘要；该合同不能放行多个试次。

`configured_address_scope` 记录配置边界是变化地址数还是含固定地址总数，`address_scope`
记录结果列口径，二者使用 `varying_only / including_fixed`；`fixed_addresses` 是实际校准的偏移。
`generator_counter_scope` 区分 `terminal_snapshot / whole_run`。只有确认全程累计时，才要求结束后
测试口、学习口的计数都为正；尾部快照可能已经清掉学习阶段计数。`sequence_observation`
只作备注，不能代替机器读回的角色与计数。准确字段合同见 `toolkit/src/stc_toolkit/hlt_caching.py`
中的 `caching_readback_valid`，列名与现场语义不得由普通测试 Agent 自行填写来绕过验证。

校准应核实本次 setup 参数、设备的物理端口归属、监测口的测试流泛洪口径，并完成正常结束与
活动期间取消。用户给出的说明或列映射不能代替这些实际观察。有效最终容量可直接采用
已验证的厂商结果合同，不强制要求结果表暴露全部内部搜索轨迹；未知结果含义不得猜测为通过。

程序读取生成流的 MAC 变化方向和预期接收端口，要求监测口没有发送流并观察其发生器计数。
如果生成关系无法确认，会保存本次 `caching-sequence.xml` 供现场检查，并停止进入测试；
这类结构差异需要依据实际 5.18 回执修正，不能补一条“已确认”文字来放行。

### 地址学习速率现场接入

入口示例见[地址学习速率](../README.md#地址学习速率)。本批代码已通过集中离线验收。
使用 `--recipe vendor_rfc2889_address_learning_rate`，三个 `--port` 按测试、学习、监测顺序，
每口都给 `--location`；`--config` 仍为 `{"settings": 配置步骤里的settings}`。
显式给足独立的 `--timeout`，不能沿用60秒默认值去等待含老化和搜索的序列。

`--learning-rate-readback` 指定现场结果合同 JSON，准确字段见 `learning_rate_readback_valid`。
它与缓存容量的合同分开。最终摘要使用 `layout=trial_summary`，逐轮结果使用 `layout=iterations`。
`summary_scope` 区分厂商报告的配置学习档位和实际测得学习帧率：
`vendor_final_configured_learning_fps` / `vendor_final_measured_learning_tx_fps`。
只有一条且确实不含试次编号的最终摘要，可校准 `single_trial_summary=true`，此后仅允许一次试验。

逐轮合同须明确学习口实际发送 fps、测试到学习口的固定地址验证流及各角色泛洪计数。
可用实际 `first_learning_to_last_verification_sec` 列核对老化前验证窗口；没有这个观察就保留
时序未证实状态，不能以失败档位断言 DUT 性能不足。读取实际fps与配置档位是不同事实。
正常完成、中途取消、单地址与变化地址的生成关系分别核实，不用自由文字替代机器回读。

### 全互联工程转发现场接入

输入示例见[多端口全互联转发](../README.md#多端口全互联转发)。本批代码已通过集中离线验收。
`--recipe vendor_rfc2889_forwarding` 使用三个及以上授权端口，每口给 `--port` 和 `--location`。
`--config` 含配置步骤的 `settings` 与 `mac_addresses`；`--forwarding-readback` 指向现场合同，
`--timeout` 按完整帧长、负载、试次及学习时长给足。具体字段以 `forwarding_readback_valid` 为准。

校准映射厂商聚合结果的帧长、试次、意图负载、TX/RX帧、提供fps和转发fps，明确实际发送时窗单位，
并记录实际链路就绪和全双工枚举。没有试次列只放行单试次；没有意图负载列只放行单负载。
多点/多试次合同至少使用两个点/试次，首个负载在0和100%之间，避免单位倍率被边界掩盖。

逐口设备、实际生成的有序路径与预期接收关系由程序读回；不能把StreamBlock对象数当逻辑路径数。
聚合列须与同窗口独立签名计数对账，不能直接借用两端口 `expected_rx_port` 的证据。
专用校准会在独立会话做一个预期接收关系对照：只改变本次一条流的 ExpectedRx，
保留实际目的设备和报文MAC，核对实际接收口和聚合结果。它不改DUT，也不要求人为制造DUT故障。
序列若重置关系或该对照未能区分统计口径，保存具体缺口，不写通过记录。
普通测试没有这个校准修改入口。停止后读取EOT流结果与实时计数采用各自正确刷新方式。

### 特殊目录用例的现场验证

使用目标机箱和两个授权测试端口运行 `toolkit/scripts/verify_api.py --chassis ... --tx ... --rx ...`，
核对所需的对象、命令、结果、流量和清理能力。目录用例填 `catalog_reason`、`ports`、
具体 `steps` 和 `result_ids`。每个 perform 需要声明活动影响，句柄引用本次项目或端口的回执。
需要显式停止的动作填 `starts`、`stop`、`stop_checks`、`stop_targets` 与适用的 `collect`、
`cleanup`。确认只读观测覆盖各目标，状态未知时 verify_api 保留端口和项目。

真机对话中使用 `fake=false, background=true` 进行测试。分别核对 RFC、HLT、
特殊目录的路径选择、运行报告和停止/释放回执，以及缺少证据时的报错。
