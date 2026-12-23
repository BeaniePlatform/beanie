"""Build the image of the admin panel or of the MCP server (#744).

    python images/server/build.py admin --core-wheel dist/beanie_core-X-manylinux_2_28_x86_64.whl
    python images/server/build.py mcp --core-wheel <wheel> --tag registry.example/beanie-mcp:3.0

The Dockerfile installs beanie and beanie-core from wheels/ without an index,
so exactly one wheel of each must be there. This script builds the wheel of
beanie from this checkout (pure Python) and takes the wheel of beanie-core that
you give with --core-wheel: it must be a Linux wheel for the CPU of the image
(the core release workflow builds them). It never publishes anything.

The wheel of beanie is built with the package `build`: pip install build
"""

from __future__ import annotations

import argparse
import importlib
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
WHEEL_DIR = HERE / "wheels"
ROOT = HERE.parents[1]
TARGETS = ("admin", "mcp")


def build_wheel(source: Path, target: Path, pattern: str) -> Path:
    subprocess.run(
        [
            sys.executable,
            "-m",
            "build",
            "--wheel",
            "--outdir",
            str(target),
            str(source),
        ],
        check=True,
    )
    (wheel,) = target.glob(pattern)
    return wheel


def clear_wheel_dir() -> None:
    WHEEL_DIR.mkdir(exist_ok=True)
    for item in WHEEL_DIR.iterdir():
        if item.is_dir():
            shutil.rmtree(item)
        elif item.name != ".gitignore":
            item.unlink()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("target", choices=TARGETS)
    parser.add_argument("--core-wheel", type=Path, required=True)
    parser.add_argument("--beanie-wheel", type=Path, default=None)
    parser.add_argument("--tag", default=None)
    parser.add_argument("--version", default="unknown")
    args = parser.parse_args(argv)
    core = args.core_wheel
    if not core.is_file() or not core.name.startswith("beanie_core-"):
        parser.error("--core-wheel must be the file of a beanie_core wheel")
    if "linux" not in core.name.rsplit("-", 1)[-1]:
        parser.error(
            f"--core-wheel {core.name} is not a Linux wheel: the image needs "
            "a Linux wheel of beanie-core (manylinux or musllinux) for its CPU"
        )
    if args.beanie_wheel is not None and not args.beanie_wheel.is_file():
        parser.error(f"--beanie-wheel {args.beanie_wheel} is not a file")
    if args.beanie_wheel is None:
        try:
            importlib.import_module("build")
        except ImportError:
            parser.error(
                "the package `build` is needed to build the wheel of beanie: "
                "pip install build"
            )
    tag = args.tag or f"beanie-{args.target}:{args.version}"
    clear_wheel_dir()
    if args.beanie_wheel is None:
        with tempfile.TemporaryDirectory() as scratch:
            wheel = build_wheel(ROOT, Path(scratch), "beanie-*.whl")
            shutil.copy(wheel, WHEEL_DIR / wheel.name)
    else:
        shutil.copy(args.beanie_wheel, WHEEL_DIR / args.beanie_wheel.name)
    shutil.copy(args.core_wheel, WHEEL_DIR / args.core_wheel.name)
    subprocess.run(
        [
            "docker",
            "build",
            "--target",
            args.target,
            "--tag",
            tag,
            "--build-arg",
            f"BEANIE_VERSION={args.version}",
            str(HERE),
        ],
        check=True,
    )
    print(tag)
    return 0


if __name__ == "__main__":
    sys.exit(main())
