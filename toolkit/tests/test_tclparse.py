"""Tests for the TestCenter 5.18 command-reply parser."""
from __future__ import annotations

from stc_toolkit.tclparse import parse_command_reply, split_tcl_list


def test_split_tcl_list_handles_braces_quotes_and_escapes():
    tokens = split_tcl_list('a {b c} "d e" f\\ g {h {i} j} k')
    assert tokens == ["a", "b c", "d e", "f g", "h {i} j", "k"]


def test_parse_real_attach_ports_reply():
    # Captured verbatim from TestCenter 5.18 (stc::perform AttachPorts ...).
    raw = (
        "-parent system1 -Name {AttachPortsCommand 1} -PortList port1 "
        "-AutoConnect true -ContinueOnFailure false -RevokeOwner false "
        "-State COMPLETED -Status {Reserving ports.} "
        "-StartTime 1794570017.08901 -ElapsedTime 2545 "
        "-ProgressCurrentStepName {Bringing ports online.} -ProgressCancelled false"
    )
    reply = parse_command_reply(raw)
    assert reply["state"] == "COMPLETED"
    assert reply["status"] == "Reserving ports."
    assert reply["return_list"] == []
    assert reply["attrs"]["ProgressCurrentStepName"] == "Bringing ports online."


def test_parse_reply_with_return_list_and_empty_status():
    reply = parse_command_reply(
        "-State COMPLETED -Status {} -ReturnList {ospfv2routerconfig1}")
    assert reply["state"] == "COMPLETED"
    assert reply["status"] == ""
    assert reply["return_list"] == ["ospfv2routerconfig1"]


def test_parse_legacy_bare_handle_is_not_an_attribute_reply():
    reply = parse_command_reply("cmd-1")
    assert reply["attrs"] == {}
    assert reply["state"] == ""
    assert reply["return_list"] == []
