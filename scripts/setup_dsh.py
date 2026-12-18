"""Install, diagnose or remove the local TestCenter preset for DeepSeek Harness."""
import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import register_dsh
from dsh_runtime import preflight

ROOT = register_dsh.ROOT
ENV = ROOT / ".venv"
PYTHON = register_dsh.project_python()
BUNDLED = PYTHON.is_relative_to(ROOT / "runtime")
OWNED = ENV / ".testcenter-managed"


def install_dependencies() -> None:
    if not ENV.exists():
        print("正在创建本项目专用的 Python 环境…", flush=True)
        subprocess.run([sys.executable, "-m", "venv", str(ENV)], check=True)
        OWNED.touch()
    if not PYTHON.is_file() or not (ENV / "pyvenv.cfg").is_file():
        raise ValueError("项目下已有不完整的 .venv，请检查该目录或重新解压到空目录。")
    print("正在安装 MCP 运行依赖…", flush=True)
    subprocess.run([str(PYTHON), "-I", "-m", "pip", "install", "--disable-pip-version-check",
                    "--quiet", "-e", str(ROOT)], check=True)


def check_harness(profile: Path, exe: Path | None) -> None:
    info = preflight(ROOT, profile, exe)
    print(f"Windows x64 · Python {info['python']} · Harness {info['version']} · "
          f"宿主 {info['runtime_version']} · {len(info['modules'])} 项内置组件", flush=True)
    if info["runtime_version"] != "0.3.0-rc.2":
        print("此版本尚未完成桌面开关实测，将用本机 Harness 加载器检查插件。", flush=True)
    # Some Harness versions normalize profiles on load. Use a disposable profile.
    with tempfile.TemporaryDirectory(prefix="stc-dsh-") as temp:
        test = Path(temp)
        plugin = test / "node_modules" / register_dsh.NAME
        plugin.mkdir(parents=True)
        shutil.copyfile(ROOT / "dsh/package.json", plugin / "package.json")
        (plugin / "cordis.patch.yml").write_text(register_dsh.build_bundle_patch(),
                                                encoding="utf-8")
        (test / "package.json").write_text(json.dumps({
            "dsh": {"profile": {"bundles": [register_dsh.NAME]}},
        }), encoding="utf-8")
        probe = subprocess.run(
            [info["exe"], "--expose-internals", str(ROOT / "scripts/check_dsh.mjs"), temp],
            env=dict(os.environ, ELECTRON_RUN_AS_NODE="1", DSH_HOME=temp),
            timeout=30, capture_output=True, text=True, encoding="utf-8", errors="replace",
        )
        if probe.returncode or "TestCenter" not in probe.stdout:
            raise ValueError(f"Harness 未能加载插件，请检查宿主版本。{probe.stderr[:800]}")
        print(probe.stdout.strip(), flush=True)


def check_runtime() -> None:
    sys.path.insert(0, str(ROOT / "src"))
    from spirent_mcp.vendor_runtime import discover_runtime
    print("正在检查 TestCenter 5.18 和 Tcl 扩展，仅启动本机回环会话…", flush=True)
    result = discover_runtime().check()
    print(" · ".join(f"{k} {v}" for k, v in result["versions"].items()), flush=True)


def uninstall(profile: Path) -> None:
    register_dsh.register(profile, remove=True)
    if not BUNDLED and OWNED.is_file() and ENV.resolve() == ROOT.resolve() / ".venv":
        if Path(sys.prefix).resolve() == ENV.resolve():
            print("当前正在使用项目环境，已保留 .venv。")
        else:
            shutil.rmtree(ENV)
    print("已移除 TestCenter 注册，保留项目目录和实验结果。请完全退出并重启 DSH。")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("install", "check", "uninstall"),
                        default="install", nargs="?")
    parser.add_argument("--profile", type=Path, default=register_dsh.default_profile())
    parser.add_argument("--dsh-exe", type=Path, help="Path to DeepSeek Harness.exe")
    args = parser.parse_args()
    profile = args.profile.resolve()
    try:
        if not (profile / "cordis.yml").is_file():
            raise ValueError(f"未找到 DSH 配置目录 {profile}。请先启动一次 DSH，或指定 --profile。")
        if args.action == "uninstall":
            uninstall(profile)
            return 0
        check_harness(profile, args.dsh_exe)
        check_runtime()
        if BUNDLED:
            print("使用随包附带的 Python 和 MCP 依赖。", flush=True)
        elif args.action == "install":
            install_dependencies()
        if not PYTHON.is_file():
            raise ValueError("未找到项目 Python 环境，请先运行 TestCenter.cmd install。")
        subprocess.run([str(PYTHON), "-I", "-c", "import spirent_mcp.server"],
                       cwd=ROOT, check=True)
        if args.action == "install":
            register_dsh.register(profile)
            print("安装成功。请完全退出 DSH（含托盘）并重开。")
        if register_dsh.plugin_status(profile):
            print("TestCenter 插件已启用。在新任务的 Agent 预设里选择 TestCenter。")
        else:
            print("TestCenter 插件已安装，当前已禁用。可在插件列表中开启。")
        return 0
    except subprocess.TimeoutExpired:
        print("Harness 加载器未能在 30 秒内响应。", file=sys.stderr)
    except subprocess.CalledProcessError:
        print("安装或检测失败，请检查上方错误及 INSTALL.md。尚未写入 DSH 注册。", file=sys.stderr)
    except (OSError, RuntimeError, ValueError) as exc:
        print(f"TestCenter 操作失败。{exc}", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
