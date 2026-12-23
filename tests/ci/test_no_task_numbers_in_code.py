"""Whole-tree CI rule: no tracker, task, decision, row, or slice numbers in
Python comments or docstrings under `beanie/`.

A shrinking allowlist (`tests/ci/task_numbers_allowlist.json`) records legacy
files that still contain such references. Any unlisted file with a hit fails
the check, and any allowlisted file that reaches zero hits fails until it is
removed from the allowlist.
"""

import ast
import io
import json
import re
import tokenize
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

import pytest

from tests.support.process import REPOSITORY

BEANIE_ROOT = REPOSITORY / "beanie"
ALLOWLIST_PATH = Path(__file__).with_name("task_numbers_allowlist.json")

TRACKER_REF_PATTERN = re.compile(
    r"\bBEANI-\d+\b"
    r"|\bBT-\d+\b"
    r"|\b[Dd]ecisions?\s+\d+(?:\s+[A-Z])?\b"
    r"|\b[Qq]uestions?\s+\d+(?:\s+[A-Z])?\b"
    r"|\b[Rr]ow\s+\d+\s+[A-Z]\b"
    r"|\b[Rr]ow\s+[1-9]\d{2,}\b"
    r"|\b[Ss]lice\s+\d+\b"
    r"|\b[Gg]itea\s+#\d+\b"
    r"|\b[Hh]ome\s+issue\b"
    r"|(?<![\w/:#])#\d{1,5}\b(?![0-9a-fA-F])"
    r"|\(\d{2,}\s+[A-Z]\)"
)


@dataclass(frozen=True)
class TrackerRefHit:
    line: int
    match: str


def _iter_comments(source: str) -> Iterator[tuple[int, str]]:
    for token in tokenize.generate_tokens(io.StringIO(source).readline):
        if token.type == tokenize.COMMENT:
            yield token.start[0], token.string


def _iter_docstrings(source: str) -> Iterator[tuple[int, str]]:
    tree = ast.parse(source)
    for node in ast.walk(tree):
        if isinstance(
            node,
            (
                ast.Module,
                ast.ClassDef,
                ast.FunctionDef,
                ast.AsyncFunctionDef,
            ),
        ):
            if node.body and isinstance(node.body[0], ast.Expr):
                value = node.body[0].value
                if isinstance(value, ast.Constant) and isinstance(
                    value.value, str
                ):
                    yield node.body[0].lineno, value.value


def scan_source(source: str) -> list[TrackerRefHit]:
    hits = [
        TrackerRefHit(line=lineno, match=found.group(0))
        for lineno, text in (
            *_iter_comments(source),
            *_iter_docstrings(source),
        )
        for found in TRACKER_REF_PATTERN.finditer(text)
    ]
    return sorted(hits, key=lambda item: (item.line, item.match))


def scan_tree(root: Path, base: Path) -> dict[str, list[TrackerRefHit]]:
    results: dict[str, list[TrackerRefHit]] = {}
    for path in sorted(root.rglob("*.py")):
        hits = scan_source(path.read_text(encoding="utf-8"))
        if hits:
            results[path.relative_to(base).as_posix()] = hits
    return results


def load_allowlist(path: Path) -> list[str]:
    assert path.is_file(), (
        f"Missing allowlist file {path.name}; generate the baseline allowlist "
        "of legacy beanie/ files with task/decision references."
    )
    raw = json.loads(path.read_text(encoding="utf-8"))
    assert isinstance(raw, list), (
        f"{path.name} must be a JSON list of relative file paths."
    )
    assert all(isinstance(x, str) for x in raw), (
        f"{path.name} must contain only string file paths."
    )
    return list(raw)


def test_no_unlisted_beanie_file_contains_task_or_decision_numbers() -> None:
    allowlist = set(load_allowlist(ALLOWLIST_PATH))
    hits = scan_tree(BEANIE_ROOT, REPOSITORY)
    unlisted = sorted(set(hits) - allowlist)
    details = [
        f"{path}:{hits[path][0].line}: {hits[path][0].match!r}"
        for path in unlisted
    ]
    assert details == [], (
        "Task, decision, row, or slice numbers found in comments/docstrings "
        "of unlisted beanie/ files:\n" + "\n".join(details)
    )


def test_allowlist_has_no_stale_entries() -> None:
    allowlist = set(load_allowlist(ALLOWLIST_PATH))
    hits = scan_tree(BEANIE_ROOT, REPOSITORY)
    stale = sorted(allowlist - set(hits))
    assert stale == [], (
        "These allowlisted files now have zero hits and must be removed from "
        f"{ALLOWLIST_PATH.name}:\n" + "\n".join(stale)
    )


def test_allowlist_is_sorted_unique_and_existing() -> None:
    allowlist = load_allowlist(ALLOWLIST_PATH)
    assert allowlist == sorted(set(allowlist)), (
        f"{ALLOWLIST_PATH.name} must be sorted and contain no duplicates."
    )
    missing = [path for path in allowlist if not (REPOSITORY / path).is_file()]
    assert missing == [], (
        f"{ALLOWLIST_PATH.name} lists files that do not exist:\n"
        + "\n".join(missing)
    )


@pytest.mark.parametrize(
    "source, expected_match",
    [
        ("# see BEANI-9999 for details\nx = 1\n", "BEANI-9999"),
        ("# BT-43 cleanup note\nx = 1\n", "BT-43"),
        ("# decision 123\nx = 1\n", "decision 123"),
        ("# Decisions 48 A\nx = 1\n", "Decisions 48 A"),
        ("# row 775 C\nx = 1\n", "row 775 C"),
        ("# row 1028\nx = 1\n", "row 1028"),
        ("# slice 2\nx = 1\n", "slice 2"),
        ("# Gitea #42\nx = 1\n", "Gitea #42"),
        ("# tracked in home issue\nx = 1\n", "home issue"),
        ("# fixed in (#529)\nx = 1\n", "#529"),
        ("# see #570 for context\nx = 1\n", "#570"),
        ("# question 802 C\nx = 1\n", "question 802 C"),
        ("# keep this shape (345 A)\nx = 1\n", "(345 A)"),
        ('"""Versioned cache rule (1081 A)."""\n', "(1081 A)"),
        ('"""Module note for BEANI-1234."""\n', "BEANI-1234"),
        (
            'def compute() -> int:\n    """Per decision 775 C."""\n    return 1\n',
            "decision 775 C",
        ),
        (
            'class Widget:\n    """Added in slice 4."""\n    pass\n',
            "slice 4",
        ),
    ],
)
def test_scanner_catches_tracker_and_decision_references(
    source: str, expected_match: str
) -> None:
    hits = scan_source(source)
    matches = [hit.match for hit in hits]
    assert expected_match in matches, (
        f"Expected {expected_match!r} in {hits!r}"
    )


@pytest.mark.parametrize(
    "source",
    [
        "# RFC 7519 and PEP 484 describe this format\nx = 1\n",
        "# row 0 is the header and row 1 is the first data record\nx = 1\n",
        "# color #123456 and link https://example.com/issues/123\nx = 1\n",
        'value = "BEANI-9999 is a runtime string, not a docstring"\n',
        (
            "def first_slice(items: list[int]) -> list[int]:\n"
            '    """Return the first slice of items."""\n'
            "    return items[:2]\n"
        ),
        (
            "def read_row(rows: list[str]) -> str:\n"
            '    """Return row 0 from the table."""\n'
            "    return rows[0]\n"
        ),
    ],
)
def test_scanner_ignores_normal_code_and_non_tracker_comments(
    source: str,
) -> None:
    assert scan_source(source) == []


def test_tree_scan_detects_new_offender_and_stale_entry(
    tmp_path: Path,
) -> None:
    pkg = tmp_path / "beanie"
    pkg.mkdir()
    clean = pkg / "clean.py"
    clean.write_text("# normal comment\nvalue = 1\n", encoding="utf-8")
    dirty = pkg / "dirty.py"
    dirty.write_text("# BEANI-9999 legacy note\nvalue = 2\n", encoding="utf-8")

    hits = scan_tree(pkg, tmp_path)
    assert list(hits) == ["beanie/dirty.py"]
    assert hits["beanie/dirty.py"][0].line == 1
    assert hits["beanie/dirty.py"][0].match == "BEANI-9999"

    # Cleaning the file removes it from scan_tree so an allowlist entry becomes stale.
    dirty.write_text("# clean explanation\nvalue = 2\n", encoding="utf-8")
    assert scan_tree(pkg, tmp_path) == {}
