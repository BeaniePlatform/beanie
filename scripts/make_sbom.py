"""Make the SBOM (CycloneDX, JSON) of a Beanie release (#737).

    python scripts/make_sbom.py --python /path/to/env/python -o sbom.json

`--python` is the interpreter of an environment that holds ONLY Beanie, its
native package and the extras to describe (made for this, so no tool of the
build is in the list). The tool `cyclonedx-bom` runs from the interpreter that
runs this script, so it stays out of that environment.

The tool does not know the version of Beanie (it is read from the source by
flit) and writes the place of a package that was installed from a folder. This
script puts the version in, removes the places on the build machine, then
checks the result with `scripts/check_sbom.py`.
"""

import argparse
import importlib.util
import json
import re
import subprocess
import sys
import zipfile
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
SPEC_VERSION = "1.6"
# the packages of the project that are not on PyPI have no package url
NOT_ON_PYPI = ("beanie-core",)
REQUIRED = ("pydantic", "pymongo", "click", "typing-extensions")


def _load(name: str) -> Any:
    spec = importlib.util.spec_from_file_location(name, HERE / f"{name}.py")
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def _without_local_places(node: Any) -> None:
    """Remove every reference to a `file:` address: it names a folder of the
    machine that built the package."""
    if isinstance(node, dict):
        references = node.get("externalReferences")
        if isinstance(references, list):
            kept = [
                item
                for item in references
                if not str(item.get("url", "")).startswith("file:")
            ]
            if kept:
                node["externalReferences"] = kept
            else:
                del node["externalReferences"]
        for value in node.values():
            _without_local_places(value)
    elif isinstance(node, list):
        for value in node:
            _without_local_places(value)


# the reference of a crate that was built from a folder: it holds the path of
# the machine that built it, in the reference and in every place that uses it
LOCAL_REFERENCE = re.compile(r"path\+file://[^#\"]*#")


def from_wheel(wheel: Path) -> dict[str, Any]:
    """The SBOM of the Rust crates that maturin writes into a wheel of
    beanie-core, without the paths of the machine that built it."""
    with zipfile.ZipFile(wheel) as opened:
        names = [
            name
            for name in opened.namelist()
            if name.endswith(".dist-info/sboms/beanie-core.cyclonedx.json")
        ]
        if not names:
            raise SystemExit(f"{wheel} holds no SBOM of the crates")
        text = opened.read(names[0]).decode("utf-8")
    document: dict[str, Any] = json.loads(
        LOCAL_REFERENCE.sub("path+file://.#", text)
    )
    _without_local_places(document)
    return document


def finish(document: dict[str, Any], version: str) -> dict[str, Any]:
    """The SBOM as it is published: the version of the root component set,
    no place of the build machine in it."""
    root = document.setdefault("metadata", {}).setdefault("component", {})
    root["version"] = version
    root["purl"] = f"pkg:pypi/{root.get('name', 'beanie')}@{version}"
    _without_local_places(document)
    return document


def make(python: Path, output: Path, version: str) -> list[str]:
    """Write the SBOM of the environment of `python` into `output` and return
    the problems found in it (an empty list: it is good)."""
    command = [
        sys.executable,
        "-m",
        "cyclonedx_py",
        "environment",
        str(python),
        "--pyproject",
        str(ROOT / "pyproject.toml"),
        "--mc-type",
        "library",
        "--of",
        "JSON",
        "--sv",
        SPEC_VERSION,
        "--validate",
        "-o",
        str(output),
    ]
    subprocess.run(command, check=True)
    document = finish(json.loads(output.read_text("utf-8")), version)
    output.write_text(json.dumps(document, indent=2) + "\n", "utf-8")
    check = _load("check_sbom")
    found: list[str] = check.problems(
        document, "beanie", REQUIRED, allow_no_purl=NOT_ON_PYPI
    )
    return found


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    where = parser.add_mutually_exclusive_group(required=True)
    where.add_argument("--python", type=Path)
    where.add_argument(
        "--rust-wheel",
        type=Path,
        help="a wheel of beanie-core: take the SBOM of its crates",
    )
    parser.add_argument("-o", "--output", required=True, type=Path)
    parser.add_argument(
        "--version",
        help="the version of Beanie (default: __version__ of beanie)",
    )
    args = parser.parse_args(argv)
    if args.rust_wheel is not None:
        document = from_wheel(args.rust_wheel)
        args.output.write_text(json.dumps(document, indent=2) + "\n", "utf-8")
        check = _load("check_sbom")
        found: list[str] = check.problems(document, "beanie-core", ("pyo3",))
        for line in found:
            print(f"{args.output}: {line}")
        if not found:
            print(f"{args.output}: written from {args.rust_wheel.name}")
        return 1 if found else 0
    version = args.version or _load(
        "verify_package_version"
    ).get_module_version(ROOT / "beanie" / "__init__.py")
    found = make(args.python, args.output, version)
    for line in found:
        print(f"{args.output}: {line}")
    if not found:
        print(f"{args.output}: written for beanie {version}")
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
