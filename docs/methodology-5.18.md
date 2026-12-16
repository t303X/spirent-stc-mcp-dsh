# TestCenter 5.18 原厂方法包与 30 题选型

2026-12-16 在本机 5.18.0296 清点。共 **75 个方法包、14 类、61 份独立执行序列、14 个继承项**。按题目与方法的关系归类，10 个包与现有基准同类，22 个只覆盖部分要求，21 个可进一步评估，22 个面向专项环境。数量按包统计，不能换算成题目通过率。

- 在 DSH 中说“查第 27 题有关的原厂方法包”或“查 RTRSCALEBGP 与 RTRSCALEOSPFV2 的差别”。`stc_methods(methodology="*")` 列分类，包名精确匹配优先，`#27` 查题目，其他关键词检索名称和限制说明。无参返回四个高层工具和原生配方的能力摘要。请求完整高层参数定义时用 `stc_methods(detail=true)`。
- [逐包索引](../capabilities/methodologies.json)是人工核对过的静态记录。运行 `.venv\Scripts\python scripts/inventory_methodologies.py` 可按本机文件生成 [可筛选清单](../output/verify/methodologies.html)。HTML 含本机绝对链接，只保存在 output 中。换安装目录时使用 `--packages` 指向 Packages 文件夹。
- 读 `C:\ProgramData\Spirent\TestCenter 5.18\Methodology\Packages` 下各包的 `meta.json`，沿 `base_methodology` 找父包，读取对应的 `sequencer.xml`。从主序列沿 `CommandList` 与 `ExpressionCommand` 查迭代器，跳过禁用项及注释。结果包含条件分支，未运行厂商脚本。18 份独立序列含显式二分迭代，11 份含速率迭代，1 份含稳定性回退。其他序列可能另有循环。
- 60 个包的端口占位值重复。查看 `manifest.json` 时需区分参数映射、基包默认值、子包覆盖值与最终配置。包内静态文件无法确认授权、端口绑定、实际执行或指标达标。

## 统一的离线配置入口

[75 包离线验收清单](methodology-acceptance.md)记录按包核对的范围。75 个包可查，74 个包可以预览和离线配置。61 个端口类包包括下文三项专项验证。13 个零端口模板使用空资源列表。DDOS 只读本机安装版本和序列文件是否存在。端口数量和序列是否继承是两个独立属性。

### 选型和参数

对已有 RFC 2544、2889 接口能完整表达的需求，优先直接调用。指定原厂包、希望使用包内流程或高层接口不能覆盖时，先按关键词查 `stc_methods`，再按候选键查本机字段。查询 `"*"` 只列分类、离线计划键及限制，不会把全库参数装进对话。查具体包时按安装的 `meta.json` 返回端口角色和关键默认值。子包通过原厂父模板展开，在导出的 XML 复核父包及覆盖值。

| 想查询的内容 | 调用与主要返回值 |
|---|---|
| 吞吐量基准 | `stc_methods(methodology="RFC 2544 吞吐量")` 在 `routes` 给出 `stc_rfc2544` 的 throughput |
| PPPoE 接入速率 | `stc_methods(methodology="PPPoE 接入速率")` 按关键词交集排序，首项 PPPOXRATE |
| 包的关键默认值 | `stc_methods(methodology="PPPOXRATE")` 给出摘要及 `setting_count`。大型表格简表只列 `column_names` 和默认数据 |
| 指定字段 | `stc_methods(methodology="PPPOXRATE", fields=["TrafficLoad","IpVersion"])` 给出指定字段的完整定义 |
| 完整参数 | `stc_methods(methodology="PPPOXRATE", detail=true)` 展开该包的全部可用字段及表格列定义 |
| FIB 搜索 | `stc_methods(methodology="FIB")` 在 `routes` 指向 `ospf_fib_search` 和固定档验证，包名列表可为空 |

搜索面向包键、标准号和简短主题词。多词用空格分隔。核实测量目标时仍要看用途和限制说明。可生成配置的包以 `offline_plans` 为准。

- `ports` 按原厂端口组顺序填写。可以每组一口，也可按 `default_count` 分配。自定义时填写 `port_groups`，以原厂 property 为键、端口数组为值。各组依次拼接须和 `ports` 完全一致。端口池的 `ordered_tags` 顺序固定，RFC 6349 为 Client、Server，Y.1564 两个端口池包为 West、East。
- 通用包只在 `settings` 传显式覆盖，留空时保留厂商默认，预览需结合查询结果给出具体数值。布尔值和数字按类型输入，集合传数组，表格按 `columns` 的次序传二维数组。只允许已声明的可编辑项，用户脚本、远程执行、账户口令和文件路径没有覆盖入口。
- 确认前检查端口、业务负载、时长、目标与序列。预览的 `parameters.settings` 保存提交参数，`effective_settings` 合并关键默认和显式覆盖。`fixed_settings` 仅展示只读值。`offline_controls` 列出零端口模板的资源限制。确认后从真实的 `SaveAsXml` 配置沿活动命令链回读。显式覆盖留在 `verified_settings` 或 `unverified_settings`，有确定冲突则返回错误。原厂默认按 `verified_default_count`、`unverified_defaults` 和 `different_defaults` 区分，一律保留差异。核对独立清理分支和明确禁用的广播学习开关后，其余未命中项仍待复核。
- 实际验收使用各包原厂默认参数。参数的类型校验和 XML 回读无法证明所有组合均可用。未执行序列，无法据此确认授权、设备性能或实验是否通过。

Methodology 的 XML 核对结论与测试判定分开。只有范围内全部匹配时，`sanity.xml_verification` 为 `verified` 且 `xml_fields_verified=true`。未能核实的字段记为 `partial`，与默认值不一致记为 `mismatch`，冲突优先。显式覆盖确定不符仍报错。查询历史回执时只按已有明细重新汇总，不改写原文件或宣称重新读取过 XML。

以下为六口 DSCP QoS 的 `stc_api` 预览请求。两口接收，两口发送背景负载，另两口发送测试流。保持原厂默认参数。

```json
{
  "action": "plan", "lab": "offline-8", "mode": "offline",
  "plan": {
    "kind": "methodology", "methodology": "DSCPQOSV4",
    "ports": ["1/1", "1/2", "1/3", "1/4", "1/5", "1/6"],
    "settings": {}
  }
}
```

### 13 个零端口模板

使用 `ports=[]`。HLTAPI 5.18 的 `SourceCode/Session.tcl` 第 325 行要求连接时提供端口，即使在离线模式也如此。服务用台架允许的 1/1 初始化本机会话。原厂重新加载模板后，Tcl 和 XML 各自核对测试端口为零。Word 记录外部依赖，不生成物理接线图。

- 10 个 CloudStress 基准包括综合、CPU、内存、网络和存储两种搜索方向。`FIXEDCOUNT` 固定实例数并搜索负载，`FIXEDLOAD` 固定每实例负载并搜索实例数。用包内单行负载表的原厂列名调整数值，例如 `MinCpuLoad`。保留模板标识、主机位置、设备与文件路径等原厂字段，不允许覆盖。
- `CS_AUTODEPLOY_AGENTS` 和 `CS_WORKLOAD_CAPACITY` 分别生成代理部署、工作负载容量的空资源模板。12 个包的主机组均留空，`EnableEotDeleteInstances` 从厂商默认 true 改为 false，禁止重新开启。核对主序列和独立的 `CleanupCommand` 分支。未部署代理或运行工作负载，实测仍需授权的主机、代理和部署资源。
- `NFVI_ANALYTICS` 没有可调测试参数。保留 `MetricsService` 空列表，TestCenter 自动生成本地默认指标对象。核对 InfluxDB 的 localhost 端口 80、Grafana 本地地址、空代理与拓扑、NFVI 结果开关。实测需要指标服务和采集代理。

以下请求使用原厂 CPU 默认负载范围 1%–100%，搜索起点 50%，分辨率 1%，每档 30 秒。主机数未绑定。

```json
{
  "action": "plan", "lab": "offline-demo", "mode": "offline",
  "plan": {
    "kind": "methodology", "methodology": "CLOUDSTRESS_CPUBENCHMARK_FIXEDCOUNT",
    "ports": [], "settings": {}
  }
}
```

本机核查依据包括 HltAPI/SourceCode、HltAPI/SampleScripts 和 SampleScripts，均未发现直接展开 CloudStress 或 NFVI 方法包的高层入口。`capabilities/api_catalog.json` 列出 `RunMethodologyTest`。本服务关闭资源检查和序列启动，沿用各包的 `meta.json` 和父级或本包的 `sequencer.xml`。NFVI 的零端口要求另见原厂包内 `readme.txt`。

### 已有三项专项配置

在 TestCenter 模式中说明要固定什么、搜索什么，以及范围、步长和目标值。以下三份配置都用 `offline-demo` 的 1/1 和 1/2。表中数值是本次验证用例的输入。

| 方法包 | 固定条件 | 原厂搜索范围和步长 | 目标 | 业务流 |
| --- | --- | --- | --- | --- |
| `RTRSCALEBGP` | 西、东各 1 个 IPv4 BGP 邻居 | 每侧 1000–5000 条路由，步长 500 | 每侧 3000 条 | 双向关闭 |
| `DHCPRATE` | 10000 个 DHCPv4 客户端 | 100–1000 次/秒，步长 100 | 500 次/秒 | 10% 线速，30 秒 |
| `DHCPSCALE` | 100 次/秒 | 100–5000 个 DHCPv4 会话，步长 100 | 3000 个 | 100 帧/秒，30 秒 |

DHCP 两个包均启用双向业务流，观测时长须大于 0 秒。DHCPRATE 的 500 次/秒用于判断搜索收敛值，单轮还有独立判据。按本机默认容差，绑定速率最多可比尝试速率低 10%，并须核对绑定数量等条件。

1. 用 `stc_methods(methodology="*")` 看 `offline_plans`，传具体包名查可配置字段、类型对应的默认值及取值范围。BGP 两口依次为西侧、东侧，DHCP 为客户端、仿真服务器。
2. 用 `stc_api` 预览，`request` 示例见下。省略的字段按原厂默认值展开。核对 `parameters`、`steps`、`plan_id`，向用户展示并等待明确确认。
3. 在同一服务提交 `{"action":"confirm","plan_id":"上一步的 ID","confirmed_by_user":true}`。回执列出原厂 `methodology.json`、`config.xml`、`testcase.docx` 路径及 `sanity.verified_settings`。三个包均只支持离线，搜索算法和判定条件沿用原厂序列。

```json
{
  "action": "plan", "lab": "offline-demo", "mode": "offline",
  "plan": {
    "kind": "methodology", "methodology": "DHCPRATE", "ports": ["1/1", "1/2"],
    "settings": {
      "DhcpSessionCount": 10000, "MinRequestRate": 100, "MaxRequestRate": 1000,
      "BenchmarkStabilityIteratorStepValue": 100, "ExpectedSessionRate": 500,
      "TrafficDuration": 30, "TrafficLoad": 10, "TrafficLoadUnit": "Percent (%)",
      "EnableDhcpServerEmulation": true, "EnableTraffic": true
    }
  }
}
```

## OSPFv2 转发容量搜索

第 27 题的撤路测试和容量搜索分开执行。指定单一规模时使用 `stc_protocol` 的 `ospf_fib`。寻找边界时使用 `stc_api` 的 `kind="ospf_fib_search"` 计划。真机按确认的范围执行原厂序列，等待命令绑定两个 Router，保留逐档原厂数据库。这项组合复用已有组件，不增加安装包数量。

- 两个独立网段，入口发流，出口通告 Summary LSA。沿用单档配置的 `ports`、`sessions`、`prefix_start`、`prefix_length`、`metric`、`frame_size` 和总速率 `rate_pps`。搜索下限 `min_routes` 默认 1，上限 `route_count` 由用户确定，精度 1 条。指定每档 `duration_s`，每档计划包数至少覆盖所有前缀。
- 按 `RFC2889ADDRCACHECAPACITY/sequencer.xml` 的 3950、3953、3981、3982、3994、4006 及 `RFC3918AGGMCTHRUPUT` 的网络数量绑定配置原厂迭代器。通过六条属性绑定同步传递当前轮次与候选值，分别设置出口网络数量、入口目的地址循环次数和本轮预期流数。
- 序列内配置每档应用参数、建立邻接（超时 60 秒）、稳定等待（`settle_s` 默认 5 秒）、地址解析、清统计、定时流量、停流后等待 2 秒、保存逐流结果、判定与停止协议。离线阶段只创建命令，序列保持 IDLE。
- 参考 `VSW_TPUT_LATENCY/sequencer.xml` 的 34024 和 `SampleScripts/ProcessingRealtimeResults.tcl`，用原厂 `RunSql` 匹配当前轮的 `TxEotStreamResults.StreamId` 与 `RxEotStreamResults.Comp32`。项目补充逐前缀判据，要求独立流数与预期前缀数一致，每流发帧大于零，预期口收发相等，无丢帧或重复帧。搜索方向由 TestCenter 的 `ObjectIterator` 决定。
- 离线验收输入为 1–5000 条、128 B、10000 pps、每档 10 秒。真机需逐档核对 DUT 的实际 FIB 入表、转发资源和路由收敛，排除聚合、默认路由、残留表项及发流能力不足。所有档位均通过只给出下界。所有档位都失败时需先排查基线。临界档应独立复核。

## 30 题应该选哪条路径

| 题号 | 保留的助手路径 | 原厂包的适用范围 |
| --- | --- | --- |
| 01、02、24 | RFC 2544 吞吐 | `RFC2544THROUGHPUT` 可参照，#02 指定 PCP 5，包内参数表未暴露 PCP。 |
| 03–05 | RFC 2544 时延、丢帧、背靠背 | LATENCY 用平均时延判定。FRAMELOSS 门槛为整数，无法原样输入 0.5%。BACKTOBACK 的 MaxBurstSize 列上限 1000 帧，无法直接验证 5000 帧。 |
| 06–08 | RFC 2889 转发、最大转发 | FORWARDINGRATE 支持成对与骨干，#06 的 fps 门槛独立保留。MFR 默认成对、30 秒，#07 需改四口全网格、60 秒。 |
| 09、10、25 | RFC 2889 地址缓存、地址学习 | ADDRCACHECAPACITY 搜索地址数，ADDRLEARNRATE 搜索学习速率。分清测试、学习、监听口。 |
| 11–13 | 固定流 | VLAN 规模测试侧重 QoS，无法证明端口隔离。单播防泛洪与普通广播按实际应收、静默端口判断。 |
| 14、26 | 三路固定 DSCP 流 | DSCPQOSV4 的 EF、BE、AF 组合不覆盖 CS7、CS4、BE 各 35% 的要求。 |
| 15–18 | 自定义流与观察口 | 组播吞吐不能代替双栈封装。混合速率、0x0806 广播背景流、定向广播与 ACL 静默各按原题配置。 |
| 19–21 | OSPF、BGP、DHCP 仿真与伴随流 | 固定会话和配流保留。搜索邻居数、DHCP 接入速率或规模均会改变测试目标。 |
| 22、23 | 原生配方或对象计划 | BROADCASTFORWARDING 未启用指定初始速率，#22 要保留 50%。#23 指定设备与带标签接口对象。 |
| 27 | 原厂撤路向导、单档逐前缀转发或 OSPFv2 容量搜索 | 区分撤路计时、邻居上限、通告数量和可转发前缀容量，详见下文。 |
| 28 | 已确认的八口错帧过滤配方 | RFC2889EFF 按超短、超长、CRC 分轮。既有导出同样按帧长循环。八口参与和三类同时混发是两项要求。 |
| 29 | HTTP 分阶段负载，另有 IGMPv2 原生配方 | SILVER_PEAK_POC 固定 HTTP 带宽。RFC3918MCLATENCY 测转发时延，IPTV_MULTICHANNEL 能看入组、离组。 |
| 30 | 明确物理速率、时延口径和门槛后用固定流 | Y.1564 的服务速率不能代替物理半线速的精确 bps。 |

## 最有价值的复用点

1. **路由规模**。先验证 `RTRSCALEBGP` 的固定邻居、二分路由数量。父包 `RTR_ROUTE_SCALE/sequencer.xml` 的 SessionCount 和 RouteCount 分别绑定 45801、45817。包默认路由 1000–3000、步长 500，东西向流量和丢流失败判据默认关闭。`manifest.json` 的 MethRouteScaleVerdict 主要比较发送通告计数。OSPFv2 子包继承的是 `RTRSCALE`，只变邻居数。另有 `Methodology/Templates/AllRoutePrefixDist.xml` 的 Summary LSA 模板。要测 FIB，还需避免路由聚合，核对 DUT 实际入表与每档逐前缀转发。
2. **HTTP**。检查 `SILVER_PEAK_POC/manifest.json`、`verify_traffic.py` 与 `Templates/Http_Protocol.xml`。固定 kbps 和至少一次成功事务不能提供连接、并发、事务极限。`STAKCommands/stc_testmethodology.xml` 中的 ObjectIterator 可做二分，能否绑定 App Perf 的输入与结果仍待验证。75 个包中未发现完整 RFC 3511 或 RFC 9411 自动寻峰包。
3. **其他可选包**。广播时延、前向压力、组播吞吐和 TCP 吞吐分别对应 RFC2889BROADCASTLATENCY、RFC2889FP、RFC3918AGGMCTHRUPUT 和 RFC6349。配置 Y.1564 前需要定义服务与 SLA。

## 离线接入边界

已核查本机 `HltAPI/SourceCode/Session.tcl`、`HltAPI/SampleScripts`、`SampleScripts`、`HelpInfo.zip` 和仓库 `capabilities/api_catalog.json`。HLTAPI 负责离线会话，方法包展开使用原厂 `RunMethodologyTest` 的 TestCase JSON 文件入口。服务从 `meta.json` 生成用例，写入离线端口并显式设 `bring_online=false`，关闭资源检查与序列启动。检查端口离线、序列 IDLE，随后 `SaveAsXml`，按端口标签、迭代器、命令绑定和判据逐项回读。未开放通用 Run 命令、外部脚本、远程主机或任意文件输入。

5.18 的 DHCPSCALE 会让两个 IPv6 专用映射覆盖 IPv4 结果开关。生成 IPv4 用例时省去这两个映射，并核对导出序列的 `xDhcpConfigInfo` 取数条件。未修改本机原厂包。BGP 核对的是路由通告和搜索配置。FIB 的实际可转发前缀数、DHCP 的实际绑定速率和容量仍需真机证据。

DSH 验证使用 TestCenter 预设、opencode-go / deepseek-v4.1-flash / max。清单查询会话在 `output/verify/batches/methods-1216-test-*/evidence.json`，三项配置会话在 `output/verify/batches/methcfg-1216-*/evidence.json`。这三项专项验证与原来 30 题分开记录。
