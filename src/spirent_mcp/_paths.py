"""Read packaged resources in place and keep exported results writable."""
import os
from pathlib import Path


def _roots(package: Path) -> tuple[Path, Path]:
    project = package.parent.parent
    if package.parent.name == "src" and (project / "pyproject.toml").is_file():
        return project, project / "output"
    local = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
    return package, local / "SpirentSTCMCP" / "output"


ROOT, OUTPUT = _roots(Path(__file__).resolve().parent)
