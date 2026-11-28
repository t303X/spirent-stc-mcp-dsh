# DSH 的 Spirent TestCenter 测试助手

在 DeepSeek Harness 普通聊天里描述要验证的网络行为。DSH 的 `testcenter` Skill 负责理解需求和追问，一个名为 `stc` 的 MCP 服务调用本机 TestCenter 5.18。当前交付支持离线生成原厂配置，真机性能结论需要实测数据。

例如，可以说「用演示台架离线配一份吞吐测试，1/1 发到 1/2，64 和 512 字节，从 50% 线速开始，在 10% 到 90% 之间搜索」。如果只说「测下 MAC 学习」，助手应先确认想看转发是否正确、容量还是学习速率。

## 桌面接入

本项目从 Windows 上的 Git 工作副本运行。先安装 64 位 TestCenter 5.18 及其 Automation Tcl、HLTAPI 组件，再建立 Python 3.10 或更高版本的环境。

```powershell
py -3.10 -m venv .venv
.\.venv\Scripts\python -m pip install -e ".[dev]"
```

按[本机运行环境说明](docs/vendor-runtime.md)准备 TclX、tDOM 和 Tcllib。随后在项目根目录执行一次注册。注册脚本将原生 stdio 连接器和 Skill 接入桌面普通聊天，指向当前工作副本。

```powershell
.\.venv\Scripts\python -m spirent_mcp.vendor_runtime check
.\.venv\Scripts\python scripts/register_dsh.py
```

## 能做什么

| 需求 | 工具 |
| --- | --- |
| 选择台架、查看方法和参数 | `stc_labs`、`stc_methods` |
| 吞吐、时延、丢帧、背靠背 | `stc_rfc2544` |
| 转发、最大转发、MAC 容量与学习速率 | `stc_rfc2889` |
| 固定负载、普通广播与 VLAN 隔离 | `stc_traffic` |
| BGP、OSPFv2、DHCPv4 仿真配置 | `stc_protocol` |
| 查询、停止单次导出、停止本服务所有活动导出 | `stc_status`、`stc_stop`、`stc_panic` |
| 查询原生 API、预览或确认一个原生配置计划 | `stc_api` |

台架及允许使用的端口见 [labs.json](config/labs.json)。原厂会话通过 `sth::connect -offline 1` 建立。每次导出在 `output/runs/<run_id>/` 保存请求参数、日志、原厂 XML 和结果回执。普通广播验证逐口核对预期；需要 RFC 2889 广播转发速率时，助手先展示原生计划，确认后才生成配置。

`state=exported` 表示配置已被 TestCenter 接受。离线的 `rows` 为空，`verdict=NOT_EVALUATED`。核对字段、端口绑定和报文头可以发现配置错误；设备的吞吐、收发、丢包及通过条件留待仪表实测。

## 开发与核实

```powershell
.\.venv\Scripts\ruff check .
.\.venv\Scripts\python -m pytest -q
```

测试使用已保存的原厂 XML 核对关键字段，并覆盖真实 MCP stdio、参数边界和取消行为。工作约定见 [AGENTS.md](AGENTS.md)。阶段证据见[离线能力核实](docs/offline-5.18/原厂离线能力核实.pdf)、[单一服务核实报告](docs/stage2/阶段2核实报告.pdf)和[阶段 3–4 验收报告](docs/stage3-4/阶段3-4验收报告.pdf)。
