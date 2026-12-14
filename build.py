"""把中转服务打包成自带 Python 运行时的可执行文件（PyInstaller）。

用法：
  python build.py              # 目录模式（默认）：dist/iptv-relay/，启动快，适合 Docker
  python build.py --onefile    # 单文件：dist/iptv-relay(.exe)，分发方便、启动略慢

产物自带解释器与全部依赖，目标机不需要安装 Python。
首次使用先装构建依赖：pip install -r requirements-build.txt
"""

import argparse
import importlib
import os
import sys
from collections.abc import Callable, Sequence
from typing import cast

ROOT = os.path.dirname(os.path.abspath(__file__))


def _pyinstaller_run(args: Sequence[str]) -> None:
    """动态加载 PyInstaller，避免未装构建依赖时静态导入就报错。"""
    try:
        module = importlib.import_module("PyInstaller.__main__")
    except ImportError:
        sys.exit("缺少 PyInstaller，请先执行：pip install -r requirements-build.txt")
    run = cast("Callable[[Sequence[str]], None]", getattr(module, "run"))
    run(args)


def main() -> None:
    ap = argparse.ArgumentParser(description="打包 IPTV 中转服务为独立可执行文件")
    _ = ap.add_argument("--onefile", action="store_true", help="打成单文件（默认目录模式）")
    _ = ap.add_argument("--name", default="iptv-relay", help="可执行文件/目录名")
    _ = ap.add_argument("--no-clean", action="store_true", help="保留 PyInstaller 缓存")
    args = ap.parse_args()

    name = cast(str, args.name)
    onefile = cast(bool, args.onefile)
    no_clean = cast(bool, args.no_clean)

    # Flask 按包的 __file__ 找 templates/static，打包后同样是 _MEIPASS/app/...
    sep = ";" if os.name == "nt" else ":"
    data = os.path.join(ROOT, "app", "templates") + sep + "app/templates"
    static = os.path.join(ROOT, "app", "static") + sep + "app/static"

    cmd = [
        os.path.join(ROOT, "run.py"),
        "--noconfirm",
        "--name", name,
        "--add-data", data,
        "--add-data", static,
        "--paths", ROOT,
        "--hidden-import", "app.web",
        "--distpath", os.path.join(ROOT, "dist"),
        "--workpath", os.path.join(ROOT, "build"),
        "--specpath", os.path.join(ROOT, "build"),
    ]
    if onefile:
        cmd.append("--onefile")
    if not no_clean:
        cmd.append("--clean")

    _pyinstaller_run(cmd)

    target = os.path.join(ROOT, "dist", name)
    if onefile:
        target += ".exe" if os.name == "nt" else ""
    print("\n构建完成：%s" % target)
    print("运行：%s（可用 PORT / IPTV_DB / ADMIN_PASSWORD 等环境变量配置）" % target)


if __name__ == "__main__":
    main()
