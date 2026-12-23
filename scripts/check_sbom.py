"""Check a CycloneDX SBOM (JSON) made for a release of Beanie (#737).

    python scripts/check_sbom.py sbom.json --root beanie --require pydantic

The file must be a CycloneDX document, name its root component when asked,
list every component with a name, a version and a package url, hold no
component twice, and contain the packages that were asked for. It exits with
1 and prints every problem when the file is not good.
"""

import argparse
import json
import sys
from pathlib import Path
from typing import Any

FORMAT = "CycloneDX"
OLDEST_SPEC = (1, 4)


def _spec(text: Any) -> tuple[int, ...]:
    try:
        return tuple(int(part) for part in str(text).split("."))
    except ValueError:
        return (0,)


def _normal(name: str) -> str:
    return name.lower().replace("_", "-")


def problems(
    document: Any,
    root: str | None = None,
    require: tuple[str, ...] = (),
    allow_no_purl: tuple[str, ...] = (),
) -> list[str]:
    """Everything that is wrong with `document` (an empty list: it is good)."""
    if not isinstance(document, dict):
        return ["the file is not a JSON object"]
    found: list[str] = []
    if document.get("bomFormat") != FORMAT:
        found.append(f"bomFormat is not {FORMAT}")
    if _spec(document.get("specVersion")) < OLDEST_SPEC:
        found.append(
            "specVersion is missing or older than "
            + ".".join(str(part) for part in OLDEST_SPEC)
        )
    components = document.get("components")
    if not isinstance(components, list) or not components:
        found.append("the SBOM lists no components")
        components = []
    names: set[str] = set()
    seen: set[tuple[str, str]] = set()
    for position, item in enumerate(components):
        if not isinstance(item, dict):
            found.append(f"component {position} is not an object")
            continue
        name = str(item.get("name") or "")
        version = str(item.get("version") or "")
        where = name or f"#{position}"
        if not name:
            found.append(f"component {position} has no name")
        if not version:
            found.append(f"{where} has no version")
        if not item.get("purl") and _normal(name) not in {
            _normal(allowed) for allowed in allow_no_purl
        }:
            found.append(f"{where} has no package url (purl)")
        if (name, version) in seen:
            found.append(f"{where} {version} is listed twice")
        seen.add((name, version))
        names.add(_normal(name))
    if root is not None:
        metadata = document.get("metadata")
        top = metadata.get("component") if isinstance(metadata, dict) else None
        if not isinstance(top, dict) or _normal(
            str(top.get("name"))
        ) != _normal(root):
            found.append(f"the root component is not {root}")
        elif not top.get("version"):
            found.append(f"the root component {root} has no version")
    found.extend(
        f"the package {name} is not in the SBOM"
        for name in require
        if _normal(name) not in names
    )
    return found


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("sbom", type=Path)
    parser.add_argument("--root", help="name of the root component")
    parser.add_argument(
        "--require", nargs="*", default=[], help="packages that must be listed"
    )
    parser.add_argument(
        "--allow-no-purl",
        nargs="*",
        default=[],
        help="packages that may have no package url (not on PyPI)",
    )
    args = parser.parse_args(argv)
    try:
        document = json.loads(args.sbom.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        print(f"{args.sbom}: cannot be read: {error}")
        return 1
    found = problems(
        document,
        args.root,
        tuple(args.require),
        tuple(args.allow_no_purl),
    )
    for line in found:
        print(f"{args.sbom}: {line}")
    if not found:
        print(f"{args.sbom}: ok, {len(document['components'])} components")
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
