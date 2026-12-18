"""Build and verify a clean source delivery ZIP without .git, .venv, or output artifacts."""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
REQUIRED_FILES = (
    "INSTALL.md",
    "TestCenter.cmd",
    "docs/vendor-runtime.md",
    "pyproject.toml",
    "config/labs.json",
    "capabilities/api_catalog.json",
    "capabilities/command_policy.json",
    "capabilities/methodologies.json",
    "dsh/package.json",
    "dsh/icon.svg",
    "dsh/locale/en.json",
    "dsh/locale/zh.json",
    "dsh/skill.mjs",
    "dsh/tool-scope.mjs",
    "dsh/testcenter/SKILL.md",
    "dsh/testcenter/references/methods-and-report.md",
    "scripts/register_dsh.py",
    "scripts/dsh_runtime.py",
    "scripts/check_dsh.mjs",
    "scripts/setup_dsh.py",
    "src/spirent_mcp/_paths.py",
    "src/spirent_mcp/server.py",
    "src/spirent_mcp/report_docx.py",
    "src/spirent_mcp/verdict.py",
    "src/spirent_mcp/templates/testcase_template.docx",
)
TCL_REQUIRED = (
    "tclx8.6/pkgIndex.tcl", "tclx8.6/tclx86.dll", "tdom0.9.6/pkgIndex.tcl",
    "tdom0.9.6/tdom096t.dll", "tcllib/pkgIndex.tcl", "tcllib/rest/rest.tcl",
    "licenses/-license.txt", "licenses/tdom-license.txt", "licenses/tdom-gumbo-license.txt",
    "licenses/tcllib-license.txt", "licenses/tclx-license.txt",
)
PYTHON_REQUIRED = ("python.exe", "python311.dll", "python311.zip", "python311._pth", "LICENSE.txt")
SITE = Path("Lib/site-packages")


def _python_file(rel: Path) -> bool:
    if rel.parts[:2] == SITE.parts:
        # pip creates entry-point executables containing the builder's absolute path.
        return not ({"bin", "Scripts", "__pycache__"} & set(rel.parts)) and rel.suffix not in {
            ".pyc", ".exe", ".log",
        }
    return len(rel.parts) == 1 and (
        rel.name in PYTHON_REQUIRED or rel.suffix in {".pyd", ".dll"}
    )


def _bundle_python(zf: zipfile.ZipFile, root: Path, prefix: str,
                   embed: Path, wheels: Path) -> None:
    """Use the official embeddable interpreter and a fresh, offline wheel install."""
    if sys.version_info[:2] != (3, 11) or sys.platform != "win32" or sys.maxsize <= 2**32:
        raise ValueError("Build the embedded runtime with Windows Python 3.11 x64.")
    import tomllib
    with (root / "pyproject.toml").open("rb") as manifest:
        dependencies = tomllib.load(manifest)["project"]["dependencies"]
    base = Path(prefix) / "runtime/python"
    with zipfile.ZipFile(embed) as source:
        if not set(PYTHON_REQUIRED).issubset(source.namelist()):
            raise ValueError("Expected the official Windows x64 Python 3.11 embeddable ZIP.")
        for name in source.namelist():
            if Path(name).name == name and name != "python311._pth" and _python_file(Path(name)):
                zf.writestr((base / name).as_posix(), source.read(name))
    zf.writestr((base / "python311._pth").as_posix(),
                "python311.zip\n.\n../../src\n../../scripts\nLib/site-packages\nimport site\n")
    with tempfile.TemporaryDirectory() as temp:
        subprocess.run([sys.executable, "-I", "-m", "pip", "--isolated", "install", "--quiet",
                        "--disable-pip-version-check", "--no-compile", "--no-index",
                        "--only-binary=:all:", "--find-links", str(wheels), "--target", temp,
                        *dependencies], check=True)
        for path in sorted(Path(temp).rglob("*")):
            rel = SITE / path.relative_to(temp)
            if path.is_file() and _python_file(rel):
                zf.write(path, (base / rel).as_posix())


def _tcl_file(rel: Path) -> bool:
    return rel.as_posix() in TCL_REQUIRED or (
        len(rel.parts) > 1 and rel.parts[0] in {"tclx8.6", "tdom0.9.6", "tcllib"}
        and (rel.suffix.lower() in {".tcl", ".msg", ".terms"} or rel.name == "tcllibc.dll")
    )


def _is_clean_relative(rel: Path) -> bool:
    if rel.is_absolute() or ".." in rel.parts:
        return False
    if rel.parts[:2] == ("runtime", "5.18"):
        return _tcl_file(Path(*rel.parts[2:]))
    if rel.parts[:2] == ("runtime", "python"):
        return _python_file(Path(*rel.parts[2:]))
    return rel.as_posix() in REQUIRED_FILES or (
        rel.parts[:2] == ("src", "spirent_mcp") and rel.suffix in {".py", ".tcl"}
    )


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
        if rel.parts[0] != "runtime" and _is_clean_relative(rel) and (root / rel).is_file():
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
    if any(n.startswith("runtime/5.18/") for n in present):
        missing.extend(f"runtime/5.18/{n}" for n in TCL_REQUIRED
                       if f"runtime/5.18/{n}" not in present)
    if any(n.startswith("runtime/python/") for n in present):
        required = (*PYTHON_REQUIRED, "Lib/site-packages/mcp/__init__.py",
                    "Lib/site-packages/docx/__init__.py", "Lib/site-packages/PIL/__init__.py")
        missing.extend(f"runtime/python/{n}" for n in required
                       if f"runtime/python/{n}" not in present)
    if missing:
        raise ValueError(f"Delivery archive missing required files: {missing}")
    return names


def build_package(output: Path, root: Path = ROOT, prefix: str = "project", *,
                  tcl_runtime: Path | None = None, python_embed: Path | None = None,
                  wheels: Path | None = None) -> Path:
    """Create and verify a clean source delivery archive."""
    if (python_embed is None) != (wheels is None):
        raise ValueError("Supply --python-embed and --wheels together.")
    files = collect_delivery_files(root)
    labs = json.loads((root / "config/labs.json").read_text(encoding="utf-8-sig"))
    if any(lab.get("mode") != "offline" for lab in labs.values()):
        raise ValueError("Keep live labs outside the package and use STC_LABS_FILE.")
    entries = {rel: root / rel for rel in files}
    if tcl_runtime is not None:
        for name in TCL_REQUIRED:
            if not (tcl_runtime / name).is_file():
                raise ValueError(f"Missing Tcl dependency: {name}")
        for path in sorted(tcl_runtime.rglob("*")):
            rel = path.relative_to(tcl_runtime)
            if _tcl_file(rel) and path.is_file():
                entries[Path("runtime/5.18") / rel] = path
    output.parent.mkdir(parents=True, exist_ok=True)
    staged = output.with_suffix(".tmp.zip")
    try:
        with zipfile.ZipFile(staged, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
            for rel, path in entries.items():
                arcname = f"{prefix}/{rel.as_posix()}" if prefix else rel.as_posix()
                zf.write(path, arcname=arcname)
            if python_embed and wheels:
                _bundle_python(zf, root, prefix, python_embed, wheels)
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
    parser.add_argument("--tcl-runtime", type=Path, help="Managed 5.18 Tcl extension directory")
    parser.add_argument("--python-embed", type=Path, help="CPython 3.11 x64 embeddable ZIP")
    parser.add_argument("--wheels", type=Path, help="Offline Windows x64 Python 3.11 wheel folder")
    parser.add_argument("--check", type=Path, default=None, help="Verify an existing ZIP")
    args = parser.parse_args(argv)

    if args.check is not None:
        names = verify_archive(args.check)
        print(f"OK: {args.check} ({len(names)} entries)")
        return 0
    if args.dry_run:
        files = collect_delivery_files(ROOT)
        print(f"OK: {len(files)} clean files ready for delivery")
        return 0
    archive = build_package(args.output, ROOT, tcl_runtime=args.tcl_runtime,
                            python_embed=args.python_embed, wheels=args.wheels)
    print(f"OK: built {archive} ({archive.stat().st_size} bytes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
