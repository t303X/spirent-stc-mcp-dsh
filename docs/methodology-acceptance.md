# TestCenter 5.18 原厂方法包离线验收

2026-12-16 在本机 5.18.0296 对 75 个包逐项核对。61 个端口类包通过同一个服务预览、确认和离线导出，均生成原厂用例 JSON、XML、Word 与回执。另 14 个包只核对安装元数据和资源依赖。未连接机箱、启动协议、发流或执行测试序列。所有导出均为 NOT_EVALUATED。

**如何读表**　端口按元数据次序连续分配，常规使用 offline-demo，两个六口 QoS 包使用 offline-8。按默认设置导出。字段列表示从活动命令及绑定核实的参数数目与本次检查的参数总数。集合或表各按一项统计。同名字段跨包分别计数。原有三项沿用专项核对，其他包使用通用回读。所有值均为配置值。

- 57 个包在本次范围内全部一致。61 个包共核对 3544 项，其中 3540 项匹配。默认值通过不代表所有自定义参数组合均可执行。
- PPPOXRATE 和 PPPOXSCALE 的 IpVersion 为 IPv4。服务器启用映射同时打开 ServerEnableIpv6PppIf 和 ServerEnableIpv6LinkLocalPppIf，与 IPv4 映射冲突。保留原始配置，使用前需核实服务端实际协议栈。
- RFC2889BROADCASTFORWARDING 和 RFC2889BROADCASTLATENCY 的 L2LearningMode 仅关联禁用命令，无法由活动序列验证。要求学习行为时须另核对。

61 个包由服务入口批量验证。另用 DeepSeek Harness 的 TestCenter 模式（opencode-go / deepseek-v4.1-flash / max）独立复测三份自然语言需求。模型分别选中 RFC6349、DSCPQOSV4、RTRSCALEOSPFV2，按预览确认后导出。两口具名端点、三组六口及父包继承均与期望一致，分别核对 11、31、73 项。全部结果为离线配置记录。

[配置接口、选型与核对方法](methodology-5.18.md)

| 原厂键 | 分类 | 端口数 | 匹配字段 | 离线核对 |
|---|---|---:|---:|---|
| `BFD_ISIS_CONVERGENCE` | 路由收敛 | 3 | 69/69 | 通过 |
| `BGPRR_FS4` | 路由反射 | 3 | 136/136 | 通过 |
| `BGPRR_RI4` | 路由反射 | 2 | 45/45 | 通过 |
| `BGPRR_RI6` | 路由反射 | 2 | 49/49 | 通过 |
| `BGPRR_RS4` | 路由反射 | 2 | 44/44 | 通过 |
| `BGPRR_RS6` | 路由反射 | 2 | 49/49 | 通过 |
| `CLOUDSTRESS_BENCHMARK_FIXEDCOUNT` | 云与虚拟化 | — | — | 需要 CloudStress 外部主机和代理，不适用离线端口会话 |
| `CLOUDSTRESS_BENCHMARK_FIXEDLOAD` | 云与虚拟化 | — | — | 需要 CloudStress 外部主机和代理，不适用离线端口会话 |
| `CLOUDSTRESS_CPUBENCHMARK_FIXEDCOUNT` | 云与虚拟化 | — | — | 需要 CloudStress 外部主机和代理，不适用离线端口会话 |
| `CLOUDSTRESS_CPUBENCHMARK_FIXEDLOAD` | 云与虚拟化 | — | — | 需要 CloudStress 外部主机和代理，不适用离线端口会话 |
| `CLOUDSTRESS_MEMORYBENCHMARK_FIXEDCOUNT` | 云与虚拟化 | — | — | 需要 CloudStress 外部主机和代理，不适用离线端口会话 |
| `CLOUDSTRESS_MEMORYBENCHMARK_FIXEDLOAD` | 云与虚拟化 | — | — | 需要 CloudStress 外部主机和代理，不适用离线端口会话 |
| `CLOUDSTRESS_NETWORKBENCHMARK_FIXEDCOUNT` | 云与虚拟化 | — | — | 需要 CloudStress 外部主机和代理，不适用离线端口会话 |
| `CLOUDSTRESS_NETWORKBENCHMARK_FIXEDLOAD` | 云与虚拟化 | — | — | 需要 CloudStress 外部主机和代理，不适用离线端口会话 |
| `CLOUDSTRESS_STORAGEBENCHMARK_FIXEDCOUNT` | 云与虚拟化 | — | — | 需要 CloudStress 外部主机和代理，不适用离线端口会话 |
| `CLOUDSTRESS_STORAGEBENCHMARK_FIXEDLOAD` | 云与虚拟化 | — | — | 需要 CloudStress 外部主机和代理，不适用离线端口会话 |
| `CS_AUTODEPLOY_AGENTS` | 云与虚拟化 | — | — | 需要 CloudStress 外部主机和代理，不适用离线端口会话 |
| `CS_WORKLOAD_CAPACITY` | 云与虚拟化 | — | — | 需要 CloudStress 外部主机和代理，不适用离线端口会话 |
| `DDOS` | 其他专项 | — | — | 专项场景，仅提供目录信息 |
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
| `NFVI_ANALYTICS` | 云与虚拟化 | — | — | 依赖外部 MetricsService，无独立端口配置 |
| `PING_TEST` | 连通性 | 2 | 9/9 | 通过 |
| `PPPOL2TPV2RATE` | 接入协议 | 2 | 55/55 | 通过 |
| `PPPOL2TPV2SCALE` | 接入协议 | 2 | 68/68 | 通过 |
| `PPPOXRATE` | 接入协议 | 2 | 102/103 | 默认映射冲突，IpVersion |
| `PPPOXSCALE` | 接入协议 | 2 | 101/102 | 默认映射冲突，IpVersion |
| `RFC2544BACKTOBACK` | RFC 2544 | 2 | 83/83 | 通过 |
| `RFC2544FRAMELOSS` | RFC 2544 | 2 | 86/86 | 通过 |
| `RFC2544LATENCY` | RFC 2544 | 2 | 81/81 | 通过 |
| `RFC2544THROUGHPUT` | RFC 2544 | 2 | 85/85 | 通过 |
| `RFC2889ADDRCACHECAPACITY` | RFC 2889 | 3 | 32/32 | 通过 |
| `RFC2889ADDRLEARNRATE` | RFC 2889 | 3 | 20/20 | 通过 |
| `RFC2889BROADCASTFORWARDING` | RFC 2889 | 2 | 22/23 | 仅关联禁用命令，L2LearningMode |
| `RFC2889BROADCASTLATENCY` | RFC 2889 | 2 | 18/19 | 仅关联禁用命令，L2LearningMode |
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
