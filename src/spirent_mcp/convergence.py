"""OSPFv2 route withdrawal via the TestCenter routing convergence wizard."""
from __future__ import annotations

import sqlite3
from collections.abc import Callable
from contextlib import closing
from ipaddress import IPv4Address
from pathlib import Path
from typing import Literal
from xml.etree import ElementTree as ET

from pydantic import Field, model_validator

from .benchmark_xml import (
    executable_steps,
    number_fields,
    one_step,
    targets,
    verify,
    verify_active,
    xml_root,
)
from .live_results import _query_mapped_table
from .ospf_routes import OspfRoutes
from .traffic_xml import _attrs, _one, _protocol


class ConvergenceTest(OspfRoutes):
    """OSPFv2 withdrawal. A third port adds a secondary egress."""

    protocol: Literal["ospf_convergence"]
    load_pct: float = Field(default=10, strict=True, gt=0, le=100)
    frame_size: int = Field(default=128, strict=True, ge=64, le=16383)
    max_convergence_sec: int = Field(
        default=70, strict=True, ge=15, le=70, description="Wizard timeout, not a pass criterion"
    )

    @model_validator(mode="after")
    def common_options(self) -> ConvergenceTest:
        if len({(s.area_id, s.network_type) for s in self.sessions}) != 1:
            raise ValueError("The convergence wizard uses one common OSPF area and network type")
        return self


def _check_sequence(root: ET.Element, routers: list[str], stream: str,
                    egress: list[str], timeout: int, live: bool) -> None:
    seq = _one(root.findall("Sequencer"), "Sequencer")
    steps = list(executable_steps(seq))
    disabled = set(seq.get("DisabledCommandList", "").split())
    if any(s.get("id") in disabled for s in steps):
        raise ValueError("Disabled commands in routing convergence sequence")
    setup = one_step(steps, "RoutingConvergenceSetupCommand")
    _attrs(setup, {"TestProtocol": "OSPFV2", "MaxConvergenceTime": timeout,
                   "IngressRouterList": routers[0], "EgressRouterList": routers[1],
                   "SecondaryEgressRouterList": " ".join(routers[2:]), "StreamBlockList": stream})
    start = one_step(steps, "StreamBlockStartCommand")
    stop = one_step(steps, "StreamBlockStopCommand")
    for node in (start, stop):
        _attrs(node, {"StreamBlockList": stream})
    begin = one_step(steps, "DeviceStartCommand")
    verify(begin.get("DeviceList", "").split(), routers, "OSPF router startup")
    wait = _one([s for s in steps if s.get("WaitRouterState") == "PROTOCOL_UP"], "wait up")
    verify(wait.get("ObjectList", "").split(), routers, "OSPF wait")
    inject = [s for s in steps if s.tag == "RoutingConvergenceInjectCommand"]
    verify([s.get("TestType") for s in inject], ["WITHDRAW_ROUTE", "READVERTISE_ROUTE"],
           "withdrawal and restoration")
    samples = one_step(steps, "WaitForDataPlaneSamplesCommand")
    verify(samples.get("ObjectList", "").split(), egress, "sampled ports")
    measure = one_step(steps, "RoutingConvergenceMeasureCommand")
    end = one_step(steps, "DeviceStopCommand")
    verify(end.get("DeviceList", "").split(), routers, "OSPF router shutdown")
    down = _one([s for s in steps if s.get("WaitRouterState") == "PROTOCOL_DOWN"], "wait down")
    verify(down.get("ObjectList", "").split(), routers, "OSPF shutdown wait")
    if live:
        for cmd in (wait, samples, down):
            number_fields(cmd, {"WaitTime": 90})
            _attrs(cmd, {"ErrorOnFailure": "TRUE"})
    order = [begin, wait, start, setup, inject[0], samples, measure, inject[1], stop, end, down]
    positions = [steps.index(s) for s in order]
    verify(positions, sorted(positions), "withdrawal measurement order")


def check_export(path: Path, params: dict, *, live: bool = False) -> dict:
    """Verify the generated devices and active command bindings, not only wizard inputs."""
    root = xml_root(path)
    ids = {e.attrib["id"]: e for e in root.iter() if "id" in e.attrib}
    ports = {"/".join(p.attrib["Location"].split("/")[-2:]): p for p in root.iter("Port")}
    names = params["ports"]
    verify(set(ports), set(names), "convergence ports")
    wizard = _one(list(root.iter("ConvergenceGenParams")), "ConvergenceGenParams")
    length = params["prefix_length"]
    _attrs(wizard, {"TestType": "ROUTE_WITHDRAWAL", "Protocol": "OSPFV2", "IpVersion": "IPV4",
                    "RouteCountPerRouter": params["route_count"],
                    "RouteStartIpv4Addr": params["prefix_start"],
                    "RouteStartIpv4PrefixLength": length,
                    "RouteEndIpv4PrefixLength": length,
                    "RouteIpv4AddrStep": IPv4Address(1 << (32 - length))})
    number_fields(wizard, {"FrameSize": params["frame_size"], "Load": params["load_pct"]})
    routers, networks = [], []
    for i, s in enumerate(params["sessions"]):
        port = ports[s["port"]]
        _, ospf = _protocol(ids, s, port)
        router = _one([r for r in root.iter("Router") if ospf in r], "OSPF router")
        for obj in (port, router, ospf):
            verify_active(obj)
        routers.append(router.attrib["id"])
        if i == 0:
            interface = _one(router.findall("Ipv4If"), "ingress interface")
            verify(targets(ospf, "UsesIf"), [interface.attrib["id"]], "OSPF ingress")
            continue
        lsa = _one(ospf.findall("SummaryLsaBlock"), "Summary LSA")
        # The wizard models a separate ABR behind the egress peer. The peer's
        # own Router LSA has AdvertisingRouterId=null and does not need Abr.
        origin = lsa.attrib["AdvertisingRouterId"]
        abr = _one([r for r in ospf.findall("RouterLsa")
                    if r.get("AdvertisingRouterId") == origin], "Summary LSA advertising router")
        verify_active(abr)
        _attrs(abr, {"Abr": "TRUE"})
        network = _one(lsa.findall("Ipv4NetworkBlock"), "Summary LSA prefix block")
        verify_active(lsa)
        verify_active(network)
        _attrs(network, {"StartIpList": params["prefix_start"],
                         "NetworkCount": params["route_count"],
                         "PrefixLength": length, "AddrIncrement": 1})
        networks.append(network.attrib["id"])
    verify(len(list(root.iter("SummaryLsaBlock"))), len(names) - 1, "advertising routers")
    stream = _one(ports[names[0]].findall("StreamBlock"), "ingress stream")
    verify_active(stream)
    _attrs(stream, {"FixedFrameLength": params["frame_size"], "FrameLengthMode": "FIXED"})
    verify(targets(stream, "SrcBinding"), [interface.attrib["id"]], "traffic source")
    verify(targets(stream, "DstBinding"), networks[:1], "primary advertised destinations")
    receivers = [ports[n].attrib["id"] for n in names[1:]]
    verify(targets(stream, "ExpectedRx"), receivers, "primary and optional backup receivers")
    profile = ids[_one(targets(stream, "AffiliationStreamBlockLoadProfile"), "load profile")]
    _attrs(profile, {"LoadUnit": "PERCENT_LINE_RATE"})
    number_fields(profile, {"Load": params["load_pct"]})
    _check_sequence(
        root, routers, stream.attrib["id"], receivers, params["max_convergence_sec"], live,
    )
    return {
        "verified_scope": ["ports", "ospfv2", "summary_lsa_abr", "summary_lsa_prefixes",
                           "traffic_bindings",
                           "frame_size", "load_pct", "withdraw_measure_readvertise"],
        "traffic_paths": [f"{names[0]} -> {port}" for port in names[1:]],
        "secondary_egress": len(names) == 3,
    }


def _read_measurement(db: Path, params: dict) -> dict:
    """5.18 Results Reporter {Two,Three}PortRoutingConvergenceTestResultsTemplate.rtp."""
    with closing(sqlite3.connect(db.resolve().as_uri() + "?mode=ro", uri=True)) as conn:
        def one(table: str, fields: dict) -> dict:
            rows = _query_mapped_table(conn, table, fields)
            verify(len(rows), 1, table + " rows")
            return rows[0]

        row = one("RoutingConvergenceConfiguration", {
            "TestProtocol": ("protocol", "str"), "TestType": ("test_type", "str"),
            "TestTopology": ("topology", "str"), "NumSimRoutes": ("route_count", "num"),
            "SamplingInterval": ("sampling_interval_ms", "num"),
        })
        row.update(one("StreamBlockInformation", {
            "FrameSize": ("frame_size", "num"), "TxCount": ("tx_frames", "num"),
            "RxCount": ("rx_frames", "num"), "LossCount": ("lost_frames", "num"),
        }))
        verify(row.get("route_count"), params["route_count"], "measured configuration routes")
        verify(row.get("frame_size"), params["frame_size"], "measured configuration frame size")
        if "OSPF" not in row.get("protocol", "").upper():
            raise ValueError(f"Unexpected convergence protocol: {row.get('protocol')}")
        ports = _query_mapped_table(conn, "EgressPortInformation", {
            "Role": ("role", "str"), "InitialRate": ("initial_rate", "num"),
            "FinalRate": ("final_rate", "num"), "FirstLossMsg": ("first_loss_msg", "str"),
            "LastLossMsg": ("last_loss_msg", "str"),
        })
        for port in ports:
            role = port.pop("role").lower()
            row.update({f"{role}_{key}": val for key, val in port.items()})
        # FirstLossTime/LastLossTime are timestamps. Only report route-specific
        # durations produced by the vendor, never a rate-derived estimate.
        details = _query_mapped_table(conn, "DetailedStreamSummary", {
            f"{key}ConvergenceTime": (f"{key.lower()}_convergence_ms", "num")
            for key in ("Min", "Max", "Avg", "Median")
        })
        if details:
            row["measured_routes"] = conn.execute(
                "SELECT COUNT(StreamId) FROM DetailedStreamInformation"
            ).fetchone()[0]
        if min(row.get(k, 0) for k in ("tx_frames", "rx_frames", "primary_initial_rate")) <= 0:
            row["measurement"] = "no_forwarding_baseline"
        elif not row.get("measured_routes") or details[0].get("max_convergence_ms", -1) < 0:
            row["measurement"] = "no_route_specific_timing"
        else:
            verify(len(details), 1, "DetailedStreamSummary rows")
            row.update({key: value for key, value in details[0].items() if value >= 0})
            row["measurement"] = "route_specific"
        return row


def _validation_events(cwd: Path) -> list[str]:
    """5.18 logs setup rejections before the sequencer has a StoppedCommand."""
    events = {}
    for log in cwd.glob("Spirent/TestCenter */Logs/*/bll.log"):
        try:
            with log.open("rb") as fh:
                fh.seek(max(0, log.stat().st_size - 65536))
                lines = fh.read().decode("utf-8", errors="replace").splitlines()
        except OSError:
            continue
        for line in lines:
            if "user.event " in line and " - Invalid " in line:
                events[line.rsplit(" - ", 1)[-1][:200]] = None
    return list(events)[:6]


def run_live(bridge, params: dict, sanity: dict, cwd: Path, job, poll: Callable[[], None]) -> list:
    """Run the wizard-generated sequence, then use its own measurement database."""
    if not cwd or not cwd.is_dir():
        raise RuntimeError("Missing convergence results directory")
    try:
        bridge.eval("stage2_sequencer_live_start", timeout_s=60, start_if_needed=False)
    except Exception as exc:
        errors = _validation_events(cwd)
        if errors:
            raise RuntimeError(f"{exc}: {', '.join(errors)}") from exc
        raise
    poll()
    if job.cancelled:
        return []
    path = bridge.eval("stage2_convergence_result_path", timeout_s=15, start_if_needed=False)
    db = (cwd / path.strip()).resolve()
    if not db.is_relative_to(cwd.resolve()) or not db.is_file():
        raise RuntimeError("No RoutingConvergenceMeasure result database in this run directory")
    sanity["convergence_db"] = db.relative_to(cwd.resolve()).as_posix()
    row = _read_measurement(db, params)
    sanity["traffic_sent"] = row.get("tx_frames", 0) > 0
    return [row]
