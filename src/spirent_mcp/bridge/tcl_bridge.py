"""Long-lived tclsh bridge: framing, timeouts, crash detection, Job Object."""
from __future__ import annotations

import os
import queue
import subprocess
import sys
import threading
from dataclasses import dataclass, field
from pathlib import Path

from ..core.errors import MCPError
from .job_object import CREATE_SUSPENDED, JobObject
from .protocol import Response, ResponseParser, encode_request

CREATE_NO_WINDOW = 0x08000000


@dataclass
class _Session:
    job: JobObject
    proc: subprocess.Popen | None = None
    ready: threading.Event = field(default_factory=threading.Event)
    hello: str = ""
    error: MCPError | None = None
    queues: dict[int, queue.Queue[Response | MCPError]] = field(default_factory=dict)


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
        self._session: _Session | None = None
        self._lock = threading.Lock()
        self._seq = 0
        self._interrupted = threading.Event()

    def start(self) -> str:
        return self._start_session(allow_start=True).hello

    def _start_session(self, *, allow_start: bool) -> _Session:
        with self._lock:
            self._check_interrupted()
            session = self._session
            needs_start = session is None or session.error is not None or (
                session.proc is not None and session.proc.poll() is not None
            )
            if needs_start:
                if not allow_start:
                    raise MCPError("E_TCL_DIED", "Session is closed")
                if session is not None:
                    self._end(session, MCPError("E_TCL_DIED", "tclsh exited"))
                try:
                    session = self._session = _Session(JobObject(required=True))
                except OSError as exc:
                    raise MCPError("E_TCL_BOOT", f"Cannot create tclsh Job Object: {exc}") from exc
        assert session is not None
        if needs_start:
            self._launch(session)
        session.ready.wait(self.boot_timeout)
        with self._lock:
            self._check_interrupted()
            if not session.ready.is_set():
                self._end(session, MCPError("E_TCL_TIMEOUT", "tclsh boot timeout"))
            if session.error is not None:
                raise session.error
        return session

    def _launch(self, session: _Session) -> None:
        env = dict(self.env) if self.env is not None else os.environ.copy()
        env["STC_TCL_LIB_DIR"] = self.lib_dir
        flags = CREATE_NO_WINDOW | CREATE_SUSPENDED if sys.platform == "win32" else 0
        try:
            proc = subprocess.Popen(
                [self.tclsh, str(self.boot_path)],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                env=env, cwd=self.cwd, creationflags=flags,
            )
        except (OSError, TypeError, ValueError) as exc:
            with self._lock:
                self._end(session, MCPError("E_TCL_BOOT", f"Cannot launch tclsh: {exc}"))
            return

        with self._lock:
            session.proc = proc
            try:
                self._check_interrupted()
                if session.error is not None:
                    raise session.error
                if flags:
                    if not session.job.assign(proc):
                        raise OSError("Could not assign tclsh to its Job Object")
                    self._check_interrupted()
                    session.job.resume(proc)
                threading.Thread(target=self._reader, args=(session, proc), daemon=True).start()
                threading.Thread(target=self._drain_stderr, args=(proc,), daemon=True).start()
            except (OSError, RuntimeError) as exc:
                self._end(session, MCPError("E_TCL_BOOT", f"Cannot start tclsh in its job: {exc}"))
            except MCPError as exc:
                self._end(session, exc)
            else:
                return
        proc.wait()
        for pipe in (proc.stdin, proc.stdout, proc.stderr):
            if pipe is not None:
                pipe.close()

    def _reader(self, session: _Session, proc: subprocess.Popen) -> None:
        assert proc.stdout is not None
        pending = b""
        hello_done = False
        parser = ResponseParser()
        try:
            with proc.stdout:
                while chunk := proc.stdout.read1(4096):
                    if not hello_done:
                        pending += chunk
                        line, separator, chunk = pending.partition(b"\n")
                        if not separator:
                            continue
                        with self._lock:
                            if session.error is not None:
                                return
                            session.hello = line.decode("utf-8", "replace")
                            if not session.hello.startswith("HELLO 1"):
                                self._end(session, MCPError(
                                    "E_TCL_BOOT", f"tclsh boot failed: {session.hello}",
                                    raw=session.hello,
                                ))
                                return
                            session.ready.set()
                        hello_done = True
                    self._dispatch(session, parser, chunk)
        finally:
            with self._lock:
                self._end(session, MCPError("E_TCL_DIED", "tclsh exited"))

    def _dispatch(self, session: _Session, parser: ResponseParser, data: bytes) -> None:
        for resp in parser.feed(data):
            with self._lock:
                q = session.queues.pop(resp.seq, None)
                if q is not None:
                    q.put(resp)
        if self.log_path and parser.noise:
            with self.log_path.open("ab") as log:
                log.write(parser.noise)
            parser.noise.clear()

    def _drain_stderr(self, proc: subprocess.Popen) -> None:
        assert proc.stderr is not None
        with proc.stderr:
            for line in proc.stderr:
                if self.log_path:
                    with self.log_path.open("ab") as log:
                        log.write(line)

    def _check_interrupted(self) -> None:
        if self._interrupted.is_set():
            raise MCPError("E_TCL_DIED", "tclsh interrupted")

    def _end(self, session: _Session, error: MCPError) -> None:
        """Terminate the session and wake waiters. Called with the lock held."""
        session.job.close()
        if session.proc is not None and session.proc.poll() is None:
            session.proc.kill()
        if session.error is None:
            session.error = error
        session.ready.set()
        for q in session.queues.values():
            q.put(session.error)
        session.queues.clear()

    def eval(self, tcl: str, timeout_s: float = 30.0, *, start_if_needed: bool = True) -> str:
        session = self._start_session(allow_start=start_if_needed)
        proc = session.proc
        assert proc is not None and proc.stdin is not None
        with self._lock:
            self._check_interrupted()
            if session.error is not None:
                raise session.error
            self._seq += 1
            seq = self._seq
            q: queue.Queue[Response | MCPError] = queue.Queue(maxsize=1)
            session.queues[seq] = q
        try:
            proc.stdin.write(encode_request(seq, tcl))
            proc.stdin.flush()
        except (OSError, ValueError) as exc:
            with self._lock:
                self._end(session, MCPError("E_TCL_DIED", f"write failed: {exc}"))
            raise MCPError("E_TCL_DIED", "tclsh pipe closed during write") from exc
        try:
            item = q.get(timeout=timeout_s)
        except queue.Empty:
            with self._lock:
                session.queues.pop(seq, None)
                self._end(session, MCPError("E_TCL_TIMEOUT", "tcl command timed out"))
            raise MCPError("E_TCL_TIMEOUT", f"tcl command timed out after {timeout_s}s") from None
        self._check_interrupted()
        if isinstance(item, MCPError):
            raise item
        text = item.body.decode("utf-8", "replace")
        if not item.ok:
            raise MCPError("E_TCL_ERROR", text.splitlines()[0][:300] if text else "tcl error",
                           raw=text)
        return text

    def kill(self) -> None:
        with self._lock:
            if self._session is not None:
                self._end(self._session, MCPError("E_TCL_DIED", "tclsh killed"))

    def interrupt(self) -> None:
        """Cancel startup or evaluation and terminate the Windows process tree."""
        self._interrupted.set()
        with self._lock:
            if self._session is not None:
                self._end(self._session, MCPError("E_TCL_DIED", "tclsh interrupted"))

    def close(self) -> None:
        with self._lock:
            session = self._session
            if session is None:
                return
            proc = session.proc
            if proc is None:
                self._end(session, MCPError("E_TCL_DIED", "Session is closed"))
                self._session = None
                return
        assert proc.stdin is not None
        try:
            proc.stdin.close()
            proc.wait(timeout=2)
        except (OSError, subprocess.TimeoutExpired):
            pass
        finally:
            with self._lock:
                self._end(session, MCPError("E_TCL_DIED", "Session is closed"))
                if self._session is session:
                    self._session = None
            proc.wait()
