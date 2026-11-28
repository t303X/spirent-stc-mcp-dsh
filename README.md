# mcp_dev — 通用 TestCenter 测试 Agent

## 当前入口 · 阶段 2

本轮验证结果和三份厂商 XML 路径见[一页核实报告](docs/stage2/阶段2核实报告.pdf)。

DSH 桌面通过一个名为 `stc` 的 stdio 服务使用 TestCenter。四个配置工具接收结构化参数，调用本机 5.18 高层接口并导出 XML。每次导出的参数、XML、结果和日志保存在 `output/runs/`。离线会话的性能结论为 `NOT_EVALUATED`。

在这个 Git 工作副本用 Python 3.10 或更高版本建立 `.venv`，运行 `.venv\Scripts\python -m pip install -e .`。按[运行环境说明](docs/vendor-runtime.md)准备 Tcl 扩展，再运行 `.venv\Scripts\python scripts/register_dsh.py` 注册桌面连接。开发时可用 `.venv\Scripts\python scripts/check_stage2.py tagged monitor` 通过真实 MCP 入口复核两项扩展配置。台架端口配置在 `config/labs.json`。

## R9 历史资料

2026-11-28 的产品使用方式、常用台架和第一版停止条件见[产品验收](docs/产品验收.md)。后续工程约定见 [GOAL.md](GOAL.md)。

下述 **771 通过、1 跳过、0 失败** 是 2026-11-15 源码基线的历史记录。
本批已修正 SDK 最低支持版本，并验证真实子进程工作目录；thin 入口按职责拆至289行，八工具合同不变。已包含地址学习速率、
多端口全互联工程转发曲线和已安装高层配方的确定性续接。
最终日志与压缩包见 [handoff.md](handoff.md)；0354 及其他旧交付保留。
已包括需求保留与方法选择、RFC 丢帧曲线、重复突发与时延统计、DHCPv4、基础 IPv6 流量、
厂商吞吐序列、丢帧率/时延负载矩阵、三端口地址缓存容量与学习速率、
全互联工程转发曲线和多阶段命名 HLT 配方。
目标 DSH 与 TestCenter 5.18 现场验收仍待执行；
完整标准和协议覆盖的剩余项见 [能力范围](CAPABILITIES.md)，不以离线结果代替真机结论。

## DSH 正常使用入口

普通测试会话按 [DSH 安装与验收](orchestrator/dsh-adapter/README.md) 注册 `stc-orchestrator`。下文的 thin 安装与注册说明供编排器内部执行和专家开发入口使用。

本项目由 DSH 编排入口、orchestrator、厂商高层 API 与内部 thin MCP 组成。默认从需求直接完成测试与报告，方法选择遵循 RFC 模板 → 高层 API → 特殊目录操作。当前实现范围见 [CAPABILITIES.md](CAPABILITIES.md)。

下面说明内部 **thin stdio MCP server**：它为 Spirent TestCenter 5.18 提供 8 个调用原语。
The orchestrator selects and executes test methods. The thin server handles device calls, state and receipts.
No test plans, no verdicts, no reports, no job persistence.

- Contract: [`THIN_V0.md`](THIN_V0.md)
- Engineering rules: [`AGENTS.md`](AGENTS.md)

## The 8 tools

| Tool | Input | Output |
|---|---|---|
| `stc_env` | — | server version, backend, tclsh/lib paths, readiness |
| `stc_discover` | `chassis` | `session_id`, ports, licenses |
| `stc_reserve` | `session_id`, `ports`, `action=reserve\|release` | reservation state; release refuses while traffic is RUNNING (`E_TRAFFIC_RUNNING`) |
| `stc_apply` | `session_id`, `flows` (per flow: name/tx_port/rx_ports + one rate field; optional `frame_size_bytes`, `src_mac`, `dst_mac`, `vlan_id`, `src_ip`, `dst_ip`, `ip_ttl`) | `traffic_id` |
| `stc_start` | `traffic_id`, `duration_sec`, `capture_ports=None`, `burst_size=None` (optional burst) | start state + capture/burst acknowledgement |
| `stc_stop` | `traffic_id` | `stopped: confirmed\|unconfirmed` + evidence + capture files/count |
| `stc_stats` | `traffic_id` | raw counters (`tx_frames` / `rx_frames` / `loss_frames`) + per-port counters (`per_port`, port-level with `per_port_level` / `per_port_unmapped`) + optional `latency_*_us` / `jitter_*_us` |
| `stc_panic` | `session_id`, `release_ports=false` | stop/release result + manual steps |

The 8-tool server exposes nothing else: no raw Tcl tool, no "execute arbitrary string" entry point. The optional `toolkit/` package is a separate MCP server (see below) and keeps its own catalog + gate.

## Requirements

- Python 3.10+
- `mcp[cli]>=1.30,<2` (minimum supported and tested SDK is 1.30.0, with FastMCP from `mcp.server.fastmcp`)
- For **native** mode only: Spirent TestCenter 5.18 with `tclsh86.exe` and its Tcl
  library directory. Fake mode needs neither.

## Install and run

```bash
python -m pip install -e ".[dev]"   # runtime + pytest/ruff
python -m spirent_mcp               # stdio MCP server
```

Or register the console script / module in an MCP client (stdio transport):

```json
{
  "mcpServers": {
    "spirent-stc": {
      "command": "python",
      "args": ["-m", "spirent_mcp"],
      "env": { "STC_BACKEND": "fake" }
    }
  }
}
```

## Backends

- **`fake`** (default): deterministic offline state machine. Use it to develop the
  client and run the test suite. Default ports are `1/1/1` and `1/1/2`; any
  hostname/IPv4-looking chassis string is accepted.
- **`native`**: real `tclsh` bridge to TestCenter 5.18. Bootstrap
  (path checks, bridge start, `stc::get system1 -version`, `stc::connect`) plus the
  full operation layer (`inventory`, `licenses`, `reserve`, `release`, `apply`,
  `start`, `stop`, `stats`, `panic`) is implemented from the offline Tcl API and the
  shipped sample scripts. Because those fragments were never observed on a live
  chassis, each operation stays behind a verification gate: without an entry in
  `output/native_verification.json` it returns `E_NOT_IMPLEMENTED` together with the
  exact missing evidence. Inside an approved chassis window run
  `python scripts/verify_native.py` to record the observed operations; `panic`
  always attempts the real stop and reports the observed generator states. The
  server never fakes success.
- **Latency and jitter (native)**: `stc_stats` subscribes `RxStreamSummaryResults`
  and returns `latency_avg_us` / `latency_min_us` / `latency_max_us` and
  `jitter_avg_us` / `jitter_min_us` / `jitter_max_us` (microseconds) when the
  instrument reports them; they stay `null` until the first received frame. The
  fake backend simulates deterministic latency/jitter (`FakeScenario.latency_us`).
  This is raw measurement only — RFC 2544 §26.2 (throughput first, then a ≥120 s
  run with a timestamp at 60 s) is not automated by the thin server.

## Configuration

Environment variables override `config.json` (optional, keys are the same names);
`config.json` overrides built-in defaults.

| Variable | Meaning | Default |
|---|---|---|
| `STC_BACKEND` | `fake` or `native` | `fake` |
| `STC_TCLSH` | path to `tclsh86.exe` | TestCenter 5.18 install path |
| `STC_TCL_LIB_DIR` | TestCenter Tcl library dir | TestCenter 5.18 install dir |
| `STC_DEVICE` | default chassis | lab default |
| `STC_PORT_ALLOWLIST` | comma-separated allowed ports; empty allows all | empty |
| `STC_OUTPUT_DIR` | output directory (sandbox root) | `output` |

## Safety rules (enforced, not advisory)

- **Rate is explicit**: every flow must set exactly one of `rate_pct` /
  `rate_fps` / `rate_l2_bps`. There is no default and no implicit 10%.
- **Stop is evidence-based**: `stc_stop` returns `confirmed` only when
  `Generator.State == STOPPED` was observed; otherwise it returns `unconfirmed`
  plus the manual steps to take. It never guesses.
- **Capture is scoped and honest**: capture runs only between
  `stc_start(capture_ports=…)` and `stc_stop`; PCAP files land in
  `output/captures/`. Fake captures are labelled `source=fake`; native capture is
  gated on real-chassis verification like every other native operation.
- **Panic is stop-only by default**: `stc_panic` stops traffic and keeps port
  reservations; pass `release_ports=true` to release them too.
- **No raw Tcl**: ports are validated against `^\d+/\d+/\d+$`, chassis names
  against a hostname/IPv4 pattern, flows against a fixed key whitelist, before
  anything reaches the backend.
- **Errors are JSON envelopes**: `{"ok": false, "envelope_version": "1.0",
  "stage": ..., "error": {"code", "message", "next_actions", ...}}` — tools do
  not raise stack traces to the client.

## Tests

```bash
python scripts/test_all.py   # all three suites: thin / orchestrator / toolkit
python -m pytest             # thin MCP server suite only
ruff check .                 # style (dev extra)
```

All tests are offline: fake backend, stub Tcl bridge, no chassis, no network.

## Layout

```text
src/spirent_mcp/
├── server.py          # the only tool surface: 8 @mcp.tool() functions
├── config.py          # single config entry point
├── bridge/            # reusable tclsh process + frame protocol
├── backends/
│   ├── base.py        # thin Backend protocol
│   ├── fake.py        # offline state machine (tests/dev)
│   ├── native_tcl.py  # real stc:: calls behind the verification gate
│   ├── native_support.py  # Tcl literals, evidence texts, manual steps
│   └── tcl_scripts/   # one Tcl fragment per native operation
└── core/
    ├── errors.py      # error envelope
    ├── safety.py      # port/chassis validation
    └── flows.py       # flow/rate validation (single source of truth)
scripts/probe_env.py   # offline environment check
scripts/test_all.py    # run thin + orchestrator + toolkit suites in one command
scripts/verify_native.py  # chassis-window run; writes output/native_verification.json
tests/                 # pytest suite (fake backend + stub bridge only)
```

## Orchestration layer (`orchestrator/`)

This repo also contains a **separate** package that sits above the MCP server:
RFC method cards → executable plan → evidence → verdict → Chinese report.
It uses MCP SDK stdio clients for thin, internal HLTAPI and scoped toolkit calls.
It never imports `spirent_mcp` or toolkit internals.

- `orchestrator/README.md` — quick start: `ask` (澄清问题) → `prepare` (用例/方法/拓扑) → `run --fake` / `--dry-run`; intent JSON; verdict semantics
- `orchestrator/catalog/` — 7 RFC method cards (`rfc2544.throughput` / `rfc2544.frame_loss_rate` / `rfc2544.frame_loss_curve` / `rfc2544.latency` / `rfc2544.back_to_back` / `rfc2889.forwarding_rate` supported; `rfc2889.address_caching_capacity` partial; only supported cards are executable)
- `orchestrator/skills/` — `net-perf-testcase`, `net-perf-topology`, `net-perf-report`
- `orchestrator/agents/` — optional role prompts for development and review
- `orchestrator/dsh-adapter/` — DSH wiring (MCP config row + optional bundle skeleton)
- `GOAL.md` — current goal and completion criteria; `VISION.md` preserves earlier architecture discussion

The normal DSH session chooses an executable RFC template first, then a VIAVI
HLTAPI recipe. It uses the catalog when the requested feature needs specific
object operations and the plan documents the gap in the higher-level methods.
The ordinary connector can run all three routes through the same six tools. An installed named HLTAPI
recipe can extend protocol support after site verification; see the toolkit guide.

For “最大转发速率”, clarify zero-loss throughput, FRMOL at observed maximum
offered load, or MFR with an FPS step. Two-port reciprocal flows use separate
directional counters, and native FRMOL/MFR use instrument-calibrated trial time.
The reports separate intended load, offered FPS, forwarded FPS and acceptance.

Built-in HLTAPI recipes cover fixed-length traffic with explicit PPS or percentage load,
IPv4 BGP and OSPFv2 adjacency, and a two-port engineering traffic or throughput measurement
while that adjacency remains established in the same session. VLAN, IPv4 and
TCP/UDP test traffic use site-verified option profiles. The toolkit executes
special scoped cases with validated catalog calls, response references, bounded
state waits, raw evidence and stop/cleanup. Unsupported combinations surface a
concrete capability gap. For details and site verification, see the
[DSH guide](orchestrator/dsh-adapter/README.md) and [toolkit guide](toolkit/README.md).

New source additions include the RFC frame-loss curve, DHCPv4 acquisition/release,
and the fixed vendor RFC2544 throughput sequence. Their offline regressions passed
in the integrated test; DSH host and hardware acceptance remain pending.
Current progress and remaining implementation gaps are recorded in `GOAL.md` and `handoff.md`.

The orchestrator can prepare a concrete snapshot and run it in one call.
DSH supplies `fake=false` for a test covered by the user's current authorization.
Use `fake=true` for an offline check. Saved cases carry schema, revision,
and input snapshots. Native runs of a saved case rebuild and check its
execution parameters. Reports separate execution, measurement and product
acceptance. Offline reports do not give a DUT verdict.
### DSH deployment

The normal DSH profile registers only `stc-orchestrator`. The adapter includes
a separate configuration for an expert development profile. See the
[DSH installation and acceptance guide](orchestrator/dsh-adapter/README.md)
for the offline checks and the authorized native smoke run.

### Generic API toolkit (`toolkit/`)

The expert catalog surface is the **escape hatch** for special object operations.
The same package also hosts internal HLTAPI execution used by the higher-level route.
Its expert MCP surface exposes
TestCenter's own object model (connect/disconnect/search/describe/help/examples/create/config/get/
delete/apply/perform/subscribe/results/recipe/lint = 16 tools) and validates every call against the
offline API catalog (`capabilities/api_catalog.json`: 1378 commands, 2033 config types,
23950 writable attributes, each with type/default/description). Values are always rendered as
escaped Tcl literals — there is no raw-Tcl input — and the native tools stay behind a per-capability
verification gate until `toolkit/scripts/verify_api.py` records a real-chassis run in
`output/api_verification.json`: `connect` / `objects` / `commands` / `results` / `traffic` /
`cleanup` each need their own evidence (non-empty results, positive counters, observed
RUNNING/STOPPED, cleanup done), and the file is bound to the catalog's schema + sha256
(`E_UNVERIFIED` / `E_ENV_UNSUPPORTED` otherwise). `stc_api_perform` only reports success when it
observes `COMPLETED` (failed/timeout/unknown → `E_CMD_FAILED` / `E_CMD_TIMEOUT` /
`E_CMD_STATE_UNKNOWN`); `stc_api_results` supports `offset`/`limit` with
`total`/`truncated`/`next_offset`.
`dry_run=true` renders the exact Tcl without connecting, so plans can be reviewed offline.
See `toolkit/README.md`; the catalog is regenerated with `scripts/build_api_catalog.py`.
For recurring jobs the toolkit also ships `stc_api_recipe` (catalog recipes such as IP flow,
per-port stats, capture filter and OSPF router, plus installed named HLT recipes)
and `stc_api_lint` (lifecycle checks for
generated Tcl; every `dry_run` result carries a `lint` list).

Protocol headers (`ethernet:EthernetII`, `ipv4:IPv4`, `tcp:Tcp`, …) are not in
`stc::help list configTypes`; they are dumped separately into
`capabilities/header_catalog.json` (30 classes, 205 writable attributes) and
`stc_api_create`/`stc_api_config` validate their attribute names and enum codes
(EthernetII uses `srcMac`/`dstMac` at runtime and accepts `cSrcMac`/`cDstMac` as aliases).

## Chassis-window runbook

When the lab opens the chassis, verify the operations needed by the intended tests
in the following order. Preserve actual errors and receipts if the 5.18 site differs
from the documented interface; only successful observed capabilities are enabled.

1. `python scripts/probe_env.py --json` — tclsh / package / version sanity.
2. For the native RFC route, run
   `python scripts/verify_native.py --chassis ... --directional --tx ... --rx ...`
   on the authorized direct-connect calibration ports. This records
   thin operations and the correct-destination counter/time contract in
   `output/native_verification.json`.
3. For an HLT route, verify its selected recipe via `toolkit/scripts/verify_hlt.py`,
   using explicit site port mappings and the relevant option profile. The DSH guide
   gives the traffic, protocol, DHCP and vendor benchmark procedures.
4. Only for a needed special catalog route, run
   `python toolkit/scripts/verify_api.py --chassis ... --tx ... --rx ...`.
   The toolkit enables each observed capability group
   in `output/api_verification.json`; this does not replace native or HLT evidence.
5. A small real run (native mode) — prepare the case first, then execute that snapshot:

   ```bat
   set "STC_BACKEND=native"
   python -m stc_orchestrator prepare --requirement orchestrator\examples\requirement-clear.txt --out output\cases\real1
   python -m stc_orchestrator run --case output\cases\real1 --out output\runs\real1
   ```

   A valid native measurement without product thresholds reports `COMPLETED / NOT_EVALUATED`.
   CLI native runs use `--case`. DSH can save the complete authorized requirement and execute its snapshot.
6. On failure keep `report.md` + `evidence.json` (they carry the raw error envelope); fix,
   then re-run only the failed step.

Re-run `scripts/build_api_catalog.py` and `scripts/build_header_catalog.py` after a
TestCenter upgrade.

