"""Offline coverage for vendor keyed-list evidence and cleanup decisions."""
from __future__ import annotations

import pytest
from stc_toolkit import gate, recipes
from stc_toolkit.hltapi import HltSession, _unpack, run_hlt_action

from spirent_mcp.core.errors import MCPError


def test_hlt_response_separates_status_selected_fields_and_raw():
    raw = "raw {{status 1} {stream_id stream1}} status 1 stream stream1"
    assert _unpack(raw) == {
        "status": "1", "stream": "stream1", "raw": "{status 1} {stream_id stream1}",
    }


class StubBridge:
    def __init__(self):
        self.scripts = []
        self.closed = False

    def start(self):
        return "HELLO 1"

    def close(self):
        self.closed = True

    def eval(self, script):
        self.scripts.append(script)
        if "package require SpirentHltApi" in script:
            return "5.18"
        if script.strip() == "stc::get system1 -version":
            return "5.18.1"
        if "::sth::connect" in script:
            return "raw {{status 1}} status 1 port_handles {{1/1 port1} {1/2 port2}}"
        if " -Location" in script:
            suffix = "1" if "port1" in script else "2"
            return f"//192.0.2.10/1/{suffix}"
        if "::sth::cleanup_session" in script:
            return "raw {{status 1}} status 1"
        raise AssertionError(script)


def test_hlt_site_address_mapping_and_uncertain_stop(monkeypatch):
    monkeypatch.delenv("STC_HLTAPI_DIR", raising=False)
    bridge = StubBridge()
    session = HltSession(bridge, verify=False)
    reply = session.connect("192.0.2.10", ["1/1/1", "1/1/2"], "traffic",
                            port_map={"1/1/1": "1/1", "1/1/2": "1/2"})
    assert reply["locations"] == {"1/1/1": "//192.0.2.10/1/1",
                                  "1/1/2": "//192.0.2.10/1/2"}
    assert '-port_list [list "1/1" "1/2"]' in bridge.scripts[2]
    session.active.add("traffic")
    with pytest.raises(MCPError) as exc:
        session.close()
    assert exc.value.code == "E_STOP_UNCONFIRMED"
    assert not bridge.closed
    session.active.clear()
    assert session.close()["released"] is True


def test_protocol_config_partial_failure_cannot_release_ports():
    class BrokenConfig(StubBridge):
        def eval(self, script):
            if "emulation_bgp_config" in script:
                return "raw {{status 0}} status 0"
            return super().eval(script)

    bridge = BrokenConfig()
    session = HltSession(bridge, verify=False)
    session.ports = {"1/1/1": "port1"}
    session.recipe = "bgp"
    with pytest.raises(MCPError) as exc:
        session.protocol_config("1/1/1", {})
    assert exc.value.code == "E_HLT_API"
    with pytest.raises(MCPError) as exc:
        session.close()
    assert exc.value.code == "E_STOP_UNCONFIRMED"
    assert not bridge.closed

def test_vendor_installed_recipe_fixed_control_options_and_local_state(monkeypatch):
    monkeypatch.delenv("STC_HLTAPI_DIR", raising=False)
    definition = {
        "name": "vendor_example", "kind": "hlt", "revision": 1,
        "source": "local TestCenter sample", "steps": [
            {"id": "config", "command": "emulation_example_config", "attrs": {"mode": "create"},
             "parameters": {"local_ip_addr": {"type": "str",
                                             "values": ["198.51.100.1", "198.51.100.2"]}},
             "handle_field": "handle"},
            {"id": "start", "command": "emulation_example_control", "attrs": {"action": "bind"}},
            {"id": "stop", "command": "emulation_example_control", "attrs": {"action": "release"}},
            {"id": "state", "object_type": "ExampleConfig", "field": "State",
             "ready": "READY", "stopped": "STOPPED"},
        ],
    }
    monkeypatch.setattr(recipes, "load_recipes", lambda: {"vendor_example": definition})
    site = {"status": "passed", "recipe_revision": definition["revision"],
            "recipe_definition": definition["steps"], "hlt_version": "5.18",
            "stc_version": "5.18.1", "port_map": {"1/1/1": "1/1"},
            "locations": {"1/1/1": "//192.0.2.10/1/1"},
            "verified_params": {"local_ip_addr": "198.51.100.1"}}
    evidence = {"status": "passed", "sites": {"192.0.2.10": site}}
    monkeypatch.setattr(gate, "load_metadata", lambda: {"ops": {"hlt_vendor_vendor_example":
                                                                evidence}})

    class VendorBridge(StubBridge):
        state = "STOPPED"

        def eval(self, script):
            if "::sth::emulation_example_config" in script:
                assert '-port_handle "port1"' in script
                assert '-local_ip_addr "198.51.100.2"' in script
                return "raw {{status 1}} status 1 router router1"
            if "::sth::test_control" in script:
                return "raw {{status 1}} status 1"
            if "::sth::emulation_example_control" in script:
                assert '-handle "router1"' in script
                self.state = "READY" if '-action "bind"' in script else "STOPPED"
                return "raw {{status 1}} status 1"
            if "ExampleConfig" in script:
                return self.state
            return super().eval(script)

    session = HltSession(VendorBridge())
    session.connect("192.0.2.10", ["1/1/1"], "vendor:vendor_example",
                    recipe_definition=definition)
    with pytest.raises(MCPError) as exc:
        session.protocol_config("1/1/1", {"local_ip_addr": "198.51.100.3"})
    assert exc.value.code == "E_HLT_ARGS"
    configured = session.protocol_config("1/1/1", {"local_ip_addr": "198.51.100.2"})
    assert configured["initial_state"]["stopped"]
    session.protocol_control("start")
    assert session.protocol_state("1/1/1")["ready"]
    session.protocol_control("stop")
    assert session.protocol_state("1/1/1")["stopped"]
    assert session.close()["released"]

    scoped = {**definition, "coverage": {"address_family": "ipv4"}}
    monkeypatch.setattr(recipes, "load_recipes", lambda: {"vendor_example": scoped})
    canonical = recipes.vendor_recipe("vendor_example")
    assert canonical["coverage"] == {
        "protocols": ["example"], "metrics": ["adjacency"], "topology": "single_port",
        "address_family": "ipv4",
    }
    bridge = VendorBridge()
    with pytest.raises(MCPError) as exc:
        HltSession(bridge).connect("192.0.2.10", ["1/1/1"], "vendor:vendor_example",
                                   recipe_definition=canonical)
    assert exc.value.code == "E_UNVERIFIED"
    assert bridge.scripts == []
    site["recipe_coverage"] = canonical["coverage"]
    verified = HltSession(VendorBridge())
    verified.connect("192.0.2.10", ["1/1/1"], "vendor:vendor_example",
                     recipe_definition=canonical)
    assert verified.close()["released"]
    del site["recipe_coverage"]

    changed_steps = [*definition["steps"]]
    changed_steps[0] = {**changed_steps[0], "attrs": {"mode": "enable"}}
    changed = {**definition, "revision": 2, "steps": changed_steps}
    monkeypatch.setattr(recipes, "load_recipes", lambda: {"vendor_example": changed})
    bridge = VendorBridge()
    for saved, error in [(definition, "E_CASE_STALE"), (changed, "E_UNVERIFIED")]:
        with pytest.raises(MCPError) as exc:
            HltSession(bridge).connect("192.0.2.10", ["1/1/1"], "vendor:vendor_example",
                                       recipe_definition=saved)
        assert exc.value.code == error
    assert bridge.scripts == []


_STAGED_RECIPE = "bgp_ipv4_route_block"
_STAGED_PORT = "1/1/1"
_STAGED_PARAMS = {
    "config": {"local_ip_addr": "198.51.100.1", "remote_ip_addr": "198.51.100.2",
               "next_hop_ip": "198.51.100.2", "local_router_id": "198.51.100.1",
               "local_as": 65001, "remote_as": 65002, "netmask": 24},
    "route_block": {"prefix": "203.0.113.5", "next_hop": "198.51.100.1"},
}
_STAGED_READBACK = {"object_type": "BgpRouterConfig", "field": "V4RouterState",
                    "ready": "SITE_READY", "stopped": "SITE_STOPPED"}


class StagedBridge(StubBridge):
    def __init__(self, *, failed=""):
        super().__init__()
        self.failed = failed
        self.state = "SITE_STOPPED"

    def eval(self, script):
        if "::sth::emulation_bgp_config" in script:
            self.scripts.append(script)
            assert '-port_handle "port1"' in script
            handle = "" if self.failed == "config" else " handle router1"
            return "raw {{status 1}} status 1" + handle
        if "::sth::emulation_bgp_route_config" in script:
            self.scripts.append(script)
            assert '-handle "router1"' in script and '-prefix "203.0.113.5"' in script
            if self.failed == "route_block":
                return "raw {{status 0}} status 0"
            return "raw {{status 1}} status 1 handle route1"
        if "::sth::test_control" in script:
            self.scripts.append(script)
            return "raw {{status 1}} status 1"
        if "::sth::emulation_bgp_control" in script:
            self.scripts.append(script)
            assert '-handle "router1"' in script
            self.state = "SITE_READY" if '-mode "start"' in script else "SITE_STOPPED"
            return "raw {{status 1}} status 1"
        if "V4RouterState" in script:
            self.scripts.append(script)
            assert "router1" in script
            return self.state
        return super().eval(script)


def _staged_connect(monkeypatch, bridge, *, readback=_STAGED_READBACK, params=_STAGED_PARAMS):
    monkeypatch.delenv("STC_HLTAPI_DIR", raising=False)
    definition = recipes.vendor_recipe(_STAGED_RECIPE)
    site = {"status": "passed", "recipe_revision": definition["revision"],
            "recipe_definition": definition["steps"], "recipe_coverage": definition["coverage"],
            "hlt_version": "5.18", "stc_version": "5.18.1", "port_map": {_STAGED_PORT: "1/1"},
            "locations": {_STAGED_PORT: "//192.0.2.10/1/1"}, "readback": readback}
    evidence = {"status": "passed", "sites": {"192.0.2.10": site}}
    monkeypatch.setattr(gate, "load_metadata", lambda: {"ops": {
        f"hlt_vendor_{_STAGED_RECIPE}": evidence}})
    session = HltSession(bridge)
    session.connect("192.0.2.10", [_STAGED_PORT], f"vendor:{_STAGED_RECIPE}",
                    recipe_definition=definition, vendor_params=params)
    return session


def test_staged_hlt_requires_current_site_readback_and_validates_all_inputs(monkeypatch):
    bridge = StagedBridge()
    with pytest.raises(MCPError) as exc:
        _staged_connect(monkeypatch, bridge, readback={**_STAGED_READBACK, "field": "RouterState"})
    assert exc.value.code == "E_UNVERIFIED"
    with pytest.raises(MCPError) as exc:
        _staged_connect(monkeypatch, bridge, params={**_STAGED_PARAMS, "route_block": {
            **_STAGED_PARAMS["route_block"], "handle": "external"}})
    assert exc.value.code == "E_HLT_ARGS"
    assert bridge.scripts == []


def test_staged_hlt_binds_only_current_receipts_and_cannot_be_replayed(monkeypatch):
    session = _staged_connect(monkeypatch, StagedBridge())
    with pytest.raises(MCPError, match="按已安装顺序"):
        session.vendor_config(_STAGED_PORT, "route_block")
    assert session.vendor_config(_STAGED_PORT, "config")["handle"] == "router1"
    # An early read of the root child may say STOPPED before the full config is synced.
    assert session.protocol_state(_STAGED_PORT)["stopped"]
    with pytest.raises(MCPError) as exc:
        session.close()
    assert exc.value.code == "E_STOP_UNCONFIRMED"
    with pytest.raises(MCPError):
        run_hlt_action(session, "vendor_config", {
            "port": _STAGED_PORT, "step_id": "route_block", "handle": "external"})
    result = session.vendor_config(_STAGED_PORT, "route_block")
    assert result["handle"] == "route1" and result["initial_state"]["stopped"]
    with pytest.raises(MCPError):
        session.vendor_config(_STAGED_PORT, "route_block")
    session.protocol_control("start")
    assert session.protocol_state(_STAGED_PORT)["ready"]
    session.protocol_control("stop")
    assert session.protocol_state(_STAGED_PORT)["stopped"]
    assert session.close()["released"]


@pytest.mark.parametrize("failed", ["config", "route_block"])
def test_staged_hlt_partial_failure_cleanup_requires_root_and_confirmed_stop(monkeypatch, failed):
    session = _staged_connect(monkeypatch, StagedBridge(failed=failed))
    if failed == "route_block":
        session.vendor_config(_STAGED_PORT, "config")
    with pytest.raises(MCPError):
        session.vendor_config(_STAGED_PORT, failed)
    with pytest.raises(MCPError):
        session.vendor_config(_STAGED_PORT, failed)
    with pytest.raises(MCPError) as exc:
        session.close()
    assert exc.value.code == "E_STOP_UNCONFIRMED"
    if failed == "config":
        with pytest.raises(MCPError):
            session.protocol_control("stop")
        assert not session.bridge.closed
    else:
        session.protocol_control("stop")
        assert session.protocol_state(_STAGED_PORT)["stopped"]
        assert session.close()["released"]


_DHCP_PORT = "1/1/1"
_DHCP_READBACK = {"revision": 1, "results_relation": "resultchild-Targets",
                  "idle_state": "SITE_IDLE"}
_DHCP_ATTRS = {"mac_addr": "02:00:00:00:00:01", "num_sessions": 20,
               "request_rate": 50, "release_rate": 100}


class DhcpBridge(StubBridge):
    def __init__(self, *, broken_sync=False, missing_group=False):
        super().__init__()
        self.broken_sync = broken_sync
        self.missing_group = missing_group
        self.state = "SITE_IDLE 0 20 0"
        self.stats = "attempted 20 bound 20"

    def eval(self, script):
        if "::sth::emulation_dhcp_config" in script:
            self.scripts.append(script)
            assert '-port_handle "port1"' in script
            assert "-request_rate 50" in script and "-release_rate 100" in script
            return "raw PORT status 1 dhcp_port dhcpv4portconfig1"
        if "::sth::emulation_dhcp_group_config" in script:
            self.scripts.append(script)
            assert '-handle "dhcpv4portconfig1"' in script
            assert "-num_sessions 20" in script
            assert '-mac_addr_step "00.00.00.00.00.01"' in script
            return "raw NO_GROUP status 1" if self.missing_group else (
                "raw GROUP status 1 dhcp_group dhcpv4blockconfig1")
        if "::sth::test_control" in script:
            self.scripts.append(script)
            return "raw SYNC_FAILED status 0" if self.broken_sync else "raw SYNC status 1"
        if "::sth::emulation_dhcp_control" in script:
            self.scripts.append(script)
            if '-action "bind"' in script:
                assert '-port_handle "dhcpv4portconfig1"' in script
                self.state = "SITE_RUNNING 20 0 0"
            else:
                assert '-action "release"' in script and '-handle "dhcpv4blockconfig1"' in script
            return "raw CONTROL status 1"
        if "::sth::emulation_dhcp_stats" in script:
            self.scripts.append(script)
            assert '-handle "dhcpv4blockconfig1"' in script
            assert "group.dhcpv4blockconfig1.total_attempted" in script
            assert "group.dhcpv4blockconfig1.total_bound" in script
            return f"raw STATS status 1 {self.stats}"
        if "-BlockState" in script:
            self.scripts.append(script)
            assert "Dhcpv4BlockConfig" in script and "-resultchild-Targets" in script
            assert "-CurrentIdleCount" in script and "-CurrentBoundCount" in script
            return self.state
        return super().eval(script)


def _dhcp_session(bridge):
    session = HltSession(bridge, verify=False)
    session.connect("192.0.2.10", [_DHCP_PORT], "dhcpv4",
                    port_map={_DHCP_PORT: "1/1"}, readback=_DHCP_READBACK)
    return session


def test_dhcpv4_uses_separate_hlt_handles_and_current_release_evidence():
    bridge = DhcpBridge()
    session = _dhcp_session(bridge)
    assert session.dhcp_config(_DHCP_PORT, **_DHCP_ATTRS)["initial_state"]["stopped"]
    session.dhcp_control("bind")
    assert session.dhcp_stats()["all_bound"]
    assert session.dhcp_state()["current_bound"] == 20
    session.dhcp_control("release")
    assert not session.dhcp_state()["stopped"]
    bridge.state = "SITE_IDLE 0 19 19"
    assert not session.dhcp_state()["stopped"]
    with pytest.raises(MCPError) as exc:
        session.close()
    assert exc.value.code == "E_STOP_UNCONFIRMED"
    bridge.state = "SITE_IDLE 0 20 20"
    assert session.dhcp_state()["stopped"]
    assert session.dhcp_stats()["bound"] == 20
    assert session.close()["released"]


def test_dhcpv4_sync_failure_after_group_receipt_allows_scoped_release():
    bridge = DhcpBridge(broken_sync=True)
    session = _dhcp_session(bridge)
    with pytest.raises(MCPError) as exc:
        session.dhcp_config(_DHCP_PORT, **_DHCP_ATTRS)
    assert exc.value.code == "E_HLT_API"
    assert "dhcpv4" in session.active
    session.dhcp_control("release")
    with pytest.raises(MCPError) as exc:
        session.close()
    assert exc.value.code == "E_STOP_UNCONFIRMED"
    assert session.dhcp_state()["stopped"]
    assert session.close()["released"]


def test_dhcpv4_missing_group_leaves_port_reserved_without_guessing():
    bridge = DhcpBridge(missing_group=True)
    session = _dhcp_session(bridge)
    with pytest.raises(MCPError) as exc:
        session.dhcp_config(_DHCP_PORT, **_DHCP_ATTRS)
    assert exc.value.code == "E_HLT_EVIDENCE"
    with pytest.raises(MCPError) as exc:
        session.dhcp_control("release")
    assert exc.value.code == "E_HLT_EVIDENCE"
    with pytest.raises(MCPError) as exc:
        session.close()
    assert exc.value.code == "E_STOP_UNCONFIRMED"
    assert not bridge.closed
    assert not any("emulation_dhcp_control" in script or "cleanup_session" in script
                   for script in bridge.scripts)


@pytest.mark.parametrize("raw,expected", [
    ("attempted 0 bound 0", 0), ("attempted 22 bound 7", 7), ("attempted 20", None),
    ("attempted 20 bound 21", None),
])
def test_dhcpv4_preserves_zero_and_partial_counts_but_rejects_missing_evidence(raw, expected):
    bridge = DhcpBridge()
    session = _dhcp_session(bridge)
    session.dhcp_config(_DHCP_PORT, **_DHCP_ATTRS)
    bridge.stats = raw
    if expected is None:
        with pytest.raises(MCPError) as exc:
            session.dhcp_stats()
        assert exc.value.code == "E_HLT_EVIDENCE"
    else:
        stats = session.dhcp_stats()
        assert stats["bound"] == expected and not stats["all_bound"]
