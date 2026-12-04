"""Build and verify a clean source delivery ZIP without .git, .venv, or output artifacts."""
from __future__ import annotations

import argparse
import subprocess
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
EXCLUDED_TOP_DIRS = frozenset({
    ".git",
    ".pytest_cache",
    ".ruff_cache",
    ".venv",
    "Microsoft",
    "agent_runs",
    "dist",
    "node_modules",
    "output",
    "参考资料",
})
EXCLUDED_PARTS = frozenset(EXCLUDED_TOP_DIRS | {"__pycache__"})
EXCLUDED_SUFFIXES = frozenset({".pyc", ".pyo", ".zip"})
REQUIRED_FILES = (
    "README.md",
    "INSTALL.md",
    "AGENTS.md",
    "CHANGELOG.md",
    "pyproject.toml",
    "config/labs.json",
    "capabilities/api_catalog.json",
    "capabilities/command_policy.json",
    "dsh/skill.mjs",
    "dsh/tool-scope.mjs",
    "dsh/testcenter/SKILL.md",
    "dsh/testcenter/references/methods-and-report.md",
    "scripts/register_dsh.py",
    "src/spirent_mcp/server.py",
    "src/spirent_mcp/report_docx.py",
    "src/spirent_mcp/verdict.py",
    "src/spirent_mcp/templates/testcase_template.docx",
)


def _is_clean_relative(rel: Path) -> bool:
    if not rel.parts:
        return False
    if any(part in EXCLUDED_PARTS for part in rel.parts):
        return False
    if rel.suffix.lower() in EXCLUDED_SUFFIXES:
        return False
    return True


def collect_delivery_files(root: Path = ROOT) -> list[Path]:
    """Return sorted relative paths of git-tracked clean project files."""
    if not (root / ".git").exists():
        raise RuntimeError(f"{root} is not a git checkout; packaging requires a git repository")
    proc = subprocess.run(
        ["git", "ls-files", "-z"],
        cwd=root,
        capture_output=True,
        check=True,
    )
    items: list[Path] = []
    for raw in proc.stdout.split(b"\0"):
        if not raw:
            continue
        rel = Path(raw.decode("utf-8"))
        if _is_clean_relative(rel) and (root / rel).is_file():
            items.append(rel)
    return sorted(items)


def verify_archive(archive: Path, prefix: str = "project") -> list[str]:
    """Validate that a delivery archive contains required files and zero excluded artifacts."""
    with zipfile.ZipFile(archive, "r") as zf:
        names = zf.namelist()
    stripped = []
    for name in names:
        rel = Path(name)
        if prefix:
            if not rel.parts or rel.parts[0] != prefix:
                raise ValueError(f"Archive entry missing expected {prefix}/ root: {name}")
            rel = Path(*rel.parts[1:])
        if not _is_clean_relative(rel):
            raise ValueError(f"Excluded artifact found in delivery archive: {name}")
        stripped.append(rel.as_posix())
    present = set(stripped)
    missing = [item for item in REQUIRED_FILES if item not in present]
    if missing:
        raise ValueError(f"Delivery archive missing required files: {missing}")
    return names


def build_package(output: Path, root: Path = ROOT, prefix: str = "project") -> Path:
    """Create and verify a clean source delivery archive."""
    files = collect_delivery_files(root)
    present = {rel.as_posix() for rel in files}
    missing = [item for item in REQUIRED_FILES if item not in present]
    if missing:
        raise ValueError(f"Repository missing required delivery files: {missing}")
    output.parent.mkdir(parents=True, exist_ok=True)
    staged = output.with_suffix(".tmp.zip")
    try:
        with zipfile.ZipFile(staged, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
            for rel in files:
                arcname = f"{prefix}/{rel.as_posix()}" if prefix else rel.as_posix()
                zf.write(root / rel, arcname=arcname)
        verify_archive(staged, prefix=prefix)
        staged.replace(output)
    finally:
        staged.unlink(missing_ok=True)
    return output


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--output",
        type=Path,
        default=ROOT / "output" / "dist" / "spirent-stc-mcp-delivery.zip",
        help="Destination ZIP path",
    )
    parser.add_argument("--dry-run", action="store_true", help="List files without writing ZIP")
    parser.add_argument("--check", type=Path, default=None, help="Verify an existing ZIP")
    args = parser.parse_args(argv)

    if args.check is not None:
        names = verify_archive(args.check)
        print(f"OK: {args.check} ({len(names)} entries)")
        return 0
    files = collect_delivery_files(ROOT)
    if args.dry_run:
        print(f"OK: {len(files)} clean files ready for delivery")
        return 0
    archive = build_package(args.output, ROOT)
    print(f"OK: built {archive} ({archive.stat().st_size} bytes, {len(files)} files)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
