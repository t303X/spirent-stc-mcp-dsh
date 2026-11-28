# capabilities/ — TestCenter API 目录（离线生成）

`api_catalog.json` 是 Spirent TestCenter 5.18 本机 Tcl API 的**离线目录**，由
`stc::help` 全量导出后解析得到（不需要机箱）：

| 项目 | 数量 |
|---|---|
| 命令（`stc::perform` / command classes） | 1378 |
| 配置对象类型（configType） | 2033 |
| 可写属性（含类型/枚举值） | 23950 |
| 帮助缺失的条目 | 2（`ExternalDeviceSaveMapping`、`McastGenerateSequencer`） |

每个条目包含：对象名、描述、父/子/关系、可写属性的类型、枚举、默认值和描述，
以及只读属性名。个别老命令的属性没有 `Type:` 行，目录里
`type` 为空，按“未知标量”处理。

## 为什么需要它

目录为内部执行器和独立专家工具面提供语法、类型与关系信息。普通 DSH 通过编排入口
先选 RFC 方法卡，再选厂商高层配方；只有明确的高层缺口才使用具体目录计划。
目录不是普通 Agent 的默认操作入口，也不代表其中所有命令已经验证。

## 协议头目录（`header_catalog.json`）

协议头类（`EthernetII`、`Vlan`、`IPv4`、`Tcp`、`Udp`、OSPF/MPLS 头等）**不在**
`stc::help list configTypes` 的 2033 个类型里，只在运行时用 `stc::help <Class>`
才查得到。因此它们单独导出、单独解析：

| 项目 | 数量 |
|---|---|
| 协议头类 | 30 |
| 可写属性（含类型/枚举值） | 205 |
| 本机查不到的类（跳过） | 11（`Icmpv4`、`Tcp6`、`Udp6`、`BgpV4`、`Ospfv2LsaUpdate`、`Ospfv3Hello`、`IsisLsa`、`DnsQuery`、`HttpRequest`、`RadiusAccessRequest`、`Pw`） |

枚举值形如 `0800 (Internet IP)`，目录同时保留原始值（`values`）和裸代码
（`codes`），所以 `etherType="0800"` 和完整写法都通过校验；`stc::create` 使用的
EthernetII 在 TestCenter 5.18 运行时使用 `srcMac`/`dstMac`，目录采用这两个名称；工具兼容厂商帮助里的 `cSrcMac`/`cDstMac`。

生成方式（同样不需要机箱）：

```bash
python output\_make_header_dump.py
cd "D:\Program Files\...\Spirent TestCenter Application\Tcl\bin"
set "STC_PROBE_LIB_DIR=D:\Program Files\...\Spirent TestCenter Application"
tclsh86.exe D:\DSH_WORK\mcp_dev\output\_dump_headers.tcl > D:\DSH_WORK\mcp_dev\output\headers_raw.txt
cd D:\DSH_WORK\mcp_dev && python scripts\build_header_catalog.py
```

## 重新生成

```bash
# 1) 从本机 TestCenter 导出原始 help 文本（无需机箱）
cd "D:\Program Files\Spirent Communications\Spirent TestCenter 5.18\Spirent TestCenter Application\Tcl\bin"
set "STC_PROBE_LIB_DIR=D:\Program Files\Spirent Communications\Spirent TestCenter 5.18\Spirent TestCenter Application"
tclsh86.exe D:\DSH_WORK\mcp_dev\output\_dump_catalog.tcl > D:\DSH_WORK\mcp_dev\output\api_catalog_raw.txt

# 2) 解析成紧凑 JSON
cd D:\DSH_WORK\mcp_dev
python scripts\build_api_catalog.py output\api_catalog_raw.txt capabilities\api_catalog.json
```

`_dump_catalog.tcl` 是临时探针（在 `output/`，不入库）；导出脚本的等价内容见
`scripts/build_api_catalog.py` 顶部说明。

## 来源与边界

- 数据来自本机安装的 TestCenter 5.18 `stc::help`，不是官方发布的 schema；
  版本升级后需重新导出。
- 目录只描述“API 长什么样”，不代表某条命令已在真机上验证过；通用工具仍受
  `output/api_verification.json` 真机验证闸门控制。
- 当前条目保存已解析的属性描述、默认值、枚举和关系。原始 help 文本不随发布包交付；
  解析元数据仍不能替代状态与结果的现场观察。

## 公开高层资料搜索（2026-11-15）

用户要求自行搜索资料。本轮已实际读取以下厂商来源；它们用于接口研究，不作为 5.18 真机通过记录。

- [TestCenter 当前支持入口](https://www.viavisolutions.com/en-uk/transferring-customers-viavi-service-and-support)：TestCenter 支持资源已迁到 VIAVI。其软件下载链接进入需要 Entitlement ID / Activation ID 的登录页。本轮未登录、未下载或执行安装程序。
- [官方自动化样例库](https://github.com/Viavi-TestCenter/stc-automation-sample-scripts)：提供 Tcl、Python 和 Robot 高层样例，当前分支不是 5.18 版本保证。
- [RFC2544 HLTAPI 示例](https://github.com/Viavi-TestCenter/stc-automation-sample-scripts/blob/master/hltapi-tcl/HLTAPI_RFC2544.tcl)：展示 test_rfc2544_config / control / info，控制使用阻塞 run。未提供可依赖的取消和完整结果字段合同，不能照抄成已验证的自主执行器。
- [DHCPv4 高层示例](https://github.com/Viavi-TestCenter/stc-automation-sample-scripts/blob/master/hltapi-tcl/HLTAPI_DHCPv4_with_traffic.tcl)：支持分阶段配置 DHCP 端口及客户端组、bind、组统计和 release 的研究依据。累计绑定计数不等于当前停止状态。
- [厂商吞吐方法命令示例](https://github.com/Viavi-TestCenter/nfv-solutions/blob/master/testcenter-rfc2544-throughput.py)：展示 Rfc2544SetupThroughputTestCommand、SequencerStart 和 QueryResult。现有 5.18 目录也有这些高层方法命令；接入前仍需明确序列状态、取消、结果列和释放合同。
- [BGP 路由组示例](https://github.com/Viavi-TestCenter/stc-automation-sample-scripts/blob/e32c101589b19de24ca3a1397c73aea2c0e493bd/hltapi-tcl/HLTAPI_ScaleBGP.tcl)和[IGMP 组成员示例](https://github.com/Viavi-TestCenter/stc-automation-sample-scripts/blob/e32c101589b19de24ca3a1397c73aea2c0e493bd/hltapi-tcl/HLTAPI_IGMP_Querier.tcl)：说明多个配置步骤引用先前对象的实际需求，用于命名高层配方扩展。样例里的成功调用不证明 DUT 已学习路由或转发组播。
- [IPv6 流量示例](https://github.com/Viavi-TestCenter/stc-automation-sample-scripts/blob/e32c101589b19de24ca3a1397c73aea2c0e493bd/hltapi-tcl/HLTAPI_PPPox_IPv6_Traffic.tcl)：包含 `l3_protocol=ipv6`、显式 IPv6 源/目的地址字段及仿真端点绑定。它用于下一批报文参数研究，不表示当前所有 IPv6 或 PPPoX 需求已经支持。

### 后续固定厂商方法的新增依据

- [OPNFV 的 RFC2544 实现](https://github.com/opnfv/vswitchperf/blob/master/tools/pkt_gen/testcenter/testcenter-rfc2544-rest.py)及 [RFC2889 实现](https://github.com/opnfv/vswitchperf/blob/master/tools/pkt_gen/testcenter/testcenter-rfc2889-rest.py)在文件头注明 Spirent Communications 作者与 2016–2017 版权、Apache 2.0 许可。它们给出固定 setup 命令与 `QueryResult` 视图名，是实际调用源码；没有复制其执行器或引入其 REST 依赖。
- 版本差异必须按本地目录处理：旧 RFC2544 样例向 FrameLoss、Latency、BackToBack setup 传入 `AcceptableFrameLoss`、`Rate*`、`Resolution` 和 `SearchMode`；本地 5.18 三个命令没有这些参数，只有显式 `LoadList` 等负载输入。不能通过替换吞吐方法名复用全部搜索参数。
- [Spirent iTest 的配置样例](https://github.com/Spirent/iTest-assets/blob/main/Libraries/Test.Equipment/Community/di_STC_RFC_2544/config/quick_rfc2544.xml)包含 FrameLoss config 及展开的序列。Project config、序列内 config、试次/帧长/负载迭代命令分别保存参数；只修改 Project config 并 apply 不足以证明实际序列已改变。本地 `ExpandBenchmarkConfig` 可生成序列，接入时必须核实本次 config、根命令关系和展开后的参数。
- [iTest 执行示例](https://github.com/Spirent/iTest-assets/blob/main/Libraries/Test.Equipment/Community/di_STC_RFC_2544/test_cases/example_RCF2544.fftc)展示序列执行和逐负载数据库读取，但其缩短试验不代表完整 RFC 方法。本项目的工程负载矩阵与 RFC 标记帧时延、RFC9004 实际时序分别表达。

这些来源足以推进固定方法的离线实现；结果表列、单位、实际负载及停止行为仍需独立现场验证。旧源码中的视图名不能代替本次实际结果粒度的验证。

### 地址学习与多端口转发的后续依据

- 同一Spirent作者的[结果消费代码](https://github.com/opnfv/vswitchperf/blob/master/tools/pkt_gen/testcenter/testcenter.py#L194-L249)直接读取学习结果的 `OptimalLearningRate`，以及转发结果的 `ForwardingRate(fps)`、`OfferedLoad(fps)`、`TxSignatureFrameCount`、`RxFrameCount` 等列。这说明既有厂商流程允许聚合结果；不能把未知逐路径列设为正常运行唯一成功条件。字段及聚合/每口口径仍须在5.18独立核实，不直接固化历史列名。
- 该旧消费代码有把TX帧数除提供速率后取整的时窗算法；本项目不复制这种截断，也不复制其缺少字节到位换算的Mbps公式。保留厂商实际测量窗口、单位及原表。
- [RFC2889 §5.8](https://www.rfc-editor.org/rfc/rfc2889.html#section-5.8)规定固定地址数量并改变学习速率；地址学习速率和缓存容量是不同方法。DUT实际老化时间、学习帧与地址数量口径、验证转发和泛洪均需分别保留。
- [VIAVI RFC2889产品说明](https://www.viavisolutions.com/en-us/literature/testcenter-rfc-2889-benchmarking-data-sheets-en.pdf)确认该测试包包含地址学习、转发、全互联与汇总/详细结果。这是产品范围的依据，不是TestCenter 5.18具体列名、序列行为或本项目的真机通过证据。
- [Cisco官方Genie的TestCenter客户端](https://github.com/CiscoTestAutomation/genielibs/blob/main/pkgs/conf-pkg/src/genie/libs/conf/device/spirent/device.py#L486-L497)明确区分EOT流结果与实时结果，读取 `TxStreamBlockResults`、`RxStreamBlockResults` 前刷新结果视图，并沿对象关系拆到具体接收口。这是其原作者实现的调用依据，不是Spirent 5.18的版本保证；本项目不引入Genie/pyATS依赖或复制其框架，仍按本地目录和现场观察核对关系、分页及窗口。

检索线索包括 HLTAPI Command Reference（历史文档编号 DOC10477）与 Programmer's Reference（DOC11103）。截至本记录，未获取可核实为 5.18 的官方完整正文或 HLTAPI SourceCode；不以其他版本或第三方转载替代其版本结论。

[官方 Python 客户端的等待实现](https://github.com/Viavi-TestCenter/py-stcrestclient/blob/26c1c098d9efda98b585a8daab2092ea201cb640/stcrestclient/stchttp.py#L681-L709)
在 sequencer 的状态包含 PAUSE 或 IDLE 时返回，再读取 testState。
因此厂商 wait 返回不能直接判为方法完成；暂停、正常结束、停止回执和发生器实际停止必须分别记录。
本地目录还显示 SequencerStop 默认会将 TestState 改为 PASSED，固定方法 runner 必须显式选择 NO_CHANGE。

现场若出现许可证损坏或 X509 证书错误，可查[厂商证书公告](https://www.viavisolutions.com/en-us/support/knowledge-base/solution/testcenter-product-alert-expiring-license-certificate-upgrade-561-or-run-update-tool-prior-releases)。该页面列明受影响版本/硬件和处理方式；本项目没有执行补丁或升级平台。
