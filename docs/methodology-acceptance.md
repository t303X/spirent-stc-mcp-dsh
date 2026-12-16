# TestCenter 5.18 原厂方法包离线验收

2026-12-16 在本机 5.18.0296 核对 75 个包。**74 个包有原厂用例 JSON、XML、Word 和回执，3967 项参数全部匹配。** 其中 17 个包重新离线导出并复测，另 57 份既有文件使用同版代码重新读取。DDOS 已核实本机包版本 1.0.0 及序列文件存在，仅提供目录信息。

| 验收范围 | 本轮证据 | 核对结果 |
|---|---|---|
| PPPoE 接入速率和容量 | 同一组服务端 PPP 开关受两套映射控制。启用服务端时最后写入 IP 版本。前后对比仅两项多余的 IPv6 PPP 开关从开变关 | 205/205 |
| RFC 2889 广播转发和时延 | 原厂默认关闭学习。核对禁用列表、命令绑定及学习启动、停止两个开关。若明确要求开启而导出仍禁用则报错 | 42/42 |
| 12 个 CloudStress / CS 模板 | 零测试端口、空主机组、实例删除关闭。核对主序列和清理分支，含 8 个子包对父模板的覆盖 | 423/423 |
| NFVI_ANALYTICS | 零测试端口，空指标服务列表。原厂自动生成本地默认端点。已核对结果开关、地址、端口、代理和拓扑 | 无可调测试字段 |
| 其余 57 个端口类包 | 重新读取原厂用例及 XML，核对原始请求、端口标签、序列与回执，并检查 Word | 3297/3297 |

**计数范围**　按包分别统计可设置的参数和强制关闭的实例删除开关。集合与表格各算一项，CloudStress 单行负载表按可设置的列计。端口、序列结构、父包继承和 NFVI 固定配置另查，未计入参数总数。

使用 offline-demo，两个六口 QoS 包使用 offline-8。零端口模板只借 1/1 初始化离线会话，最终配置无测试端口。未连接机箱、部署代理、访问外部指标服务、启动协议、执行序列或发流。所有回执均为 NOT_EVALUATED。未验证真机结果或任意自定义组合。

本轮另用 DeepSeek Harness 的 TestCenter 模式（opencode-go / deepseek-v4.1-flash / max）独立复测 CPU 固定实例数、NFVI 指标分析、PPPoE 会话接入速率三份自然语言需求。选型、预览、确认和导出均与计划一致。此前的 RFC6349、DSCPQOSV4 和 RTRSCALEOSPFV2 会话记录仍保留。

[配置方法与输入示例](methodology-5.18.md)

| 原厂键 | 分类 | 端口数 | 匹配字段 | 离线核对 |
|---|---|---:|---:|---|
| `BFD_ISIS_CONVERGENCE` | 路由收敛 | 3 | 69/69 | 通过 |
| `BGPRR_FS4` | 路由反射 | 3 | 136/136 | 通过 |
| `BGPRR_RI4` | 路由反射 | 2 | 45/45 | 通过 |
| `BGPRR_RI6` | 路由反射 | 2 | 49/49 | 通过 |
| `BGPRR_RS4` | 路由反射 | 2 | 44/44 | 通过 |
| `BGPRR_RS6` | 路由反射 | 2 | 49/49 | 通过 |
| `CLOUDSTRESS_BENCHMARK_FIXEDCOUNT` | 云与虚拟化 | 0 | 77/77 | 已核对空主机组和删除开关关闭 |
| `CLOUDSTRESS_BENCHMARK_FIXEDLOAD` | 云与虚拟化 | 0 | 69/69 | 已核对空主机组和删除开关关闭 |
| `CLOUDSTRESS_CPUBENCHMARK_FIXEDCOUNT` | 云与虚拟化 | 0 | 18/18 | 已核对空主机组和删除开关关闭 |
| `CLOUDSTRESS_CPUBENCHMARK_FIXEDLOAD` | 云与虚拟化 | 0 | 19/19 | 已核对空主机组和删除开关关闭 |
| `CLOUDSTRESS_MEMORYBENCHMARK_FIXEDCOUNT` | 云与虚拟化 | 0 | 30/30 | 已核对空主机组和删除开关关闭 |
| `CLOUDSTRESS_MEMORYBENCHMARK_FIXEDLOAD` | 云与虚拟化 | 0 | 30/30 | 已核对空主机组和删除开关关闭 |
| `CLOUDSTRESS_NETWORKBENCHMARK_FIXEDCOUNT` | 云与虚拟化 | 0 | 30/30 | 已核对空主机组和删除开关关闭 |
| `CLOUDSTRESS_NETWORKBENCHMARK_FIXEDLOAD` | 云与虚拟化 | 0 | 30/30 | 已核对空主机组和删除开关关闭 |
| `CLOUDSTRESS_STORAGEBENCHMARK_FIXEDCOUNT` | 云与虚拟化 | 0 | 30/30 | 已核对空主机组和删除开关关闭 |
| `CLOUDSTRESS_STORAGEBENCHMARK_FIXEDLOAD` | 云与虚拟化 | 0 | 30/30 | 已核对空主机组和删除开关关闭 |
| `CS_AUTODEPLOY_AGENTS` | 云与虚拟化 | 0 | 12/12 | 已核对空主机组和删除开关关闭 |
| `CS_WORKLOAD_CAPACITY` | 云与虚拟化 | 0 | 48/48 | 已核对空主机组和删除开关关闭 |
| `DDOS` | 其他专项 | — | — | 已核实 1.0.0 安装信息，未导出 |
| `DHCPPDOPPPOXRATE` | 接入协议 | 2 | 44/44 | 通过 |
| `DHCPPDOPPPOXSCALE` | 接入协议 | 2 | 41/41 | 通过 |
| `DHCPRATE` | 接入协议 | 2 | 11/11 | 通过 |
| `DHCPSCALE` | 接入协议 | 2 | 10/10 | 通过 |
| `DSCPQOSV4` | QoS 与 VLAN | 6 | 31/31 | 通过 |
| `DSCPQOSV6` | QoS 与 VLAN | 6 | 31/31 | 通过 |
| `IEEE8021QOS` | QoS 与 VLAN | 3 | 91/91 | 通过 |
| `IEEE8021VLANSCALE` | QoS 与 VLAN | 2 | 90/90 | 通过 |
| `IPTV_MULTICHANNEL` | 组播与 IPTV | 2 | 48/48 | 通过 |
| `ISIS_CONVERGENCE` | 路由收敛 | 3 | 72/72 | 通过 |
| `ISIS_SR_TE_CONVERGENCE` | 路由收敛 | 4 | 127/127 | 通过 |
| `NFVI_ANALYTICS` | 云与虚拟化 | 0 | 无可调字段 | 已核对结果开关和本地默认端点 |
| `PING_TEST` | 连通性 | 2 | 9/9 | 通过 |
| `PPPOL2TPV2RATE` | 接入协议 | 2 | 55/55 | 通过 |
| `PPPOL2TPV2SCALE` | 接入协议 | 2 | 68/68 | 通过 |
| `PPPOXRATE` | 接入协议 | 2 | 103/103 | 通过 |
| `PPPOXSCALE` | 接入协议 | 2 | 102/102 | 通过 |
| `RFC2544BACKTOBACK` | RFC 2544 | 2 | 83/83 | 通过 |
| `RFC2544FRAMELOSS` | RFC 2544 | 2 | 86/86 | 通过 |
| `RFC2544LATENCY` | RFC 2544 | 2 | 81/81 | 通过 |
| `RFC2544THROUGHPUT` | RFC 2544 | 2 | 85/85 | 通过 |
| `RFC2889ADDRCACHECAPACITY` | RFC 2889 | 3 | 32/32 | 通过 |
| `RFC2889ADDRLEARNRATE` | RFC 2889 | 3 | 20/20 | 通过 |
| `RFC2889BROADCASTFORWARDING` | RFC 2889 | 2 | 23/23 | 通过 |
| `RFC2889BROADCASTLATENCY` | RFC 2889 | 2 | 19/19 | 通过 |
| `RFC2889EFF` | RFC 2889 | 2 | 27/27 | 通过 |
| `RFC2889FORWARDINGRATE` | RFC 2889 | 2 | 25/25 | 通过 |
| `RFC2889FP` | RFC 2889 | 2 | 21/21 | 通过 |
| `RFC2889MFR` | RFC 2889 | 2 | 26/26 | 通过 |
| `RFC3918AGGMCTHRUPUT` | 组播与 IPTV | 3 | 87/87 | 通过 |
| `RFC3918MCLATENCY` | 组播与 IPTV | 3 | 80/80 | 通过 |
| `RFC3918SCGRPFWDMATRIX` | 组播与 IPTV | 3 | 82/82 | 通过 |
| `RFC6349` | TCP 与应用 | 2 | 11/11 | 通过 |
| `RTR_ROUTE_SCALE` | 路由规模 | 2 | 156/156 | 通过 |
| `RTRSCALE` | 路由规模 | 2 | 136/136 | 通过 |
| `RTRSCALEBGP` | 路由规模 | 2 | 17/17 | 通过 |
| `RTRSCALEBGPV6` | 路由规模 | 2 | 99/99 | 通过 |
| `RTRSCALEISIS` | 路由规模 | 2 | 69/69 | 通过 |
| `RTRSCALEISISV6` | 路由规模 | 2 | 81/81 | 通过 |
| `RTRSCALEOSPFV2` | 路由规模 | 2 | 73/73 | 通过 |
| `RTRSCALEOSPFV3` | 路由规模 | 2 | 85/85 | 通过 |
| `SAARATE` | 接入协议 | 2 | 55/55 | 通过 |
| `SAASCALE` | 接入协议 | 2 | 57/57 | 通过 |
| `SILVER_PEAK_POC` | TCP 与应用 | 2 | 5/5 | 通过 |
| `VSW_FLOWSCALE` | 虚拟交换机 | 2 | 87/87 | 通过 |
| `VSW_FLOWSCALE_EXP` | 虚拟交换机 | 2 | 53/53 | 通过 |
| `VSW_IPPLATENCY` | 虚拟交换机 | 2 | 79/79 | 通过 |
| `VSW_IPPLATENCY_EXP` | 虚拟交换机 | 2 | 45/45 | 通过 |
| `VSW_PERFCONS` | 虚拟交换机 | 2 | 88/88 | 通过 |
| `VSW_PERFCONS_EXP` | 虚拟交换机 | 2 | 53/53 | 通过 |
| `VSW_TPUT_LATENCY` | 虚拟交换机 | 2 | 89/89 | 通过 |
| `VSW_TPUT_LATENCY_EXP` | 虚拟交换机 | 2 | 53/53 | 通过 |
| `Y1564CONFIG` | Y.1564 | 2 | 15/15 | 通过 |
| `Y1564PERF` | Y.1564 | 2 | 8/8 | 通过 |
| `Y1564SVCCONF` | Y.1564 | 2 | 13/13 | 通过 |
| `Y1564TEST` | Y.1564 | 2 | 15/15 | 通过 |
