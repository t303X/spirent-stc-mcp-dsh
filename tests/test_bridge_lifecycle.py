"""Offline cancellation checks using real Windows processes and inherited Job Objects."""
from __future__ import annotations

import queue
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import Mock

import pytest

from spirent_mcp import runs
from spirent_mcp.bridge.job_object import JobObject
from spirent_mcp.bridge.tcl_bridge import RAW_ERROR_LIMIT, TclBridge
from spirent_mcp.core.errors import MCPError
from spirent_mcp.traffic_models import Traffic
from spirent_mcp.vendor_runtime import VendorRuntime

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows Job Object")

_TREE_SCRIPT = """
import os
import subprocess
import sys
import time
from pathlib import Path

root = Path(__file__).parent
role = sys.argv[1] if len(sys.argv) > 1 else "boot"
if role == "boot" and __WAIT_FOR_REQUEST__:
    print("HELLO 1", flush=True)
    sys.stdin.buffer.readline()
if role == "boot":
    subprocess.Popen([sys.executable, __file__, "child"], stdin=subprocess.DEVNULL)
if role == "child":
    subprocess.Popen([sys.executable, __file__, "grandchild"], stdin=subprocess.DEVNULL)
pending = root / f"{role}.tmp"
pending.write_text(str(os.getpid()))
pending.replace(root / f"{role}.pid")
time.sleep(25)
"""


def _wait_for(path: Path) -> None:
    deadline = time.monotonic() + 5
    while not path.exists():
        assert time.monotonic() < deadline, f"{path.name} did not appear"
        time.sleep(0.01)


def test_interrupt_before_start_does_not_create_process(tmp_path, monkeypatch):
    def unexpected_launch(*_args, **_kwargs):
        pytest.fail("tclsh launched after interruption")

    monkeypatch.setattr(subprocess, "Popen", unexpected_launch)
    bridge = TclBridge(sys.executable, "", boot_path=tmp_path / "boot.py")
    bridge.interrupt()
    with pytest.raises(MCPError, match="tclsh interrupted"):
        bridge.start()
    with pytest.raises(MCPError, match="tclsh interrupted"):
        bridge.eval("expr 1")


def test_interrupt_between_creation_and_assignment_leaves_process_suspended(tmp_path, monkeypatch):
    marker = tmp_path / "uncontained"
    script = tmp_path / "boot.py"
    script.write_text(f"from pathlib import Path\nPath({str(marker)!r}).touch()\n")
    started = threading.Event()
    release = threading.Event()
    processes = []
    popen = subprocess.Popen

    def pause_after_creation(*args, **kwargs):
        process = popen(*args, **kwargs)
        processes.append(process)
        started.set()
        if not release.wait(timeout=5):
            process.kill()
            process.wait()
            pytest.fail("test did not release subprocess creation")
        return process

    monkeypatch.setattr(subprocess, "Popen", pause_after_creation)
    bridge = TclBridge(sys.executable, "", boot_path=script)
    with ThreadPoolExecutor(max_workers=1) as pool:
        boot = pool.submit(bridge.start)
        try:
            assert started.wait(timeout=5)
            with pytest.raises(subprocess.TimeoutExpired):
                processes[0].wait(timeout=0.4)
            bridge.interrupt()
        finally:
            release.set()
        with pytest.raises(MCPError, match="tclsh interrupted"):
            boot.result(timeout=5)
    assert processes[0].poll() is not None
    assert not marker.exists()


@pytest.mark.parametrize("failed_step", ["assign", "resume"])
def test_startup_failure_never_resumes_process(tmp_path, monkeypatch, failed_step):
    marker = tmp_path / "uncontained"
    script = tmp_path / "boot.py"
    script.write_text(f"from pathlib import Path\nPath({str(marker)!r}).touch()\n")
    launches = []

    def fail(job, process):
        launches.append((job, process))
        raise OSError(f"simulated {failed_step} failure")

    monkeypatch.setattr(JobObject, failed_step, fail)
    bridge = TclBridge(sys.executable, "", boot_path=script)
    with pytest.raises(MCPError, match=f"simulated {failed_step} failure"):
        bridge.start()
    (job, process), = launches
    assert process.poll() is not None
    assert job.handle is None
    assert not marker.exists()


@pytest.mark.parametrize("during_eval", [False, True], ids=["stop-during-boot", "panic-in-eval"])
def test_cancelling_run_immediately_terminates_windows_job(tmp_path, monkeypatch, during_eval):
    import _winapi

    script = tmp_path / "boot.py"
    script.write_text(_TREE_SCRIPT.replace("__WAIT_FOR_REQUEST__", str(during_eval)))
    bridge = TclBridge(sys.executable, "", boot_path=script, boot_timeout=15)
    close = bridge.close
    closing = threading.Event()
    release = threading.Event()

    def hold_owner_cleanup():
        closing.set()
        assert release.wait(timeout=10), "test did not release bridge cleanup"
        close()

    monkeypatch.setattr(bridge, "close", hold_owner_cleanup)
    monkeypatch.setattr(runs, "RUNS", tmp_path / "runs")
    runtime = VendorRuntime(Path(sys.executable), tmp_path, ())
    monkeypatch.setattr(runs, "discover_runtime", lambda: runtime)
    monkeypatch.setattr(runs, "TclBridge", lambda *_args, **_kwargs: bridge)

    synchronize = 0x00100000
    terminate = 0x0001
    with ThreadPoolExecutor(max_workers=2) as pool, ExitStack() as handles:
        export = pool.submit(runs.run, "traffic", "offline-demo", {"ports": ["1/1"]}, "offline")
        try:
            processes = []
            for role in ("boot", "child", "grandchild"):
                pid_file = tmp_path / f"{role}.pid"
                _wait_for(pid_file)
                pid = int(pid_file.read_text())
                handle = _winapi.OpenProcess(synchronize | terminate, False, pid)
                processes.append(handle)
                handles.callback(_winapi.CloseHandle, handle)
            (run_id,) = runs.status()["active_in_this_service"]
            if during_eval:
                cancel = pool.submit(runs.panic)
            else:
                cancel = pool.submit(runs.stop, run_id)
            assert closing.wait(timeout=5), "interrupt did not wake the run"
            for handle in processes:
                assert _winapi.WaitForSingleObject(handle, 2000) == _winapi.WAIT_OBJECT_0
            assert runs.status(run_id)["state"] == "stopping"
            release.set()
            receipt = cancel.result(timeout=5)
            if during_eval:
                (receipt,) = receipt["runs"]
            assert receipt == export.result(timeout=5)
            assert receipt["state"] == "stopped"
            assert not list(runs.RUNS.glob("*/*.xml"))
        finally:
            bridge.interrupt()
            release.set()
            for handle in processes:
                if _winapi.WaitForSingleObject(handle, 0) == _winapi.WAIT_TIMEOUT:
                    _winapi.TerminateProcess(handle, 1)


def test_tcl_boot_failure_preserves_diagnostic(tmp_path):
    script = tmp_path / "boot.py"
    script.write_text('print("HELLO 0 missing vendor package", flush=True)\nraise SystemExit(1)\n')
    bridge = TclBridge(sys.executable, "", boot_path=script)
    try:
        with pytest.raises(MCPError, match="E_TCL_BOOT") as error:
            bridge.start()
        assert "missing vendor package" in error.value.raw
    finally:
        bridge.close()


def test_stop_during_owner_cleanup_cannot_publish_verified_export(
    tmp_path, monkeypatch, docs, vlan_broadcast,
):
    monkeypatch.setattr(runs, "RUNS", tmp_path / "runs")
    runtime = VendorRuntime(Path(sys.executable), tmp_path, ())
    monkeypatch.setattr(runs, "discover_runtime", lambda: runtime)
    original = docs / "stage2" / "vlan-broadcast.xml"
    params = Traffic.model_validate(vlan_broadcast).model_dump(mode="json", exclude_none=True)
    closing = threading.Event()
    release = threading.Event()

    def write_pending(*_args, **_kwargs):
        (manifest,) = runs.RUNS.glob("*/params.json")
        manifest.with_name("pending.xml").write_bytes(original.read_bytes())
        return "SaveAsXml COMPLETED"

    def wait_for_stop():
        closing.set()
        assert release.wait(timeout=5)

    bridge = Mock(spec=TclBridge)
    bridge.eval.side_effect = write_pending
    bridge.close.side_effect = wait_for_stop
    bridge.interrupt.side_effect = release.set
    monkeypatch.setattr(runs, "TclBridge", lambda *_args, **_kwargs: bridge)
    with ThreadPoolExecutor(max_workers=1) as pool:
        export = pool.submit(runs.run, "traffic", "offline-demo", params, "offline")
        try:
            assert closing.wait(timeout=5)
            (run_id,) = runs.status()["active_in_this_service"]
            receipt = runs.stop(run_id)
            assert receipt == export.result(timeout=5)
            assert receipt["state"] == "stopped"
            assert receipt["sanity"]["xml_fields_verified"] is True
            assert not list(runs.RUNS.glob("*/*.xml"))
        finally:
            release.set()


def test_close_is_bounded_when_child_ignores_stdin_eof(tmp_path):
    script = tmp_path / "boot.py"
    script.write_text("import time\nprint('HELLO 1', flush=True)\ntime.sleep(30)\n")
    bridge = TclBridge(sys.executable, "", boot_path=script, boot_timeout=10)
    bridge.start()
    session = bridge._session
    assert session is not None and session.proc is not None
    process = session.proc
    started = time.monotonic()
    bridge.close()
    elapsed = time.monotonic() - started
    assert elapsed < 6, f"close() waited {elapsed:.1f}s for a child that ignores EOF"
    assert bridge._session is None
    assert process.poll() is not None
    assert process.stdin.closed and process.stdout.closed and process.stderr.closed


def test_interrupt_closes_pipes_and_wakes_every_pending_eval(tmp_path):
    script = tmp_path / "boot.py"
    script.write_text("import time\nprint('HELLO 1', flush=True)\ntime.sleep(30)\n")
    bridge = TclBridge(sys.executable, "", boot_path=script, boot_timeout=10)
    try:
        bridge.start()
        session = bridge._session
        assert session is not None and session.proc is not None
        process = session.proc
        waiters = {101: queue.Queue(maxsize=1), 102: queue.Queue(maxsize=1)}
        session.queues.update(waiters)
        bridge.interrupt()
        assert session.ready.is_set()
        assert session.queues == {}
        for waiter in waiters.values():
            error = waiter.get_nowait()
            assert isinstance(error, MCPError)
            assert error.code == "E_TCL_DIED"
        assert process.poll() is not None
        assert process.stdin.closed and process.stdout.closed and process.stderr.closed
    finally:
        bridge.close()


def test_wait_exit_is_bounded_when_process_never_exits(tmp_path):
    class HungProcess:
        pid = 4242
        stdin = stdout = stderr = None

        def wait(self, timeout=None):
            raise subprocess.TimeoutExpired("tclsh", timeout)

        def kill(self):
            pass

        def poll(self):
            return None

    log = tmp_path / "bridge.log"
    bridge = TclBridge(sys.executable, "", log_path=log)
    started = time.monotonic()
    bridge._wait_exit(HungProcess(), timeout=0.1)
    assert time.monotonic() - started < 2
    assert "pid 4242 did not exit within 0.1s after close" in log.read_text(encoding="utf-8")


def test_eval_truncates_huge_raw_error_but_keeps_full_text_in_log(tmp_path):
    script = tmp_path / "boot.py"
    script.write_text(
        "import base64, sys\n"
        "out = sys.stdout.buffer\n"
        "out.write(b'HELLO 1\\n')\n"
        "out.flush()\n"
        "header = sys.stdin.buffer.readline()\n"
        "_, seq, size = header.split()\n"
        "sys.stdin.buffer.read(int(size))\n"
        "sys.stdin.buffer.readline()\n"
        "out.write(b'RES %s ERR %s\\n' % (seq, base64.b64encode(b'E' * 9000)))\n"
        "out.flush()\n"
    )
    log = tmp_path / "run.log"
    bridge = TclBridge(sys.executable, "", boot_path=script, log_path=log)
    try:
        bridge.start()
        with pytest.raises(MCPError) as caught:
            bridge.eval("error big")
        error = caught.value
        assert error.code == "E_TCL_ERROR"
        assert error.raw is not None
        assert error.raw.endswith("...[truncated 808 bytes]")
        assert len(error.raw) <= RAW_ERROR_LIMIT + 64
        assert log.read_text(encoding="utf-8").count("E") == 9000
    finally:
        bridge.close()
