"""Framing between Python and tclsh.

Request:  REQ <seq> <nbytes>\\n<body bytes>\\n
Response: RES <seq> OK|ERR <base64 body>\\n

Requests use a byte length. Responses use base64 so Tcl's string/byte length
ambiguity (cp936/UTF-8) cannot desync the stream; a response is always one line.

Vendor output is not framed. A ``puts -nonewline`` banner can glue the next
response to unrelated text, so every complete line is re-synchronized by
searching for a parseable ``RES`` frame instead of discarding the whole line.
"""
from __future__ import annotations

import base64
from dataclasses import dataclass

from ..core.errors import MCPError

NOISE_LIMIT = 64 * 1024
MAX_PENDING = 8 * 1024 * 1024
RES_PREFIX = b"RES "


@dataclass
class Response:
    seq: int
    ok: bool
    body: bytes


def encode_request(seq: int, tcl: str) -> bytes:
    body = tcl.encode("utf-8")
    return b"REQ %d %d\n" % (seq, len(body)) + body + b"\n"


def encode_response(seq: int, ok: bool, body: bytes) -> bytes:
    status = b"OK" if ok else b"ERR"
    return b"RES %d %s %s\n" % (seq, status, base64.b64encode(body))


def decode_response(line: bytes) -> Response | None:
    """Parse one complete ``RES`` frame, or return None when it is not one."""
    if not line.startswith(RES_PREFIX):
        return None
    parts = line.split(b" ")
    if len(parts) != 4 or parts[2] not in (b"OK", b"ERR"):
        return None
    try:
        seq = int(parts[1])
        body = base64.b64decode(parts[3], validate=True)
    except (ValueError, TypeError):
        return None
    return Response(seq, parts[2] == b"OK", body)


class ResponseParser:
    def __init__(self) -> None:
        self._buf = bytearray()
        self.noise = bytearray()

    def feed(self, data: bytes) -> list[Response]:
        self._buf.extend(data)
        out: list[Response] = []
        while True:
            idx = self._buf.find(b"\n")
            if idx < 0:
                break
            line = bytes(self._buf[:idx])
            del self._buf[:idx + 1]
            self._consume(line, out)
        if len(self._buf) > MAX_PENDING:
            pending = len(self._buf)
            self._buf.clear()
            raise MCPError(
                "E_TCL_PROTOCOL",
                f"tclsh sent {pending} bytes without a line break; response stream is unframed",
            )
        return out

    def _consume(self, line: bytes, out: list[Response]) -> None:
        response = decode_response(line)
        if response is not None:
            out.append(response)
            return
        # Unframed vendor output may be glued in front of the next response.
        start = line.find(RES_PREFIX, 1)
        while start > 0:
            response = decode_response(line[start:])
            if response is not None:
                self._add_noise(line[:start])
                out.append(response)
                return
            start = line.find(RES_PREFIX, start + 1)
        self._add_noise(line + b"\n")

    def _add_noise(self, data: bytes) -> None:
        """Keep only the tail of unframed output so a chatty vendor cannot grow it."""
        self.noise.extend(data)
        if len(self.noise) > NOISE_LIMIT:
            del self.noise[:-NOISE_LIMIT]
