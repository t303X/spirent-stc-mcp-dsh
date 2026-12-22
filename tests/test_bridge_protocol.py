"""Offline tests of the Tcl frames and lab boundaries."""
import json
import os
import shutil
import subprocess
import sys

import pytest

from spirent_mcp import runs
from spirent_mcp.bridge import protocol
from spirent_mcp.bridge.protocol import Response, ResponseParser, encode_request, encode_response
from spirent_mcp.bridge.tcl_bridge import TclBridge
from spirent_mcp.core.errors import MCPError
from spirent_mcp.core.tcl import tcl_value
from spirent_mcp.vendor_runtime import VendorRuntimeError, discover_runtime


def test_multibyte_frame_lengths_and_fragmented_responses():
    script = "set value 配置\nset value"
    utf8 = script.encode("utf-8")
    assert encode_request(17, script) == f"REQ 17 {len(utf8)}\n".encode() + utf8 + b"\n"

    parser = ResponseParser()
    noise = b"vendor banner\nRES 17 OK ???\n"
    error = "配置失败\n第二行".encode()
    frame = encode_response(17, False, error)
    assert parser.feed(noise + frame[:9]) == []
    assert parser.feed(frame[9:] + encode_response(18, True, b"")) == [
        Response(17, False, error),
        Response(18, True, b""),
    ]
    assert parser.noise == noise


def test_tcl_preserves_literal_and_surfaces_vendor_error():
    tclsh = shutil.which("tclsh")
    if not tclsh:
        try:
            tclsh = str(discover_runtime().tclsh)
        except VendorRuntimeError:
            pytest.skip("Tcl executable unavailable")
    bridge = TclBridge(tclsh, "", env={**os.environ, "STC_DEFER_PACKAGE_LOAD": "1"})
    text = '配置 "$secret" [set touched 1]; path\\file\r\nnext'
    try:
        literal = tcl_value(text)
        assert bridge.eval(f"set touched 0\nset value {literal}") == text.replace("\r\n", " ")
        assert bridge.eval("set touched") == "0"
        with pytest.raises(MCPError, match="配置失败") as error:
            bridge.eval(r'error "配置失败\n第二行"')
        assert error.value.code == "E_TCL_ERROR"
        assert error.value.raw == "ERROR: 配置失败\n第二行"
        assert bridge.eval("expr {2 + 2}") == "4"
    finally:
        bridge.close()


def test_timed_out_eval_kills_process_and_disallows_implicit_reopen(tmp_path, monkeypatch):
    script = tmp_path / "boot.py"
    script.write_text('import sys\nprint("HELLO 1", flush=True)\nsys.stdin.buffer.read()\n')
    popen = subprocess.Popen
    processes = []

    def record(*args, **kwargs):
        process = popen(*args, **kwargs)
        processes.append(process)
        return process

    monkeypatch.setattr(subprocess, "Popen", record)
    bridge = TclBridge(sys.executable, "", boot_path=script)
    try:
        with pytest.raises(MCPError, match="E_TCL_TIMEOUT"):
            bridge.eval("set value 1", timeout_s=0.05)
        (process,) = processes
        assert process.wait(timeout=2) is not None
        with pytest.raises(MCPError, match="Session is closed"):
            bridge.eval("set value 2", start_if_needed=False)
        assert processes == [process]
        assert bridge.start().startswith("HELLO 1")
        assert len(processes) == 2
    finally:
        bridge.close()


def test_validate_lab_rejects_injected_port_or_chassis(monkeypatch):
    assert runs.validate_lab("offline-demo", ["1/1", "1/2"]) == "192.0.2.10"
    with pytest.raises(MCPError, match="E_PORT_NOT_ALLOWLISTED"):
        runs.validate_lab("offline-demo", ["1/1; set touched 1"])
    with pytest.raises(ValueError, match="distinct ports"):
        runs.validate_lab("offline-demo", ["1/1", "1/1"])
    monkeypatch.setattr(runs, "labs", lambda: {
        "offline-demo": {"chassis": "192.0.2.10[set touched 1]", "ports": ["1/1"]},
    })
    with pytest.raises(MCPError, match="E_CHASSIS_INVALID"):
        runs.validate_lab("offline-demo", ["1/1"])


def test_response_parser_resynchronizes_after_unterminated_vendor_output():
    parser = ResponseParser()
    assert parser.feed(b"vendor progress 50% ") == []
    assert parser.feed(encode_response(7, True, b"ok")) == [Response(7, True, b"ok")]
    assert bytes(parser.noise) == b"vendor progress 50% "


def test_response_parser_skips_bogus_res_frame_before_valid_one():
    parser = ResponseParser()
    noise = b"warning: RES 3 BAD payload "
    assert parser.feed(noise + encode_response(9, False, b"bad")) == [
        Response(9, False, b"bad"),
    ]
    assert bytes(parser.noise) == noise


def test_response_parser_rejects_unterminated_line_beyond_pending_limit(monkeypatch):
    monkeypatch.setattr(protocol, "MAX_PENDING", 32)
    parser = ResponseParser()
    assert parser.feed(b"x" * 32) == []
    with pytest.raises(MCPError) as caught:
        parser.feed(b"y")
    assert caught.value.code == "E_TCL_PROTOCOL"
    assert "without a line break" in caught.value.message


def test_live_preflight_checks_availability_again_before_reserving():
    # Pure Tcl only. No vendor package, hardware or network is used.
    tkinter = pytest.importorskip("tkinter")
    tcl = tkinter.Tcl()
    tcl.eval((runs.VENDOR / "session.tcl").read_text(encoding="utf-8"))
    tcl.eval("""
        package provide SpirentTestCenter 5.18
        package provide SpirentHltApi 5.18
        set inventory {
            -children-PhysicalChassisManager manager -children-PhysicalChassis ch
            -children-PhysicalTestModule {otherModule module} -children-PhysicalPortGroup group
            -ActiveProfile Default -ActiveProfileDescription Functional
            -Feature UNICAST_ROUTING -Description Routing -PartNum BPK-1004B
            -SupportedTestModuleList {1 9} -ExpirationDate permanent
            -children-PhysicalPort {otherPort port} -Index 1 -Status MODULE_STATUS_UP
            -GeneratorRunningStatus false -LinkStatus UP -LineSpeedStatus SPEED_100M
            -OwnershipState OWNERSHIP_STATE_AVAILABLE -ReservedByUser FALSE -PeerIsAlive 0
        }
        set outside {}
        set license_reads 0
        set slept 0
        namespace eval stc {
            proc sleep {seconds} {incr ::slept $seconds}
            proc get {obj key} {
                if {$obj in {otherModule otherPort}} {
                    if {$key eq "-Index"} {return 9}
                    lappend ::outside $obj $key
                }
                if {$obj eq "group" && $key eq "-Status" && $::slept in {2 3}} {
                    return MODULE_STATUS_DOWN
                }
                dict get $::inventory $key
            }
            proc perform {cmd args} {
                if {$cmd eq "CSGetBllInfo"} {return {-Connected 1 -Description 127.0.0.1:1}}
                if {$cmd eq "GetChassisLicenseInfo" && $args eq "-Chassis ch"} {
                    incr ::license_reads
                    return {-LicenseType CHASSIS_LICENSE -FeatureList {lic1 lic1}}
                }
            }
        }
        namespace eval sth {proc connect {args} {incr ::reservations}}
        set reservations 0
        set saved $inventory
    """)
    data = json.loads(tcl.eval("stage2_probe_chassis mock 1/1"))
    assert [m["slot"] for m in data["modules"]] == ["1"]
    assert "protocol_licenses" not in data and tcl.eval("set license_reads") == "0"
    scoped = json.loads(tcl.eval("stage2_probe_chassis mock 1/1 inventory {} 1"))
    assert scoped["modules"][0]["active_profile"] == "Default"
    assert scoped["protocol_licenses"]["total_features"] == 1
    license_entry, = scoped["protocol_licenses"]["features"]
    assert license_entry["supported_slots"] == ["1"]
    assert tcl.eval("set reservations") == "0"
    port, = data["ports"]
    assert port["available_for_live"] and port["line_speed_status"] == "SPEED_100M"
    assert "owner_user" not in port and "owner_host" not in port
    tcl.eval("stage2_probe_chassis mock 1/1 reserve")
    with pytest.raises(tkinter.TclError, match="unavailable"):
        tcl.eval("stage2_open mock 1/2 live")
    for key, value in [("-PeerIsAlive", "TRUE"), ("-ReservedByUser", 1),
                       ("-OwnershipState", "UNKNOWN"), ("-Status", "MODULE_STATUS_DOWN"),
                       ("-GeneratorRunningStatus", "TRUE"), ("-GeneratorRunningStatus", ""),
                       ("-PeerIsAlive", "")]:
        tcl.call("dict", "set", "inventory", key, value)
        with pytest.raises(tkinter.TclError, match="unavailable"):
            tcl.eval("stage2_open mock 1/1 live")
        tcl.eval("set inventory $saved")
    peers = runs.literal({"1/1": ["Switch", "Gi1/0/2"]})
    tcl.eval("""
        dict set inventory -PeerIsAlive true
        dict set inventory -PeerChassisId Switch
        dict set inventory -PeerPortId Gi1/0/2
    """)
    port, = json.loads(tcl.eval("stage2_probe_chassis mock 1/1"))["ports"]
    assert not port["available_for_live"] and port["reason"] == "peer_not_registered"
    with pytest.raises(tkinter.TclError, match="STC_NOT_RESERVED:.*peer_not_registered"):
        tcl.eval("stage2_open mock 1/1 live")
    port, = json.loads(tcl.eval(f"stage2_probe_chassis mock 1/1 inventory {peers}"))["ports"]
    assert port["available_for_live"] and not port["reason"]
    tcl.eval(f"stage2_probe_chassis mock 1/1 reserve {peers}")
    assert tcl.eval("stage2_probe_chassis mock 1/1 released") == "4"
    for key, value in [("-PeerPortId", "Gi1/0/3"), ("-PeerChassisId", "Other"),
                       ("-PeerIsAlive", "false"), ("-ReservedByUser", "true")]:
        tcl.eval("set good $inventory")
        tcl.call("dict", "set", "inventory", key, value)
        port, = json.loads(tcl.eval(f"stage2_probe_chassis mock 1/1 inventory {peers}"))["ports"]
        expected = {"-PeerIsAlive": "peer_missing", "-ReservedByUser": "ownership_unavailable"}
        assert port["reason"] == expected.get(key, "peer_mismatch")
        with pytest.raises(tkinter.TclError, match="unavailable"):
            tcl.eval(f"stage2_open mock 1/1 live {peers}")
        tcl.eval("set inventory $good")
    assert tcl.eval("set reservations") == "0"
    assert tcl.eval("set outside") == ""
