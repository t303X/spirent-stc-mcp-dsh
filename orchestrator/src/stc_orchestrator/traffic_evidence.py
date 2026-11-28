"""Check the offered load in a fixed-frame HLT traffic trial."""
from __future__ import annotations

import math
from typing import Any

from .executor import CURVE_TX_DURATION_REL_TOL


def check_offered_load(receipt: dict, config: dict, stream: str, seconds: float,
                       rate_percent: float | None = None) -> dict[str, Any]:
    """Bind the result to its direction and compare actual TX with the requested trial."""
    measured = dict(receipt)
    attrs = config["attrs"]
    unit = "rate_pps" if "rate_pps" in attrs else "rate_percent"
    target = attrs[unit] if rate_percent is None else rate_percent
    measured.update(requested_duration_sec=seconds, requested_load=target, load_unit=unit)
    tx, raw_rx = receipt.get("tx_frames"), receipt.get("rx_frames")
    duplicates, unique = receipt.get("rx_duplicate_frames"), receipt.get("rx_unique_frames")
    if (not stream or receipt.get("stream") != stream or receipt.get("tx_port") != config["tx"]
            or receipt.get("rx_port") != config["rx"]):
        measured["measurement_gap"] = "统计的流或端口方向与所配置的流不一致"
    elif (any(type(n) is not int for n in (tx, raw_rx, duplicates, unique))
          or not 0 < tx < 2**64 or not 0 <= duplicates <= raw_rx < 2**64
          or not 0 <= unique <= tx or unique != raw_rx - duplicates):
        measured["measurement_gap"] = "缺少一致的逐流发送、接收或重复帧计数"
    else:
        try:
            window = float(receipt["tx_duration_sec"])
            if (isinstance(receipt["tx_duration_sec"], bool) or not math.isfinite(window)
                    or window <= 0):
                raise ValueError
            fps = tx / window
            actual = fps
            if unit == "rate_percent":
                bps = receipt.get("tx_line_bps")
                if type(bps) not in (float, int) or not math.isfinite(bps) or bps <= 0:
                    raise ValueError
                actual = fps * (attrs["frame_size"] + 20) * 8 * 100 / bps
            if not math.isfinite(fps) or not math.isfinite(actual):
                raise ValueError
            measured.update(observed_tx_fps=fps, observed_load=actual)
        except (KeyError, ValueError, TypeError, OverflowError):
            measured["measurement_gap"] = "缺少有效的仪表发送时长或线速读数"
            return measured
        # Use the numeric frame counters for acceptance, never a conflicting summary.
        loss = 100.0 * (tx - unique) / tx
        supplied = receipt.get("loss_pct")
        if (type(supplied) not in (float, int) or not 0 <= supplied <= 100
                or not math.isclose(supplied, loss, abs_tol=1e-9)):
            measured["measurement_gap"] = "上报丢帧率与逐流原始收发计数不一致"
        elif abs(window - seconds) > seconds * CURVE_TX_DURATION_REL_TOL:
            measured["measurement_gap"] = "仪表实际发流时长偏离计划时长超过 2%"
        elif unit == "rate_percent" and actual > 100 + 1e-9:
            measured["measurement_gap"] = "按实际线速换算的发送负载超过物理上限"
        elif abs(actual - target) > target * 0.02:
            measured["measurement_gap"] = "仪表实测发送负载偏离请求负载超过 2%"
        else:
            measured["loss_pct"] = loss
    return measured
