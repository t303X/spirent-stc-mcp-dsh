"""Per-capability verification gates for the generic TestCenter API layer.

The generic layer can issue any catalog command, so each capability group stays
disabled until a real chassis run records evidence.  The evidence file is
written by ``toolkit/scripts/verify_api.py`` and is bound to the catalog dump it
was verified against: a changed catalog invalidates the evidence.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

from spirent_mcp.config import verification_path
from spirent_mcp.core.errors import MCPError

REPO_ROOT = Path(__file__).resolve().parents[3]
CATALOG_FILE = REPO_ROOT / "capabilities" / "api_catalog.json"
VERIFICATION_FILE = verification_path("api_verification.json")
SCHEMA_VERSION = "1.1"

# HLT recipes add their own independent evidence without opening catalog groups.
# Capability groups: a smoke test for one group must not open another.
EVIDENCE: dict[str, str] = {
    "hlt_traffic": "HLTAPI 端口、固定流量、独立停止观测、逐流结果和释放",
    "hlt_bgp": "HLTAPI BGP 建邻、停止状态和释放",
    "hlt_ospf": "HLTAPI OSPFv2 建邻、停止状态和释放",
    "hlt_dhcpv4": "HLTAPI DHCPv4 客户组绑定计数、当前组及会话空闲读回、释放报文和端口释放",
    "hlt_vendor_rfc2544_throughput": (
        "厂商吞吐的两端口有向流绑定、帧长/试次计数矩阵、序列完成和中止后的独立停止回读"),
    "hlt_vendor_rfc2544_frame_loss": (
        "厂商丢帧试次的固定序列、作用域、帧长/负载/试次计数及停止释放"),
    "hlt_vendor_rfc2544_latency": (
        "厂商工程时延试次的固定序列、作用域、负载、时延单位及停止释放"),
    "hlt_vendor_rfc2889_address_caching_capacity": (
        "厂商 RFC2889 三端口角色、学习及老化配置、容量与泛洪计数口径、序列停止与释放"),
    "hlt_vendor_rfc2889_address_learning_rate": (
        "厂商 RFC2889 三端口学习速率搜索、测量表与泛洪口径、序列停止与释放"),
    "hlt_vendor_rfc2889_forwarding": (
        "厂商全互联流绑定、同速全双工、汇总正确出口计数、实际负载和序列停止与释放"),
    "connect": "在真实 TestCenter 5.18 上 stc::connect 成功且能枚举端口",
    "objects": "project→port→streamBlock→协议头→属性配置→stc::apply 全部成功",
    "commands": "通过 perform 执行命令（如 GeneratorStart）并观察到 State 回执",
    "results": "订阅结果并拿到非空 dataset / result handle / 正数帧计数",
    "traffic": "启流后观察到正数计数，停流后观察到 Generator.State=STOPPED",
    "cleanup": "删除 project、释放端口、断开连接全部成功",
}


def verification_path() -> Path:
    """Return the default evidence file path."""
    return VERIFICATION_FILE


_SHA_CACHE: dict[tuple[str, int, int], str] = {}


def catalog_sha256(path: str | Path | None = None) -> str:
    """Hash the API catalog the evidence is bound to (cached per file)."""
    target = Path(path) if path else CATALOG_FILE
    try:
        stat = target.stat()
    except OSError:
        return ""
    key = (str(target), stat.st_mtime_ns, stat.st_size)
    cached = _SHA_CACHE.get(key)
    if cached is not None:
        return cached
    try:
        digest = hashlib.sha256(target.read_bytes()).hexdigest()
    except OSError:
        return ""
    _SHA_CACHE[key] = digest
    return digest


def load_metadata(path: str | Path | None = None) -> dict:
    """Read the full evidence document (empty dict when absent or invalid)."""
    target = Path(path) if path else VERIFICATION_FILE
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def load_verified(path: str | Path | None = None) -> set[str]:
    """Read passed operations from a *fully passed* evidence file.

    A verification run that failed as a whole opens no gate, even when
    some groups passed individually.  Old files without a top-level
    ``status`` are treated as unverified (fail closed).
    """
    metadata = load_metadata(path)
    if metadata.get("status") != "passed":
        return set()
    ops = metadata.get("ops", {})
    return {name for name, info in ops.items()
            if isinstance(info, dict) and info.get("status") == "passed"}


def require_verified(verified: set[str], op: str) -> None:
    """Raise ``E_UNVERIFIED`` when *op* has no real-chassis evidence yet."""
    if op in verified:
        return
    verifier = "verify_hlt.py" if op.startswith("hlt_") else "verify_api.py"
    raise MCPError(
        "E_UNVERIFIED",
        f"通用 API 的 {op} 能力尚未在真机验证，缺少证据：{EVIDENCE.get(op, op)}；"
        f"运行 toolkit/scripts/{verifier} 并通过后写入 {VERIFICATION_FILE}",
        stage="api",
        state_changed="no",
        next_actions=[{"action": f"chassis 窗口运行 {verifier}",
                       "reason": "先拿真机证据，再开放对应能力"}],
    )


def require_catalog_match(metadata: dict, path: str | Path | None = None) -> None:
    """Fail closed when the evidence was produced against another catalog."""
    bound = str((metadata.get("catalog") or {}).get("sha256") or "")
    if not bound:
        raise MCPError(
            "E_UNVERIFIED",
            "验证记录没有绑定 catalog 哈希（旧格式证据），不能启用通用 API 层；"
            "请重新运行 toolkit/scripts/verify_api.py",
            stage="api", state_changed="no")
    current = catalog_sha256(path)
    if current != bound:
        raise MCPError(
            "E_ENV_UNSUPPORTED",
            f"catalog 已变化（验证时 {bound[:12]}，当前 {current[:12] or '缺失'}），"
            "旧证据失效；请重新运行 toolkit/scripts/verify_api.py",
            stage="api", state_changed="no",
            next_actions=[{"action": "重新运行 verify_api.py",
                           "reason": "验证证据必须与当前 catalog 一致"}],
        )
