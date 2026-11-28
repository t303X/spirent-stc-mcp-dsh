# 用例 JSON 模板与示例

## 1. 用例 JSON 结构

```json
{
  "case_id": "rfc2544-throughput-10.132.238.189",
  "title": "RFC 2544 吞吐量（零丢包最大速率）",
  "test_type": "rfc2544.throughput",
  "method_id": "rfc2544.throughput",
  "rfc": {"number": "2544", "section": "26.1", "errata": ["422"]},
  "topology": {
    "chassis": "10.132.238.189",
    "tx_port": "1/1/1",
    "rx_ports": ["1/1/2"],
    "dut": "未知 DUT（待补充）"
  },
  "parameters": {
    "frame_sizes_bytes": [64, 128, 256, 512, 1024, 1280, 1518],
    "duration_sec": 10,
    "rate": {"key": "rate_pct", "min": 1, "max": 100, "tolerance_pct": 1.0, "max_rounds": 12},
    "loss_threshold_pct": 0,
    "search": "binary"
  },
  "pass_criteria": {
    "metric": "zero_loss_max_rate",
    "expression": "loss_frames == 0 && stop == confirmed"
  },
  "evidence_fields": ["tx_frames", "rx_frames", "loss_frames", "loss_pct",
                      "generator_state", "stopped", "evidence"],
  "feasibility": "supported",
  "gaps": [],
  "assumptions": ["rate_pct 以端口线速为 100% 基线；端口速率待 native 枚举实现后确认"],
  "steps": [
    "stc_env 确认 backend 与版本",
    "stc_discover(chassis) 取真实端口",
    "stc_reserve(ports=[tx, rx])",
    "对每个帧长：二分搜索 rate_pct，每轮 apply→start→等待→stats→stop",
    "汇总每帧长最大零丢包速率",
    "stc_reserve(action=release)"
  ],
  "execution": {
    "mode": "fake|native",
    "command": "python -m stc_orchestrator run --intent cases/<case_id>.intent.json --fake"
  },
  "source": {"method_card": "orchestrator/catalog/rfc2544.throughput.json", "confidence": 0.92}
}
```

## 2. 映射到 intent JSON（executor 入参）

执行时只需要 `stc_orchestrator.intent.TestIntent` 字段：

```json
{
  "test_type": "rfc2544.throughput",
  "chassis": "10.132.238.189",
  "tx_port": "1/1/1",
  "rx_ports": ["1/1/2"],
  "frame_sizes": [64, 128, 256, 512, 1024, 1280, 1518],
  "duration_sec": 10,
  "rate_key": "rate_pct",
  "rate_min": 1,
  "rate_max": 100,
  "loss_threshold_pct": 0
}
```

## 3. 中文用例文档骨架（`<case_id>.md`）

```markdown
# 用例：RFC 2544 吞吐量

## 目的
验证 DUT 在零丢包条件下的最大转发速率。

## 拓扑假设
机箱 10.132.238.189，tx=1/1/1，rx=1/1/2；DUT 未知（待补充）。

## 参数
| 项 | 值 | 来源 |
|---|---|---|
| 帧长 | 64..1518（7 档） | 方法卡 |
| 速率 | rate_pct ∈ [1,100]，分辨率 1% | 方法卡 |
| 单轮时长 | 10s | 方法卡 |
| 丢包阈值 | 0% | RFC 2544 §26.1 |

## 通过判据
`loss_frames == 0` 且 `stc_stop.stopped == confirmed`。

## 证据字段
tx_frames / rx_frames / loss_frames / loss_pct / generator_state / stopped / evidence。

## 能力缺口
无（throughput 为 supported）。

## 执行
`python -m stc_orchestrator run --intent cases/<case_id>.intent.json --fake`

## 假设与风险
rate_pct 以端口线速为 100%；端口速率枚举 native 未实现。
```

## 4. 自检

- JSON 能被 `intent_from_dict` 校验通过（无未知字段、端口格式正确、duration ∈ (0,86400]）。
- 文档里的每个数值都能在 JSON 或方法卡里找到来源。
- `feasibility != supported` 时 `gaps` 非空。
