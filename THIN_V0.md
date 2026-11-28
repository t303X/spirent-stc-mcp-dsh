# THIN V0 — Spirent TestCenter MCP（给实现 agent）

## 是什么

一个 **stdio MCP server**，把 Spirent TestCenter 5.18 的原生 `stc::` 调用暴露成 8 个工具。  
**只做调用接口**：现有 orchestrator 负责计划、执行和报告。thin server 提供调用、设备状态和回执。

不是测试管理平台，不是报告系统，不是 GUI 自动化。

本文件只约束 **8 工具面**。仓库里另有 `orchestrator/`（RFC 方法卡 + 执行/判定/报告）和
`toolkit/`（通用对象模型逃生舱，16 工具，边界见 `CAPABILITIES.md` §4.5）；它们不改变这里的
工具面，也都不提供 raw Tcl 入口。

## 只做这 8 个工具

| 工具 | 输入 | 输出 |
|---|---|---|
| `stc_env` | 无 | 版本、tclsh/lib 路径、backend |
| `stc_discover` | `chassis` | `session_id`、端口、license |
| `stc_reserve` | `session_id`、`ports`、`action=reserve\|release` | 预约状态；流量 RUNNING 时 release 返回 `E_TRAFFIC_RUNNING` |
| `stc_apply` | `session_id`、`flows`（每条含 name/tx_port/rx_ports/速率三选一，可选 `frame_size_bytes`、`src_mac`、`dst_mac`、`vlan_id`、`src_ip`、`dst_ip`、`ip_ttl`） | `traffic_id` |
| `stc_start` | `traffic_id`、`duration_sec`、`capture_ports=None`、`burst_size=None`（可选，按帧数发一个突发） | 启动状态；抓包启动回执；突发回执 |
| `stc_stop` | `traffic_id` | `stopped: confirmed\|unconfirmed`；抓包文件/包数（若启动时开了抓包） |
| `stc_stats` | `traffic_id` | 原始计数（tx/rx/loss）+ 逐端口计数（`per_port`，端口级、非流级，未知方向计数为 `null`；`per_port_level`/`per_port_unmapped` 标明口径与未映射句柄数）+ 可选时延/抖动（latency_*_us / jitter_*_us，仅仪表提供时），以及已现场验证的 `per_flow` 流与实际收发口关联计数及仪表时长 |
| `stc_panic` | `session_id`、`release_ports=false` | 停流/释放结果、人工步骤 |

硬规则：
- 速率必须显式三选一：`rate_pct` / `rate_fps` / `rate_l2_bps`；**绝不默认 10%**。
- flow 的 `dst_mac` 缺省时 thin 层仍按广播处理（历史默认），但这是**泛洪语义**、不等于单播 FDB 转发；orchestrator 的 `prepare` 会把目的 MAC 作为必答项，广播必须由需求方显式选择。
- 原生 RFC 测量以预期接收端口收到的逐流计数为证据，按现场校准放行。端口总数用于诊断。
- `stc_stop` 只有观测到 `Generator.State == STOPPED` 才返回 `confirmed`，否则 `unconfirmed`，不猜。
- 不暴露 raw Tcl；用户字符串不拼进 Tcl。
- 没在真机验证过的命令返回 `E_NOT_IMPLEMENTED` + 缺失证据，不伪造成功。
- 抓包只发生在 `stc_start(capture_ports=…)` → `stc_stop` 窗口内，PCAP 落到 `output/captures/`；fake 抓包标记 `source=fake`，native 抓包同样受真机验证门控。

## 复用，不要重写

| 已有资产 | 用途 |
|---|---|
| `src/spirent_mcp/bridge/` | 长驻 tclsh、帧协议、超时、崩溃重启 |
| `src/spirent_mcp/backends/fake.py` | 离线测试 |
| `src/spirent_mcp/config.py` | 配置加载 |
| `src/spirent_mcp/core/errors.py` | 错误信封 |
| `src/spirent_mcp/core/safety.py` | 脱敏/路径沙箱 |
| `src/spirent_mcp/server.py` 的 `_guard` | 审计、异常转信封 |
| `tests/conftest.py` | 现有夹具 |

不要新增：第二套 server、第二个配置解析器、第二套 JSON-RPC/传输、自己的重试/日志框架、plan/job/results 层。  
一个操作只放一份 Tcl 片段在 `backends/tcl_scripts/`；一个速率校验 helper；一个内存 session 表。

## 编程规范

- Python 3.10，依赖只用 `mcp[cli]<2`（**不要升 2.x**；FastMCP 从 `mcp.server.fastmcp` 导入）、pytest、stdlib。
- PEP 8 + Google Python Style；4 空格、类型注解、简短 docstring；用 `ruff check`。
- **stdio server 绝不 `print` 到 stdout**；日志走 stderr 或文件。
- 一个工具一个函数；不要 service/repository/adapter 多层包装；不要重复实现已有 helper。
- 异常只捕获具体类型；工具内返回可读错误，不让进程崩。
- 测试：pytest + fake backend，不连机箱；每个工具至少 1 个用例 + 1 条 fake 端到端。

## 先读 / 加载

- 若客户端有 skill：加载 `mcp-builder`。
- MCP 官方构建指南：https://modelcontextprotocol.io/docs/develop/build-server
- MCP Python SDK：https://github.com/modelcontextprotocol/python-sdk
- Anthropic Skills（含 mcp-builder）：https://github.com/anthropics/skills
- Google Python Style Guide：https://google.github.io/styleguide/pyguide.html
- Ruff：https://docs.astral.sh/ruff/

## 验收

- `python -m pytest -q` 全绿；`ruff check` 通过。
- stdio 客户端只看到上述 8 个工具。
- fake 端到端：discover → reserve → apply → start → stats → stop → release。
- 不连机箱；`stc_stop` 的 unconfirmed 路径有测试。
- 代码里没有第二套 bridge/配置/传输/状态机。
