"""Find and inspect a Windows DSH desktop installation before installing dependencies."""
from __future__ import annotations

import json
import os
import platform
import struct
import sys
import tempfile
from collections.abc import Iterator
from pathlib import Path

APP = "DeepSeek Harness.exe"
REQUIRED_MODULES = (
    "dsh-app-boot", "dsh-plugin-manager", "dsh-client-ui-plugin-manager",
    "dsh-agent-preset", "dsh-agent-preset-registry", "dsh-client-ui-agent-preset",
    "dsh-tools", "dsh-mcp-client", "dsh-skill", "dsh-tool-skill", "dsh-tool-ask-user",
    "dsh-persona", "dsh-time-context", "dsh-compaction-basic", "dsh-command-compact",
    "dsh-compaction-tool-result-pruner",
)


def _registered_paths() -> Iterator[Path]:
    if sys.platform != "win32":
        return
    import winreg

    uninstall = r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"
    for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        for view in (winreg.KEY_WOW64_64KEY, winreg.KEY_WOW64_32KEY):
            try:
                with winreg.OpenKey(hive, uninstall, 0, winreg.KEY_READ | view) as root:
                    for i in range(winreg.QueryInfoKey(root)[0]):
                        try:
                            with winreg.OpenKey(root, winreg.EnumKey(root, i)) as app:
                                if winreg.QueryValueEx(app, "DisplayName")[0] == "DeepSeek Harness":
                                    folder = winreg.QueryValueEx(app, "InstallLocation")[0]
                                    yield Path(os.path.expandvars(folder)) / APP
                        except OSError:
                            continue
            except OSError:
                continue


def _candidates() -> Iterator[Path]:
    yield from _registered_paths()
    for key in ("LOCALAPPDATA", "ProgramFiles", "ProgramFiles(x86)"):
        if home := os.getenv(key):
            root = Path(home) / "Programs" if key == "LOCALAPPDATA" else Path(home)
            yield root / "DeepSeek Harness" / APP
            yield root / "deepseek-harness" / APP
    for folder in os.get_exec_path():
        yield Path(folder) / APP


def desktop_executable(override: Path | None = None) -> Path:
    """An explicit application path takes precedence over all automatic searches."""
    selected = override or os.getenv("DSH_EXE")
    if selected:
        exe = Path(selected).expanduser().resolve()
        if not exe.is_file():
            raise ValueError(f"指定的 Harness 程序不存在，请检查 --dsh-exe 或 DSH_EXE。{exe}")
        return exe
    for candidate in _candidates():
        if candidate.is_absolute() and candidate.is_file():
            return candidate.resolve()
    raise ValueError(f"未找到 DeepSeek Harness，请安装桌面版或用 --dsh-exe 指定 {APP}。")


def _inspect(read, exists) -> dict:
    app = read("package.json")
    if (app.get("name") != "@deepseek-ai/dsh-desktop"
            or not isinstance(app.get("version"), str) or not app["version"].strip()):
        raise ValueError("程序清单与 DeepSeek Harness 桌面版不符，请检查 --dsh-exe。")
    modules = {}
    for name in REQUIRED_MODULES:
        prefix = f"dsh/node_modules/@deepseek-ai/{name}/"
        if not exists(prefix + "package.json"):
            continue
        package = read(prefix + "package.json")
        entry = package.get("main") or "lib/index.js"
        if (package.get("name") == f"@deepseek-ai/{name}"
                and isinstance(package.get("version"), str) and package["version"].strip()
                and exists(prefix + entry.removeprefix("./"))):
            modules[name] = package["version"]
    # DSH checks engines.dsh against dsh-app-boot, including pre-release suffixes.
    return {
        "version": app["version"],
        "runtime_version": modules.get("dsh-app-boot"),
        "modules": sorted(modules),
        "missing": sorted(set(REQUIRED_MODULES) - modules.keys()),
    }


def _inspect_asar(archive: Path) -> dict:
    """Read only the Electron ASAR index and selected package manifests."""
    with archive.open("rb") as stream:
        # The first Pickle holds the size of the second, whose string is the file index.
        tag, size, payload, length = struct.unpack("<4I", stream.read(16))
        if tag != 4 or size != payload + 4 or not 0 < length <= size - 8 <= 64 * 1024**2:
            raise ValueError("无法识别 Harness 的 app.asar 文件头。")
        index = json.loads(stream.read(length))
        end = archive.stat().st_size
        unpacked = archive.with_suffix(".asar.unpacked")

        def entry(path):
            node = index
            for part in path.split("/"):
                node = node.get("files", {}).get(part, {})
            return node

        def exists(path):
            node = entry(path)
            if node.get("unpacked"):
                return (unpacked / path).is_file()
            offset = int(node.get("offset", -1))
            return offset >= 0 and 0 < node.get("size", 0) <= end - 8 - size - offset

        def read(path):
            node = entry(path)
            if not exists(path) or node["size"] > 4 * 1024**2:
                raise ValueError(f"Harness 安装包内的 {path} 缺失或损坏。")
            if node.get("unpacked"):
                return json.loads((unpacked / path).read_bytes())
            stream.seek(8 + size + int(node["offset"]))
            return json.loads(stream.read(node["size"]))

        return _inspect(read, exists)


def inspect_desktop(exe: Path) -> dict:
    """Read the application and plugin host versions without running Electron."""
    resources = exe.parent / "resources"
    archive = resources / "app.asar"
    try:
        if archive.is_file():
            info = _inspect_asar(archive)
        else:
            folder = resources / "app"
            info = _inspect(lambda p: json.loads((folder / p).read_bytes()),
                            lambda p: (folder / p).is_file())
    except (OSError, KeyError, TypeError, AttributeError, struct.error, json.JSONDecodeError) as e:
        raise ValueError(f"无法读取 Harness 应用清单，请确认桌面版安装完整。{resources}") from e
    return {"exe": str(exe), **info}


def preflight(root: Path, profile: Path, override: Path | None = None) -> dict:
    """Check local prerequisites before pip or changes to the desktop profile."""
    if sys.platform != "win32" or platform.machine().lower() not in {"amd64", "x86_64"}:
        raise ValueError("TestCenter 助手需要 Windows x64。")
    if sys.version_info < (3, 10) or sys.maxsize <= 2**32:
        raise ValueError("请安装 Python 3.10 或更高版本的 x64 解释器。")
    for folder, filename in ((root, "pyproject.toml"), (profile, "cordis.yml")):
        target = folder / filename
        if not target.is_file() or not os.access(target, os.R_OK):
            raise ValueError(f"无法读取 {target}。请完整解压项目，启动一次 DSH 或指定 --profile。")
        try:
            with tempfile.TemporaryFile(dir=folder):
                pass
        except OSError as exc:
            raise ValueError(f"目录不可写，请检查当前账号的权限。{folder}") from exc
    info = inspect_desktop(desktop_executable(override))
    if info["missing"]:
        missing = "、".join(info["missing"])
        raise ValueError(f"Harness {info['version']} 缺少以下内置组件，请检查安装。{missing}")
    return {**info, "python": platform.python_version(), "platform": "Windows x64",
            "profile": str(profile)}
