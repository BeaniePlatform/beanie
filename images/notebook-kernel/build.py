"""Build the `beanie-notebook` container image.

    python images/notebook-kernel/build.py --core-wheel dist/beanie_core-X-manylinux_2_28_x86_64.whl

The Dockerfile installs `beanie` and `beanie-core` from `wheels/` without an
index. By default this script builds the `beanie` wheel from this checkout;
`--beanie-wheel` takes a wheel that was built before.
"""

from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
WHEEL_DIR = HERE / "wheels"
ROOT = HERE.parents[1]


def build_wheel(source: Path, target: Path, pattern: str) -> Path:
    """Build a wheel from `source` into `target` matching `pattern`."""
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
        if item.name != ".gitignore":
            item.unlink()


def build(
    tag: str,
    version: str,
    core_wheel: Path,
    beanie_wheel: Path | None,
) -> None:
    clear_wheel_dir()
    if beanie_wheel is None:
        with tempfile.TemporaryDirectory() as scratch:
            wheel = build_wheel(ROOT, Path(scratch), "beanie-*.whl")
            shutil.copy(wheel, WHEEL_DIR / wheel.name)
    else:
        shutil.copy(beanie_wheel, WHEEL_DIR / beanie_wheel.name)
    shutil.copy(core_wheel, WHEEL_DIR / core_wheel.name)
    subprocess.run(
        [
            "docker",
            "build",
            "--tag",
            tag,
            "--build-arg",
            f"BEANIE_VERSION={version}",
            str(HERE),
        ],
        check=True,
    )


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tag", default="beanie-notebook:dev")
    parser.add_argument("--version", default="dev")
    parser.add_argument("--core-wheel", type=Path, required=True)
    parser.add_argument("--beanie-wheel", type=Path, default=None)
    args = parser.parse_args(argv)
    if not args.core_wheel.is_file() or not args.core_wheel.name.startswith(
        "beanie_core-"
    ):
        parser.error("--core-wheel must be the file of a beanie_core wheel")
    if args.beanie_wheel is not None and not args.beanie_wheel.is_file():
        parser.error(f"the wheel {args.beanie_wheel} does not exist")
    build(args.tag, args.version, args.core_wheel, args.beanie_wheel)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
