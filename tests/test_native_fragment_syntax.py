"""Run native Tcl fragments with local interpreter commands and no Spirent package."""
from __future__ import annotations

import json
import unittest
from pathlib import Path

from spirent_mcp.backends.native_tcl import NativeTclBackend

try:
    from tkinter import Tcl, TclError
except ImportError:
    Tcl = None


@unittest.skipUnless(Tcl, "requires the standard-library Tcl interpreter")
class NativeFragmentSyntaxTest(unittest.TestCase):
    """Execute the actual fragment renderer and inspect Tcl argument boundaries."""

    def setUp(self):
        self.tcl = Tcl()
        self.tcl.eval(r"""
            namespace eval stc {}
            proc stc::create {kind args} {
                lappend ::creates [list $kind {*}$args]
                return $kind[incr ::next]
            }
            proc stc::apply {} {}
            proc stc::perform {cmd args} {
                lappend ::operations [list $cmd {*}$args]
                return command
            }
            proc stc::release {csps} { set ::released $csps }
            proc stc::subscribe {args} {
                lappend ::subscriptions $args
                return result[incr ::next]
            }
            proc stc::config {object args} {
                lappend ::configs [list $object {*}$args]
                dict for {key value} $args { set ::properties($object,$key) $value }
            }
            proc stc::get {object attr} {
                switch -- $attr {
                    -children-Generator {return gen}
                    -children-GeneratorConfig {return genconfig}
                    -children-capture {return capture}
                    -children-PhysicalChassis {return $::chassis}
                    -DurationMode -
                    -BurstSize {return $::properties($object,$attr)}
                    -State {return [expr {$object eq "command" ? $::command_state : "STOPPED"}]}
                    -Status {return "instrument detail"}
                    -ResultState {return CURRENT}
                    -TotalPageCount {return 1}
                    -PktCount {return 12}
                    default {return {}}
                }
            }
            set ::command_state COMPLETED
            set ::chassis {}
        """)
        self.backend = NativeTclBackend.__new__(NativeTclBackend)
        self.backend.bridge = self

    def eval(self, script, timeout):
        # Match the boot loop's catch around global evaluation.
        code = self.tcl.call("catch", ("uplevel", "#0", script), "::reply")
        if code:
            raise TclError(self.tcl.eval("set ::reply"))
        return self.tcl.eval("set ::reply")

    def test_reserve_apply_start_stats_stop_release(self):
        csps = ["offline-stub/1/1/1", "offline-stub/1/1/2"]
        locations = ["1/1/1", "1/1/2"]
        name = 'name with spaces {"quotes"} $unbound [unknown]; \\ trailing'
        flows = [(name, 0, 64, key, value, "00:00:00:00:00:01",
                  "00:00:00:00:00:02", 21, "192.0.2.1", "192.0.2.2", 64)
                 for key, value in (("rate_pct", 90.0), ("rate_fps", 1200),
                                    ("rate_l2_bps", 8000000))]
        call = self.backend._eval
        self.assertEqual(call("reserve", csps=csps, force=False), "OK")
        self.assertEqual(self.tcl.eval("llength [lindex $::operations 0 2]"), "2")
        self.assertEqual(call("apply", chassis="offline-stub", locations=locations,
                              flows=flows, directional=True), "OK")
        self.assertEqual(self.tcl.eval("lindex $::mcp_flowinfo 0 0"), name)
        self.assertEqual(self.tcl.eval("lindex $::creates 3 4"), name)
        for index, (load, unit) in enumerate([
            ("90.0", "PERCENT_LINE_RATE"), ("1200", "FRAMES_PER_SECOND"),
            ("8000000", "L2_RATE"),
        ]):
            self.assertEqual(self.tcl.eval(f"lindex $::configs {index} 2"), load)
            self.assertEqual(self.tcl.eval(f"lindex $::configs {index} 4"), unit)
        self.assertEqual(call("start", duration=0.5, burst=""), "STOPPED")
        self.assertEqual(self.tcl.eval("lindex $::configs end 4"), "0.5")
        self.assertEqual(call("stop", wait_ms=0), "STOPPED")
        self.assertEqual(call("start", duration=0.5, burst=20), "STOPPED")
        self.assertEqual(self.tcl.eval("lindex $::configs end 2"), "BURSTS")
        self.assertEqual(self.tcl.eval("lindex $::configs end 4"), "20")
        stats = call("stats", locations=locations, directional=True)
        self.assertTrue(stats.startswith("0\t0\tSTOPPED\t"))
        self.assertIn("\nE\t1\tCURRENT", stats)
        self.assertTrue(call("panic", release_ports=False, csps=csps)
                        .startswith("confirmed\tFALSE\t"))
        self.assertEqual(call("capture_start", locations=locations), "OK\t2")
        self.assertTrue(call("capture_stop", directory="no file is written", stem="out")
                        .startswith("OK\t24\t"))
        self.assertEqual(call("release", csps=csps), "OK")
        self.assertEqual(self.tcl.eval("llength $::released"), "2")

    def test_tcl_result_and_error_are_distinct(self):
        self.tcl.eval("set ::command_state FAILED")
        self.assertEqual(self.backend._eval("reserve", csps=["ignored"], force=False),
                         "ERR\tFAILED\tinstrument detail")
        self.tcl.eval("set ::chassis chassis1")
        self.assertEqual(self.backend._eval("licenses"), "ERR\tFAILED\tinstrument detail")
        self.tcl.eval("set ::chassis {}")
        self.assertEqual(self.backend._eval("inventory"), "")
        self.tcl.eval("rename stc::get {}")
        with self.assertRaisesRegex(TclError, "invalid command name"):
            self.backend._eval("inventory")


class NativeCatalogTest(unittest.TestCase):
    """Check a subset of the traffic contract against the vendored 5.18 help export."""

    def test_throughput_command_and_value_types(self):
        path = Path(__file__).resolve().parents[1] / "capabilities" / "api_catalog.json"
        data = json.loads(path.read_text(encoding="utf-8"))
        commands = {item["name"]: item["writable"] for item in data["commands"]}
        objects = {item["name"]: item for item in data["config_types"]}
        for name, attrs in {
            "ReservePort": {"Location", "RevokeOwner"},
            "AttachPorts": {"PortList", "AutoConnect"},
            "GeneratorStart": {"GeneratorList"},
            "GeneratorStop": {"GeneratorList"},
        }.items():
            self.assertLessEqual(attrs, commands[name].keys())
        stream = objects["StreamBlock"]["writable"]
        self.assertEqual(stream["Load"]["type"], "double")
        self.assertEqual(stream["FixedFrameLength"]["type"], "u16")
        self.assertIn("FIXED", stream["FrameLengthMode"]["values"])
        self.assertLessEqual({"PERCENT_LINE_RATE", "FRAMES_PER_SECOND", "L2_RATE"},
                             set(stream["LoadUnit"]["values"]))
        generator = objects["GeneratorConfig"]["writable"]
        self.assertEqual(generator["Duration"]["type"], "double")
        self.assertEqual(generator["BurstSize"]["type"], "u32")
        self.assertLessEqual({"SECONDS", "BURSTS"}, set(generator["DurationMode"]["values"]))
        self.assertIn("RATE_BASED", generator["SchedulingMode"]["values"])
        dataset = objects["ResultDataSet"]
        self.assertEqual(dataset["writable"]["DisablePaging"]["type"], "bool")
        self.assertLessEqual({"ResultHandleList", "ResultState", "TotalPageCount"},
                             set(dataset["readonly"]))
