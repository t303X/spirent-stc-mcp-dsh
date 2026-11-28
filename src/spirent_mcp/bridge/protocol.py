"""Framing between Python and tclsh.

Request:  REQ <seq> <nbytes>\\n<body bytes>\\n
Response: RES <seq> OK|ERR <base64 body>\\n

Requests use a byte length. Responses use base64 so Tcl's string/byte length
ambiguity (cp936/UTF-8) cannot desync the stream; a response is always one line.
"""
from __future__ import annotations

import base64
from dataclasses import dataclass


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
            if not line.startswith(b"RES "):
                self.noise.extend(line + b"\n")
                continue
            parts = line.split(b" ")
            if len(parts) != 4:
                self.noise.extend(line + b"\n")
                continue
            try:
                seq = int(parts[1])
                body = base64.b64decode(parts[3], validate=True)
            except (ValueError, TypeError):
                self.noise.extend(line + b"\n")
                continue
            out.append(Response(seq, parts[2] == b"OK", body))
        return out
