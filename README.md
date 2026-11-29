# DSH 的 Spirent TestCenter 测试助手

在 DeepSeek Harness 普通聊天里描述要验证的网络行为。DSH 的 `testcenter` Skill 负责理解需求和追问，一个名为 `stc` 的 MCP 服务调用本机 TestCenter 5.18。当前交付支持离线生成原厂配置，真机性能结论需要实测数据。

普通测试会话一次加载选型说明和完整参数表。助手根据 MCP 的最终回执，用约 5–10 行中文给出端口、关键参数、XML 路径和待测指标。缺少关键条件时一次最多追问三项。

例如，可以说「用演示台架离线配一份吞吐测试，1/1 发到 1/2，64 和 512 字节，从 50% 线速开始，在 10% 到 90% 之间搜索」。如果只说「测下 MAC 学习」，助手应先确认想看转发是否正确、容量还是学习速率。

## 桌面接入

本项目从 Windows 上的 Git 工作副本运行。先安装 64 位 TestCenter 5.18 及其 Automation Tcl、HLTAPI 组件，再建立 Python 3.10 或更高版本的环境。

```powershell
py -3.10 -m venv .venv
.\.venv\Scripts\python -m pip install -e ".[dev]"
```

按[本机运行环境说明](docs/vendor-runtime.md)准备 TclX、tDOM 和 Tcllib。随后在项目根目录执行一次注册。注册脚本将原生 stdio 连接器和 Skill 接入桌面普通聊天，指向当前工作副本。

更新源码或说明后再次运行注册脚本。它会分别检测 Python/Tcl 服务和 Skill 正文、参数表的变化，让桌面加载对应版本。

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

台架及允许使用的端口见 [labs.json](config/labs.json)。演示台架的端口角色由需求指定，每口的物理速率均未知。百分比折算为精确 bps 需要实际端口速率。原厂会话通过 `sth::connect -offline 1` 建立。每次导出在 `output/runs/<run_id>/` 保存请求参数、日志、原厂 XML 和结果回执。普通广播验证逐口核对预期；需要 RFC 2889 广播转发速率时，助手先展示原生计划，确认后才生成配置。

`state=exported` 表示配置已被 TestCenter 接受。离线的 `rows` 为空，`verdict=NOT_EVALUATED`。核对字段、端口绑定和报文头可以发现配置错误；设备的吞吐、收发、丢包及通过条件留待仪表实测。

RFC 2544 支持纯二层或 IPv4 的自定义 VLAN 流、双向收发和学习模式选择。背靠背默认试次时长 10 秒。RFC 2889 转发支持两口、多口全互联和骨干拓扑。学习速率与地址容量按标准方案使用学习、测试、监听三口。原厂离线 XML 导出后，服务从主序列沿 CommandList 核对可执行循环和结果写入命令。[RFC 2889 地址容量与学习方法](https://www.rfc-editor.org/rfc/rfc2889.html#section-5.7)

普通流支持 IPv4/IPv6 组播、IPv4 有限和定向广播。定向广播需给目的前缀长度。全丢包预期用空的 `rx_ports` 配合静默观察口，有应收口时可设 `max_loss_pct`。地址映射、帧长和角色在导出时校验，丢包门槛留待实测。

## 开发与核实

```powershell
.\.venv\Scripts\ruff check .
.\.venv\Scripts\python -m pytest -q
```

测试使用已保存的原厂 XML 核对关键字段，并覆盖真实 MCP stdio、参数边界和取消行为。工作约定见 [AGENTS.md](AGENTS.md)。阶段证据见[离线能力核实](docs/offline-5.18/原厂离线能力核实.pdf)、[单一服务核实报告](docs/stage2/阶段2核实报告.pdf)和[阶段 3–4 验收报告](docs/stage3-4/阶段3-4验收报告.pdf)。

阶段 5 前复核修正了两条历史结论。阶段 2 的监听口样本只把端口写进了未执行的结果循环。阶段 3 的原生广播样本使用了重复的仿真地址。回归测试保留两份原件并要求识别这些问题。当前正确样本见[执行循环中的学习速率监听口](docs/pre-stage5/rfc2889-learning-monitor.xml)和[各端口地址独立的原生广播](docs/pre-stage5/native-2889-broadcast.xml)。

## 待负责人确认的清理清单

| 位置（本机） | 内容及建议 |
| --- | --- |
| 本仓库上一级的 `install.ps1`、`register-dsh-desktop.ps1`、`dsh/`、`python-vendor/`、`DEPLOY.md`、`MANIFEST.sha256` | 属于旧部署包。当前入口为仓内 `scripts/register_dsh.py`。建议随旧包统一归档 |
| `E:\GPT_WORK\运行版本\`、`E:\GPT_WORK\交付\`、`C:\spirent-stc-mcp` | 旧运行副本、候选目录、ZIP 与安装树。保留指定的 TestCenter518-R9，其他逐项确认后再处理 |
| 两个工作区 `MCP_Dev` 下的部署 ZIP、`E:\DSH_WORK\MCP_Dev\spirent-dsh-deploy-20261127` | 原始交接材料，建议保留来源副本。TestCenter 5.18 安装程序另作安装介质保留 |
| 工作区与外层部署目录的 `.ruff_cache`、本仓的 `.pytest_cache`、`__pycache__` | 可重建缓存，建议批准后清理 |
| 本仓 `output/retired-*`、`output/tc-*`、旧工具探针目录 | 前者含历史残留，先核对证据。临时会话目录仅在关联进程结束后清理 |
| `E:\GPT_WORK\src\spirent_mcp\vendor`、`E:\DSH_WORK\MCP_Dev\_diag`、外层部署目录的 `output/` | 源码树外的 Tcl 残件、旧桌面诊断脚本和审计记录。先核对来源，再决定归档或清理 |
| 本仓 `docs/` 和 `output/runs/` | 前者含测试样本与阶段报告，后者含逐次真实运行证据，保留并另议留存期 |
