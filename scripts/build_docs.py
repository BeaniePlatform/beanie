"""Build the Beanie documentation site with Zensical and generate llms.txt.

Run from anywhere: python scripts/build_docs.py

Steps:
1. Build the static site directly from `zensical.toml` with Zensical.
2. Copy root hosting files (`CNAME`, `_redirects`) into the built site folder.
3. Generate deterministic `llms.txt` and `llms-full.txt` from the nav tree.
"""

from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
import tomllib
from collections.abc import Sequence
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
CONFIG = ROOT / "zensical.toml"
HOSTING_FILES = ("CNAME", "_redirects")


def zensical_build_command(config_path: Path = CONFIG) -> list[str]:
    """Return python CLI arguments to build the site with Zensical."""
    return [
        "-m",
        "zensical",
        "build",
        "--clean",
        "--strict",
        "-f",
        str(config_path),
    ]


def _iter_leaves(items: Sequence[dict[str, Any]]) -> list[tuple[str, str]]:
    leaves: list[tuple[str, str]] = []
    for entry in items:
        for title, target in entry.items():
            if isinstance(target, str):
                leaves.append((title, target))
            else:
                leaves.extend(_iter_leaves(target))
    return leaves


def _first_summary_line(markdown: str) -> str:
    """Extract the first non-heading prose paragraph as a single line."""
    lines: list[str] = []
    in_code = False
    for raw in markdown.splitlines():
        stripped = raw.strip()
        if stripped.startswith("```"):
            in_code = not in_code
            continue
        if in_code:
            continue
        if not stripped:
            if lines:
                break
            continue
        if stripped.startswith(("#", ":::", "![", "---", "<!--")):
            continue
        lines.append(stripped)
    return " ".join(lines)


def generate_llms_files(
    docs_dir: Path,
    site_dir: Path,
    nav: Sequence[dict[str, Any]],
) -> tuple[Path, Path]:
    """Write deterministic `llms.txt` and `llms-full.txt` into `site_dir`."""
    site_dir.mkdir(parents=True, exist_ok=True)
    index_lines: list[str] = [
        "# Beanie Documentation",
        "",
        "> Asynchronous Python ODM for MongoDB built on Pydantic.",
        "",
    ]
    full_sections: list[str] = []

    for tab_entry in nav:
        for tab_title, tab_items in tab_entry.items():
            index_lines.append(f"## {tab_title}")
            index_lines.append("")
            for page_title, rel_path in _iter_leaves(tab_items):
                source_path = docs_dir / rel_path
                if not source_path.is_file():
                    raise FileNotFoundError(
                        f"Nav page not found: {rel_path} ({source_path})"
                    )
                body = source_path.read_text(encoding="utf-8").strip()
                summary = _first_summary_line(body)
                if summary:
                    index_lines.append(
                        f"- [{page_title}]({rel_path}): {summary}"
                    )
                else:
                    index_lines.append(f"- [{page_title}]({rel_path})")
                full_sections.append(
                    f"<!-- {tab_title} / {page_title} ({rel_path}) -->\n\n"
                    f"{body}"
                )
            index_lines.append("")

    llms_path = site_dir / "llms.txt"
    llms_full_path = site_dir / "llms-full.txt"
    llms_path.write_text(
        "\n".join(index_lines).rstrip() + "\n", encoding="utf-8"
    )
    llms_full_path.write_text(
        "\n\n---\n\n".join(full_sections).rstrip() + "\n", encoding="utf-8"
    )
    return llms_path, llms_full_path


def _copy_hosting_files(docs_dir: Path, site_dir: Path) -> None:
    for name in HOSTING_FILES:
        src = docs_dir / name
        if src.is_file():
            shutil.copy2(src, site_dir / name)


def build_site(
    config_path: Path = CONFIG,
    *,
    llms_only: bool = False,
    build_cmd: Sequence[str] | None = None,
) -> Path:
    """Build the docs site from `config_path` and generate llms.txt files."""
    resolved_config = config_path.resolve()
    project = tomllib.loads(resolved_config.read_text(encoding="utf-8"))[
        "project"
    ]
    base_dir = resolved_config.parent
    docs_dir = (base_dir / project.get("docs_dir", "docs")).resolve()
    site_dir = (base_dir / project.get("site_dir", "site")).resolve()

    if not llms_only:
        command = (
            list(build_cmd)
            if build_cmd is not None
            else [sys.executable, *zensical_build_command(resolved_config)]
        )
        subprocess.run(command, check=True, cwd=base_dir)
        _copy_hosting_files(docs_dir, site_dir)

    generate_llms_files(docs_dir, site_dir, project["nav"])
    return site_dir


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Build the Beanie docs site with Zensical and llms.txt."
    )
    parser.add_argument(
        "--config",
        type=Path,
        default=CONFIG,
        help="Path to zensical.toml (default: repo root zensical.toml).",
    )
    parser.add_argument(
        "--llms-only",
        action="store_true",
        help="Generate llms.txt and llms-full.txt without running Zensical.",
    )
    args = parser.parse_args(argv)
    site_dir = build_site(args.config, llms_only=args.llms_only)
    print(f"Site is in {site_dir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
