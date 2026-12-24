"""CI gate: no internal tracker, audit, slice, or decision IDs in `docs/`.

Published documentation under `docs/**/*.md` must never expose internal
tracker keys (`BT-*`, `BEANI-*`, `S*-*`, `U*-*`, `UP-*`, `LEG*-*`),
decision numbers (`decision #1417`, `decisions 1135`), or internal row
numbers (`row 1333`, `rows 1274`).

Also verifies that `docs/project/changelog.md` keeps its 3.0.0 section
concise and links to the dedicated `migrating-from-2x.md` guide.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

import pytest

from tests.support.process import REPOSITORY

pytestmark = pytest.mark.unit

DOCS_ROOT = REPOSITORY / "docs"
CHANGELOG_PATH = DOCS_ROOT / "project" / "changelog.md"

INTERNAL_ID_PATTERN = re.compile(
    r"(?i:\b(?:BT|BEANI)-\d+\b)"
    r"|\b[Rr]ows?\s+[1-9]\d{2,3}\b"
    r"|\b[Dd]ecisions?\s+#?\d+\b"
    r"|\bS\d+[a-z]?-\d+\b"
    r"|\bU\d+[a-z]?-\d+\b"
    r"|\bUP[a-z]?-\d+\b"
    r"|\bLEG\d+-\d+\b"
)


@dataclass(frozen=True)
class InternalIdHit:
    line: int
    match: str


def scan_markdown(text: str) -> list[InternalIdHit]:
    hits: list[InternalIdHit] = []
    for lineno, line in enumerate(text.splitlines(), start=1):
        for found in INTERNAL_ID_PATTERN.finditer(line):
            hits.append(InternalIdHit(line=lineno, match=found.group(0)))
    return hits


def scan_docs(docs_root: Path, base: Path) -> dict[str, list[InternalIdHit]]:
    results: dict[str, list[InternalIdHit]] = {}
    for path in sorted(docs_root.rglob("*.md")):
        if "build" in path.relative_to(docs_root).parts:
            continue
        hits = scan_markdown(path.read_text(encoding="utf-8"))
        if hits:
            results[path.relative_to(base).as_posix()] = hits
    return results


def test_no_internal_tracker_ids_in_docs() -> None:
    hits = scan_docs(DOCS_ROOT, REPOSITORY)
    details = [
        f"{path}:{file_hits[0].line}: {file_hits[0].match!r} "
        f"({len(file_hits)} hit(s))"
        for path, file_hits in sorted(hits.items())
    ]
    assert details == [], (
        "Internal tracker, audit, or decision IDs found in docs/:\n"
        + "\n".join(details)
    )


def test_changelog_3x_section_is_high_level_and_links_to_migration_guide() -> (
    None
):
    text = CHANGELOG_PATH.read_text(encoding="utf-8")
    sections = re.split(r"\n(?=## \[)", text)
    assert len(sections) >= 2, "changelog.md must have versioned ## [...] sections"
    v3_sections = [
        section for section in sections[1:] if section.startswith("## [3.")
    ]
    assert v3_sections, "changelog.md must have at least one ## [3.*] section"
    assert any("migrating-from-2x.md" in s for s in v3_sections), (
        "3.x changelog sections must link to migrating-from-2x.md"
    )
    for section in v3_sections:
        heading = section.splitlines()[0]
        h3_count = sum(
            1 for line in section.splitlines() if line.startswith("### ")
        )
        assert h3_count <= 20, (
            f"{heading} changelog section has {h3_count} ### headings; keep it "
            "short and high-level and place granular breaking changes in "
            "docs/project/migrating-from-2x.md"
        )
        assert len(section.splitlines()) <= 200, (
            f"{heading} changelog section must stay concise (<= 200 lines)"
        )


@pytest.mark.parametrize(
    "sample, expected",
    [
        ("See BT-218 for details.", "BT-218"),
        ("Tracked in BEANI-1250.", "BEANI-1250"),
        ("Per row 1333 A.", "row 1333"),
        ("See rows 1274-1277.", "rows 1274"),
        ("Decision #1417 applies.", "Decision #1417"),
        ("decisions 1135 A", "decisions 1135"),
        ("Audit item S1a-12.", "S1a-12"),
        ("Audit item U1-018.", "U1-018"),
        ("Upgrade check UP-005.", "UP-005"),
        ("Legal item LEG1-01.", "LEG1-01"),
    ],
)
def test_scanner_catches_internal_id_patterns(
    sample: str, expected: str
) -> None:
    hits = scan_markdown(sample)
    assert [hit.match for hit in hits] == [expected]


@pytest.mark.parametrize(
    "sample",
    [
        "Row 0 is the header and row 1 is the first record.",
        "This table holds 1000 rows in MongoDB.",
        "Uses UTF-8, ISO-8601, SHA-256, ES256, RS256, and Ed25519.",
        "Upgrading from Beanie 2.2.0 to 3.0.0 on Python 3.11+.",
        "HTTP 404 returns NotFoundError.",
        "The design decision is documented in the migration guide.",
    ],
)
def test_scanner_ignores_normal_docs_prose(sample: str) -> None:
    assert scan_markdown(sample) == []
