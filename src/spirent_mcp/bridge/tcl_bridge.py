"""Long-lived tclsh bridge: framing, timeouts, crash detection, Job Object."""
from __future__ import annotations

import os
import queue
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any

from ..core.errors import MCPError
from .job_object import JobObject
from .protocol import Response, ResponseParser, encode_request

CREATE_NO_WINDOW = 0x08000000


class TclBridge:
    def __init__(self, tclsh: str, lib_dir: str, boot_path: str | Path | None = None,
                 boot_timeout: float = 60.0, *, env: dict[str, str] | None = None,
                 cwd: Path | None = None, log_path: Path | None = None):
        self.env = env
        self.cwd = cwd
        self.log_path = log_path
        self.tclsh = tclsh
        self.lib_dir = lib_dir
        self.boot_path = Path(boot_path or Path(__file__).with_name("boot.tcl"))
        self.boot_timeout = boot_timeout
        self._proc: subprocess.Popen | None = None
        self._job: JobObject | None = None
        self._parser = ResponseParser()
        self._queues: dict[int, queue.Queue[Response]] = {}
        self._lock = threading.Lock()
        self._seq = 0
        self._hello = threading.Event()
        self._hello_line: str | None = None
        self._dead = threading.Event()

    def start(self) -> str:
        if self._proc is not None:
            if self._proc.poll() is None:
                return self._hello_line or ""
            self._proc = None
        self._hello.clear()
        self._hello_line = None
        self._dead.clear()
        env = dict(self.env) if self.env is not None else os.environ.copy()
        env["STC_TCL_LIB_DIR"] = self.lib_dir
        flags = CREATE_NO_WINDOW if sys.platform == "win32" else 0
        self._proc = subprocess.Popen(
            [self.tclsh, str(self.boot_path)],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            env=env, cwd=self.cwd, creationflags=flags,
        )
        self._job = JobObject()
        self._job.assign(self._proc)
        threading.Thread(target=self._reader, daemon=True).start()
        threading.Thread(target=self._drain_stderr, daemon=True).start()
        if not self._hello.wait(self.boot_timeout):
            self.kill()
            raise MCPError("E_TCL_TIMEOUT", "tclsh boot timeout",
                           stage="bridge", state_changed="unknown",
                           window_impact="full")
        line = self._hello_line or ""
        if not line.startswith("HELLO 1"):
            self.kill()
            raise MCPError("E_TCL_BOOT", f"tclsh boot failed: {line}",
                           stage="bridge", raw=line, window_impact="full")
        return line

    def _reader(self) -> None:
        assert self._proc and self._proc.stdout
        pending = b""
        hello_done = False
        while True:
            chunk = self._proc.stdout.read1(4096)  # read1 returns available bytes
            if not chunk:
                break
            if not hello_done:
                pending += chunk
                idx = pending.find(b"\n")
                if idx < 0:
                    continue
                self._hello_line = pending[:idx].decode("utf-8", "replace")
                rest = pending[idx + 1:]
                hello_done = True
                self._hello.set()
                if rest:
                    self._dispatch(rest)
                continue
            self._dispatch(chunk)
        self._dead.set()
        self._fail_all(MCPError("E_TCL_DIED", "tclsh exited", stage="bridge",
                                retryable=True, state_changed="unknown",
                                window_impact="full"))

    def _dispatch(self, data: bytes) -> None:
        for resp in self._parser.feed(data):
            with self._lock:
                q = self._queues.pop(resp.seq, None)
            if q:
                q.put(resp)
        if self.log_path and self._parser.noise:
            with self.log_path.open("ab") as log:
                log.write(self._parser.noise)
            self._parser.noise.clear()

    def _drain_stderr(self) -> None:
        assert self._proc and self._proc.stderr
        while True:
            line = self._proc.stderr.readline()
            if not line:
                break
            if self.log_path:
                with self.log_path.open("ab") as log:
                    log.write(line)

    def _fail_all(self, exc: MCPError) -> None:
        with self._lock:
            queues = list(self._queues.values())
            self._queues.clear()
        for q in queues:
            q.put(exc)  # type: ignore[arg-type]

    def eval(self, tcl: str, timeout_s: float = 30.0, *, start_if_needed: bool = True) -> str:
        proc = self._proc
        if proc is None or proc.poll() is not None:
            if not start_if_needed:
                raise MCPError("E_TCL_DIED", "Session is closed", stage="bridge")
            self._proc = None
            self.start()
            proc = self._proc
        assert proc is not None
        with self._lock:
            self._seq += 1
            seq = self._seq
            q: queue.Queue[Any] = queue.Queue(maxsize=1)
            self._queues[seq] = q
        try:
            proc.stdin.write(encode_request(seq, tcl))  # type: ignore[union-attr]
            proc.stdin.flush()  # type: ignore[union-attr]
        except AttributeError as exc:
            self.kill()
            raise MCPError("E_TCL_DIED", "tclsh pipe closed during write",
                           stage="bridge", retryable=True,
                           state_changed="unknown",
                           window_impact="full") from exc
        except (BrokenPipeError, OSError) as exc:
            self._fail_all(MCPError("E_TCL_DIED", f"write failed: {exc}", stage="bridge"))
            self.kill()
            raise MCPError("E_TCL_DIED", "tclsh pipe broken", stage="bridge",
                           retryable=True, state_changed="unknown",
                           window_impact="full") from exc
        try:
            item = q.get(timeout=timeout_s)
        except queue.Empty:
            with self._lock:
                self._queues.pop(seq, None)
            self.kill()
            raise MCPError("E_TCL_TIMEOUT", f"tcl command timed out after {timeout_s}s",
                           stage="bridge", retryable=True,
                           state_changed="unknown", window_impact="full") from None
        if isinstance(item, MCPError):
            raise item
        resp: Response = item
        text = resp.body.decode("utf-8", "replace")
        if not resp.ok:
            raise MCPError("E_TCL_ERROR", text.splitlines()[0][:300] if text else "tcl error",
                           stage="bridge", raw=text, retryable=False,
                           state_changed="unknown")
        return text

    def kill(self) -> None:
        if self._job:
            self._job.close()
            self._job = None
        if self._proc and self._proc.poll() is None:
            self._proc.kill()
        self._proc = None
        self._hello.clear()
        self._hello_line = None
        self._dead.set()

    def interrupt(self) -> None:
        """Interrupt a running request. Its owner closes the bridge after the reader exits."""
        proc = self._proc
        if proc is not None and proc.poll() is None:
            proc.kill()

    def close(self) -> None:
        if self._proc and self._proc.poll() is None:
            try:
                self._proc.stdin.close()  # type: ignore[union-attr]
                self._proc.wait(timeout=2)
            except Exception:
                self.kill()
        if self._job:
            self._job.close()
            self._job = None
        self._proc = None
