"""Entry point for ``python -m spirent_mcp`` (same stdio server as server.py)."""
from __future__ import annotations

from .server import main

if __name__ == "__main__":
    main()
