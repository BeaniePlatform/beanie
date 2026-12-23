"""BEANI-1863: the hidden-field mechanism and the reveal right are gone, and
nothing of them comes back by a side door. A scan of the package for the
removed names; `Sensitive[T]` and its `.reveal()` (a method of the object)
and the menu attribute `ModelAdmin.hidden` stay."""

import re
from pathlib import Path

from tests.support.process import REPOSITORY

ROOT = REPOSITORY / "beanie"

REMOVED_MODULES = ("_hidden", "_redact", "_reveal", "_marked", "_reveal_pages")
REMOVED_NAMES = (
    "redact_fields",
    "redact_mode",
    "Right.REVEAL",
    "Right.EDIT_SENSITIVE",
    "set_role_reveal",
    "RevealStore",
    "hidden_fields",
    "with_listed",
    "marked_paths",
)
# `.reveal()` of a Sensitive object and of a Secret key stay
ALLOWED_REVEAL = re.compile(r"\.reveal\(\)")


def _sources() -> list[Path]:
    return [p for p in ROOT.rglob("*.py") if "_container" not in p.parts]


def test_the_removed_modules_do_not_exist():
    found = [
        p.name
        for p in (ROOT / "platform" / "access").glob("*.py")
        if p.stem in REMOVED_MODULES
    ]
    assert found == []
    assert not (ROOT / "platform" / "admin" / "_reveal_pages.py").exists()


def test_the_removed_names_are_not_used_in_the_package():
    found = sorted(
        f"{path.relative_to(ROOT)}: {name}"
        for path in _sources()
        for name in REMOVED_NAMES
        if name in path.read_text("utf-8")
    )
    assert found == []


def test_nothing_in_the_package_asks_for_a_reveal_right():
    layers = {"access", "admin", "mcp", "executors", "query", "web"}
    found = []
    for path in _sources():
        if path.relative_to(ROOT).parts[0] not in layers:
            continue  # the object `Sensitive` has its own `reveal` argument
        for number, line in enumerate(path.read_text("utf-8").splitlines(), 1):
            clean = ALLOWED_REVEAL.sub("", line)
            if re.search(r"\breveal\s*[=:]|\"reveal\"|--reveal", clean):
                found.append(f"{path.relative_to(ROOT)}:{number}")
    assert found == []
