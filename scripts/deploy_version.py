"""Deploy a versioned Beanie documentation build and update versions.json.

Places a built static site into `<output>/<version>/` and each alias folder
(such as `<output>/latest/`), updates `<output>/versions.json` without
clobbering older versions, and writes a root redirect `<output>/index.html`
pointing to `latest/`.
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

SAFE_SEGMENT_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")

ROOT_REDIRECT_HTML = """<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <title>Beanie Documentation</title>
  <meta http-equiv="refresh" content="0; url=latest/">
  <link rel="canonical" href="latest/">
</head>
<body>
  <p>Redirecting to <a href="latest/">latest documentation</a>...</p>
</body>
</html>
"""


class DeployVersionError(Exception):
    """Raised when versioned docs deployment receives invalid inputs."""


def _validate_segment(value: str, label: str) -> str:
    if ".." in value or not SAFE_SEGMENT_RE.match(value):
        raise DeployVersionError(
            f"Invalid {label} {value!r}. "
            f"Hint: pass a single path segment using letters, digits, '.', '_', or '-'."
        )
    return value


def _copy_clean(source_dir: Path, target_dir: Path) -> None:
    if target_dir.exists():
        shutil.rmtree(target_dir)
    shutil.copytree(source_dir, target_dir)


def _load_versions(versions_path: Path) -> list[dict[str, Any]]:
    if not versions_path.is_file():
        return []
    raw = json.loads(versions_path.read_text(encoding="utf-8"))
    if not isinstance(raw, list):
        raise DeployVersionError(
            f"Malformed versions manifest at {versions_path}. "
            "Hint: versions.json must contain a JSON array."
        )
    return [dict(item) for item in raw]


def deploy_version(
    *,
    source_dir: Path,
    output_dir: Path,
    version: str,
    title: str,
    aliases: Sequence[str] = (),
) -> Path:
    """Copy a built site into `<output_dir>/<version>/` and update `versions.json`."""
    if not source_dir.is_dir():
        raise DeployVersionError(
            f"Source directory not found: {source_dir}. "
            "Hint: build the docs first with 'python scripts/build_docs.py'."
        )
    safe_version = _validate_segment(version, "version")
    safe_aliases = [_validate_segment(alias, "alias") for alias in aliases]

    output_dir.mkdir(parents=True, exist_ok=True)
    _copy_clean(source_dir, output_dir / safe_version)
    for alias in safe_aliases:
        _copy_clean(source_dir, output_dir / alias)

    versions_path = output_dir / "versions.json"
    existing = _load_versions(versions_path)
    claimed = set(safe_aliases)
    updated: list[dict[str, Any]] = []
    for row in existing:
        if row.get("version") == safe_version:
            continue
        remaining_aliases = [
            item for item in row.get("aliases", []) if item not in claimed
        ]
        updated.append(
            {
                "version": row["version"],
                "title": row["title"],
                "aliases": remaining_aliases,
            }
        )

    new_entry: dict[str, Any] = {
        "version": safe_version,
        "title": title,
        "aliases": safe_aliases,
    }
    updated.insert(0, new_entry)
    versions_path.write_text(
        json.dumps(updated, indent=2) + "\n", encoding="utf-8"
    )
    (output_dir / "index.html").write_text(
        ROOT_REDIRECT_HTML, encoding="utf-8"
    )
    return versions_path


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Deploy a versioned Beanie docs build and update versions.json."
    )
    parser.add_argument(
        "--source",
        type=Path,
        required=True,
        help="Path to the built static site directory.",
    )
    parser.add_argument(
        "--output",
        type=Path,
        required=True,
        help="Root output directory holding version folders and versions.json.",
    )
    parser.add_argument(
        "--version",
        required=True,
        help="Version identifier (for example '3.0' or '2.2').",
    )
    parser.add_argument(
        "--title",
        required=True,
        help="Display title for versions.json (for example '3.0 (BSL-1.1)').",
    )
    parser.add_argument(
        "--alias",
        action="append",
        default=[],
        help="Alias folder to publish (repeatable, for example 'latest' or 'v2').",
    )
    args = parser.parse_args(argv)
    try:
        deploy_version(
            source_dir=args.source,
            output_dir=args.output,
            version=args.version,
            title=args.title,
            aliases=args.alias,
        )
    except DeployVersionError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
