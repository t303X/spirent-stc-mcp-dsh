"""Install, diagnose or remove the local TestCenter preset for DeepSeek Harness."""
import argparse
import shutil
import subprocess
import sys
from pathlib import Path

import register_dsh

ROOT = register_dsh.ROOT
ENV = ROOT / ".venv"
PYTHON = ENV / "Scripts/python.exe"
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


def check_runtime() -> None:
    if not PYTHON.is_file():
        raise ValueError("未找到项目 Python 环境，请先运行 TestCenter.cmd install。")
    print("正在检查 MCP、TestCenter 5.18 和 Tcl 扩展，仅启动本机回环会话…", flush=True)
    # Same isolated interpreter used by the desktop connector.
    subprocess.run([str(PYTHON), "-I", "-X", "utf8", "-c",
                    "from spirent_mcp import server, vendor_runtime; "
                    "raise SystemExit(vendor_runtime.main())", "check"], cwd=ROOT, check=True)


def uninstall(profile: Path) -> None:
    register_dsh.register(profile, remove=True)
    if OWNED.is_file() and ENV.resolve() == ROOT.resolve() / ".venv":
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
    args = parser.parse_args()
    profile = args.profile.resolve()
    try:
        if not (profile / "cordis.yml").is_file():
            raise ValueError(f"未找到 DSH 配置目录 {profile}。请先启动一次 DSH，或指定 --profile。")
        if args.action == "uninstall":
            uninstall(profile)
            return 0
        if args.action == "install":
            install_dependencies()
        check_runtime()
        if args.action == "install":
            register_dsh.register(profile)
            print("已注册。请完全退出 DSH（含托盘）并重开，在新任务的 Agent 预设里选 TestCenter。")
        else:
            patch = profile / "cordis.patch.yml"
            text = patch.read_bytes().decode("utf-8") if patch.is_file() else ""
            if register_dsh.merge_patch(text) != text:
                raise ValueError("注册缺失或版本已变化，请运行 TestCenter.cmd install。")
            print("TestCenter 当前版本已注册，MCP 名称为 stc。")
        return 0
    except subprocess.CalledProcessError:
        print("安装或检测失败，请检查上方错误及 INSTALL.md。尚未写入 DSH 注册。", file=sys.stderr)
    except (OSError, RuntimeError, ValueError) as exc:
        print(f"TestCenter 操作失败。{exc}", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
