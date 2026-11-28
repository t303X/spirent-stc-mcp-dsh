import sys
from pathlib import Path

import pytest

TOOLKIT = Path(__file__).resolve().parents[1]
REPO = TOOLKIT.parent
for path in (REPO / "src", TOOLKIT / "src"):
    text = str(path)
    if text not in sys.path:
        sys.path.insert(0, text)


@pytest.fixture(autouse=True)
def _isolate_verification(monkeypatch, tmp_path):
    """Keep unit tests independent of the host's real-chassis evidence file."""
    from stc_toolkit import gate

    monkeypatch.setattr(gate, "VERIFICATION_FILE", tmp_path / "api_verification.json")
    monkeypatch.setattr(gate, "_SHA_CACHE", {})
