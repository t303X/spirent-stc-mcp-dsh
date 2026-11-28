# 2026-11-15 23:18 版离线对话验收（fake）

- 时间：2026-11-16T00:02:08
- 工作副本：`D:\DSH_WORK\mcp_dev\output\gpt-release-20261115_2318`
- 结果：23/23 项通过

- [PASS] **S0 普通入口工具面** — 6 tools: ['stc_orch_ask', 'stc_orch_list_methods', 'stc_orch_prepare', 'stc_orch_run', 'stc_orch_status', 'stc_orch_stop']
- [PASS] **S1 方法卡与厂商配方** — methods=7 recipes=['bgp', 'bgp/ospf + measurement', 'dhcpv4', 'ospf', 'traffic', 'vendor', 'vendor_rfc2544_frame_loss', 'vendor_rfc2544_latency', 'vendor_rfc2544_throughput', 'vendor_rfc2889_address_caching_capacity', 'vendor_rfc2889_address_learning_rate', 'vendor_rfc2889_forwarding']
- [PASS] **S2 最大转发速率集中澄清** — questions=['chassis', 'dst_mac', 'metric', 'rx_ports', 'tx_port'] metric_options=['throughput', 'frmol', 'mfr']
- [PASS] **S2b MFR 需要显式步长** — remaining=['mfr_step_fps']
- [PASS] **S2c MFR 澄清完成** — complete=True
- [PASS] **S2d MFR 参数进入计划** — metric=mfr step=1000
- [PASS] **S3 固定流量 HLT 预览** — recipe=traffic steps=7
- [PASS] **S3b 协议保持 + 流量组合** — recipe=bgp_traffic error=null
- [PASS] **S3c HLT 用例 DRY-RUN 预览** — status=PLAN_PREVIEW accept=NOT_EVALUATED
- [PASS] **S4 DHCPv4 多客户端** — recipe=dhcpv4 steps=5
- [PASS] **S5 全互联曲线澄清** — questions=['metric'] options=['forwarding_rate_curve', 'throughput', 'frmol', 'mfr']
- [PASS] **S5b 全互联计划保留 20% 与零丢包** — route=hltapi loads=[20.0] topology=full_mesh assertions=[{'ref': ['forwarding_result', 'max_loss_pct'], 'max': 0}]
- [PASS] **S6 地址学习速率参数** — recipe=vendor_rfc2889_address_learning_rate settings={'AgingTime': 300, 'MacAddrCount': 2000, 'InitialLearningRate': 128, 'MinLearningRate': 64, 'MaxLearningRate': 512, 'NumOfTrials': 1, 'FrameSize': 64, 'Resolution': 2}
- [PASS] **S6b 学习速率 DRY-RUN 预览** — status=PLAN_PREVIEW accept=NOT_EVALUATED
- [PASS] **S7 多指标与自定义帧长保留** — frames=[1000] metrics=['throughput', 'latency'] ips=10.1.1.2/10.1.1.1
- [PASS] **S8 未支持附加条件不被吞掉** — route=toolkit protocols=['http', 'bgp'] gap=现有方法未覆盖协议组合：bgp、http
- [PASS] **S9 丢帧率曲线计划** — method=rfc2544.frame_loss_curve
- [PASS] **S10 后台运行启动** — run_id=run-0a78efc91b
- [PASS] **S10b 并发运行拒绝** — error=E_RUN_BUSY
- [PASS] **S10c 后台运行完成** — status=DRY-RUN meas=DRY_RUN accept=NOT_EVALUATED
- [PASS] **S11 过期用例拒绝** — error=E_CASE_STALE
- [PASS] **S12 BGP 高层配方 continuation** — status=needs_input recipe=bgp_ipv4_route_block
- [PASS] **S13 传输失败报告与释放标记** — status=INCONCLUSIVE released=False

全部为 fake 后端，仅验证编排链路与输入合同，不构成 TestCenter 5.18 真机结论。
