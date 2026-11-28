"""A bridge or lab validation error with the original vendor message when available."""

from dataclasses import dataclass


@dataclass
class MCPError(Exception):
    code: str
    message: str
    raw: str | None = None

    def __str__(self) -> str:
        return f"{self.code}: {self.message}"
