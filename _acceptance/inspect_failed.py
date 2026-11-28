import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
data = json.loads((ROOT / "_acceptance" / "acceptance-evidence.json").read_text(encoding="utf-8"))
want = {"S1 方法卡与厂商配方", "S2c MFR 参数进入计划", "S4 DHCPv4 高层方法",
        "S5 全互联曲线澄清", "S6 地址学习速率参数", "S7 多指标与自定义帧长保留",
        "S8 未支持附加条件不被吞掉", "S12 BGP 高层发现 continuation"}
for rec in data["records"]:
    if rec["scenario"] not in want:
        continue
    print("=" * 70)
    print(rec["scenario"], "OK=", rec["ok"], "detail=", rec["detail"])
    payload = rec.get("payload")
    if not isinstance(payload, dict):
        print("payload:", payload)
        continue
    # print keys and trimmed values
    for key, value in payload.items():
        text = json.dumps(value, ensure_ascii=False, default=str)
        if len(text) > 1200:
            text = text[:1200] + " …TRUNC"
        print(f"  {key}: {text}")
