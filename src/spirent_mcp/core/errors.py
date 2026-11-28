"""Structured error envelope shared by all tools."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass
class MCPError(Exception):
    code: str
    message: str
    stage: str = "unknown"
    object: str | None = None
    retryable: bool = False
    state_changed: str = "no"  # no | yes | unknown
    window_impact: str = "none"  # none | partial | full
    raw: str | None = None
    raw_ref: str | None = None
    next_actions: list[dict[str, Any]] = field(default_factory=list)
    plan_edits: list[dict[str, Any]] = field(default_factory=list)

    def __str__(self) -> str:  # pragma: no cover - convenience
        return f"{self.code}: {self.message}"

    def envelope(self) -> dict[str, Any]:
        err: dict[str, Any] = {
            "code": self.code,
            "message": self.message,
            "object": self.object,
            "retryable": self.retryable,
            "state_changed": self.state_changed,
            "window_impact": self.window_impact,
            "next_actions": self.next_actions,
            "suggested_plan_edits": self.plan_edits,
        }
        if self.raw:
            err["raw"] = self.raw[:2048]
        if self.raw_ref:
            err["raw_ref"] = self.raw_ref
        return {
            "ok": False,
            "envelope_version": "1.0",
            "stage": self.stage,
            "error": err,
        }

