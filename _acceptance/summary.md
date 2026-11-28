# 2026-11-15 23:18 版本 · DSH 侧验收摘要

- 被测包：`spirent-stc-mcp_20261115_2318.zip`（1,199,268 B，
  SHA256 `C7C3831F9D041E9785F43AA39AF1CB7B5C401A352E9270C18D23A2F5F59C9E60`）
- 解压副本：`output/gpt-release-20261115_2318`（原仓库与原始 ZIP 均未改动）
- 结论：**离线验收通过；未发现产品缺陷；真机与 DSH 宿主侧验收仍待现场窗口。**

## 1. pytest

命令：`python scripts/test_all.py`（系统 Python 3.10.11，`PYTHONUTF8=1`，无 venv、无网络）

| 套件 | 结果 |
|---|---|
| thin | 118 passed |
| orchestrator | 422 passed |
| toolkit | 232 passed |
| 合计 | **772 passed / 0 failed / 0 error**（exit 0） |

- 首次运行有 1 个失败：`orchestrator/tests/test_mcp_transport.py::test_stdio_dialog_honors_child_cwd`，
  子进程以 `python -I` 启动时找不到 `attrs`。原因在本机环境：`attrs 26.1.0` 只装在
  user site-packages，而 `-I` 会禁用 user site；`jsonschema`/`mcp` 在系统 site-packages。
  把 `attrs`/`attr`/`attrs-26.1.0.dist-info` 复制到系统 site-packages 后通过，不是产品问题。
- 与交付方声明 `771 passed / 1 skipped` 的差异：本机安装了 TestCenter 5.18，
  真实 Tcl 解析检查实际执行而不是 skip，因此多 1 个通过、0 个 skip。
- stdio 子集：`pytest orchestrator/tests/test_mcp_transport.py -k stdio_dialog -v`
  → **5 passed, 4 deselected**（9.31 s）。

## 2. 离线对话验收（独立驱动，经 stdio 调 6 个编排工具）

脚本：`_acceptance/drive_acceptance.py`；证据：`_acceptance/acceptance-evidence.json`、
`_acceptance/acceptance.md`；日志：`_acceptance/run3.log`。

**结果：23/23 场景通过（exit 0）。** 覆盖：

- S0 普通入口恰好 6 个工具（ask/list_methods/prepare/run/status/stop）。
- S1 方法卡 7 张；厂商配方清单包含 traffic/dhcpv4/bgp/ospf/vendor/vendor_rfc2544_*/vendor_rfc2889_*。
- S2「测一下交换机的最大转发速率」一次问清：metric（throughput/frmol/mfr）+ chassis/tx/rx/dst_mac；
  MFR 追加 `mfr_step_fps`；prepare 后 metric=mfr、step=1000 进入计划。
- S3 固定流量 HLT 预览：recipe=traffic、7 步；fake 运行返回 `PLAN_PREVIEW`、
  acceptance=`NOT_EVALUATED`；协议保持+流量组合 recipe=bgp_traffic。
- S4 DHCPv4 多客户端：recipe=dhcpv4、5 步。
- S5 全互联：先澄清 metric（forwarding_rate_curve/throughput/frmol/mfr）；
  计划保留 LoadList=[20.0]、topology=full_mesh、零丢包断言。
- S6 地址学习速率：settings 保留 AgingTime/MacAddrCount/Initial|Min|MaxLearningRate/
  NumOfTrials/FrameSize/Resolution；fake 运行 PLAN_PREVIEW。
- S7 多指标+自定义帧长：throughput+latency 组合、frame_sizes=[1000]、src/dst IP 与
  `requirements` 快照均保留。
- S8 不支持的附加条件不被吞掉：route=toolkit、protocols=[http,bgp]、
  capability_gap=「现有方法未覆盖协议组合：bgp、http」。
- S9 丢帧率曲线：method=rfc2544.frame_loss_curve。
- S10 后台运行：run_id → `E_RUN_BUSY`（并发拒绝）→ 最终 `DRY-RUN`/measurement=DRY_RUN/
  acceptance=NOT_EVALUATED。
- S11 修改已保存用例参数 → `E_CASE_STALE`。
- S12 BGP 高层配方 continuation：`status=needs_input`、
  `vendor_recipe.name=bgp_ipv4_route_block`，参数与修订保留。
- S13 传输失败：`INCONCLUSIVE`、`released=False`，报告持久化。

## 3. 静态检查

脚本：`_acceptance/static_checks.py` → `STATIC_OK`（exit 0）

- Python AST：126 个文件通过（按 `utf-8-sig` 读取；`tests/test_thin_v0.py` 带合法 UTF-8 BOM）。
- JSON：19 个文件通过；YAML：3 个文件通过；JS：1 个文件 `node --check` 通过。
- 工具面：thin=8、orchestrator=6、toolkit=16。
- 本机无 ruff、无网络，未执行 `ruff check .`（交付方声明其静态检查已过，此处不能复现）。

## 4. 未验证项（需现场窗口，禁止当作已通过）

- 真机 TestCenter 5.18：`scripts/probe_env.py --json`（安静窗口重试）、
  `scripts/verify_native.py --directional`、`scripts/verify_hlt.py`（traffic/bgp/ospf/dhcpv4/厂商配方）、
  `toolkit/scripts/verify_api.py`（六组目录闸门）以及真机对话 `fake=false, background=true`。
- 本机 `ping 10.132.238.189` 仍 100% 丢包，真机窗口当前关闭。
- DSH 宿主侧：普通 profile 仅暴露 6 个编排工具的可见性、连接器现场注册与验收，
  需在目标 DSH 环境验证；本机只能验证连接器配置本身。
- 交付方声明中明确的已知缺口：完整 RFC2544 带标签帧时延时间戳、RFC9004 B2B 细节、
  路由学习/安装/收敛依赖、多邻居规模、多对象 DHCP 等。

## 5. 产物

- `_acceptance/run3.log`（对话验收日志）
- `_acceptance/acceptance-evidence.json`、`_acceptance/acceptance.md`
- `_test_all2.log`（pytest 全量日志）
- `_acceptance/static_checks.py`、`_acceptance/drive_acceptance.py`
- 本摘要：`_acceptance/summary.md`
