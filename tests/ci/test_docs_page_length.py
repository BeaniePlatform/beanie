"""CI gate: enforce the 40,000-character cap on documentation pages under `docs/`.

Every Markdown page under `docs/` (excluding the long-form migration guide
`docs/project/migrating-from-2x.md` and `docs/project/changelog.md`) must stay
at or below 40,000 characters so user guides remain focused and scannable.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.support.process import REPOSITORY

pytestmark = pytest.mark.unit

DOCS_ROOT = REPOSITORY / "docs"
MAX_DOC_PAGE_CHARS = 40_000
EXEMPT_PAGES = frozenset(
    {
        "project/migrating-from-2x.md",
        "project/changelog.md",
    }
)


def find_oversized_pages(
    docs_root: Path,
    *,
    max_chars: int = MAX_DOC_PAGE_CHARS,
    exempt: frozenset[str] = EXEMPT_PAGES,
) -> list[tuple[str, int]]:
    """Return `(relative_path, char_count)` for pages exceeding `max_chars`."""
    oversized: list[tuple[str, int]] = []
    for path in sorted(docs_root.rglob("*.md")):
        rel = path.relative_to(docs_root)
        if "build" in rel.parts:
            continue
        rel_posix = rel.as_posix()
        if rel_posix in exempt:
            continue
        length = len(path.read_text(encoding="utf-8"))
        if length > max_chars:
            oversized.append((rel_posix, length))
    return oversized


def test_all_doc_pages_are_within_character_cap() -> None:
    oversized = find_oversized_pages(DOCS_ROOT)
    details = [
        f"  - docs/{rel_path}: {length:,} chars (limit {MAX_DOC_PAGE_CHARS:,})"
        for rel_path, length in oversized
    ]
    assert details == [], (
        f"Documentation page(s) exceed the {MAX_DOC_PAGE_CHARS:,}-character cap:\n"
        + "\n".join(details)
        + "\nHint: split each oversized page into focused sub-pages and "
        "register them in zensical.toml."
    )


def test_find_oversized_pages_reports_violations_and_respects_exemptions(
    tmp_path: Path,
) -> None:
    (tmp_path / "project").mkdir()
    (tmp_path / "odm").mkdir()
    (tmp_path / "odm" / "exact.md").write_text("a" * 100, encoding="utf-8")
    (tmp_path / "odm" / "too-long.md").write_text("b" * 101, encoding="utf-8")
    (tmp_path / "project" / "changelog.md").write_text(
        "c" * 500, encoding="utf-8"
    )
    (tmp_path / "project" / "migrating-from-2x.md").write_text(
        "d" * 500, encoding="utf-8"
    )

    assert find_oversized_pages(tmp_path, max_chars=100) == [
        ("odm/too-long.md", 101)
    ]
