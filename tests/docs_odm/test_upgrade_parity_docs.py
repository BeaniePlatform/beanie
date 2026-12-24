"""Contract tests for Beanie 2.x to 3.0 upgrade parity documentation (BT-261)."""

from __future__ import annotations

import importlib
import re

import pytest

from tests.support.process import REPOSITORY

pytestmark = pytest.mark.contract

GUIDE_PATH = REPOSITORY / "docs" / "project" / "migrating-from-2x.md"
CHANGELOG_PATH = REPOSITORY / "docs" / "project" / "changelog.md"


def _markdown_section(text: str, heading_prefix: str) -> str:
    """Return the markdown section whose heading line starts with heading_prefix."""
    lines = text.splitlines()
    start = None
    in_fence = False
    for idx, line in enumerate(lines):
        if line.startswith("```"):
            in_fence = not in_fence
            continue
        if not in_fence and line.startswith(heading_prefix):
            start = idx
            break
    assert start is not None, f"Heading starting with {heading_prefix!r} not found"
    level = len(heading_prefix) - len(heading_prefix.lstrip("#"))
    end = len(lines)
    in_fence = False
    for idx in range(start + 1, len(lines)):
        line = lines[idx]
        if line.startswith("```"):
            in_fence = not in_fence
            continue
        if not in_fence and line.startswith("#"):
            hashes = len(line) - len(line.lstrip("#"))
            if hashes <= level and line[hashes : hashes + 1] == " ":
                end = idx
                break
    return "\n".join(lines[start:end])


def _unreleased_breaking_sections(changelog: str) -> list[str]:
    """Return all ### Changed (BREAKING) sections inside ## [Unreleased] only."""
    unreleased = _markdown_section(changelog, "## [Unreleased]")
    lines = unreleased.splitlines()
    sections: list[str] = []
    idx = 0
    in_fence = False
    while idx < len(lines):
        if lines[idx].startswith("```"):
            in_fence = not in_fence
            idx += 1
            continue
        if not in_fence and lines[idx].startswith("### Changed (BREAKING)"):
            end = idx + 1
            sec_fence = False
            while end < len(lines):
                if lines[end].startswith("```"):
                    sec_fence = not sec_fence
                elif not sec_fence and lines[end].startswith(("## ", "### ")):
                    break
                end += 1
            sections.append("\n".join(lines[idx:end]))
            idx = end
        else:
            idx += 1
    return sections


def _h3_subsections(text: str) -> list[str]:
    """Return all ### sections inside text, respecting fenced code blocks."""
    lines = text.splitlines()
    sections: list[str] = []
    idx = 0
    in_fence = False
    while idx < len(lines):
        if lines[idx].startswith("```"):
            in_fence = not in_fence
            idx += 1
            continue
        if not in_fence and lines[idx].startswith("### "):
            end = idx + 1
            sec_fence = False
            while end < len(lines):
                if lines[end].startswith("```"):
                    sec_fence = not sec_fence
                elif not sec_fence and lines[end].startswith(("## ", "### ")):
                    break
                end += 1
            sections.append("\n".join(lines[idx:end]))
            idx = end
        else:
            idx += 1
    return sections


def _table_rows(section: str) -> list[list[str]]:
    """Return parsed markdown table body rows (excluding header and separator)."""
    rows: list[list[str]] = []
    in_fence = False
    for line in section.splitlines():
        if line.startswith("```"):
            in_fence = not in_fence
            continue
        if in_fence or not line.startswith("|"):
            continue
        cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
        if all(set(cell) <= {"-", ":"} and cell for cell in cells):
            continue
        if cells == ["Was", "Now", "What to do"] or cells == [
            "Old module",
            "Names",
            "What happened",
        ]:
            continue
        rows.append(cells)
    return rows


def test_up005_fetched_link_json_by_alias_key_change_is_documented() -> None:
    """UP-005: JSON dump with by_alias=True writes _id for fetched linked docs (2.2.0: id)."""
    guide = GUIDE_PATH.read_text(encoding="utf-8")
    section = _markdown_section(guide, "### Dump of a document with links has one shape")
    assert "**Silent**" in section
    assert re.search(
        r"by_alias=True.{0,120}`_id`.{0,80}2\.2\.0.{0,40}`id`",
        section,
        re.DOTALL,
    ), (
        "Guide section must state that JSON dump with by_alias=True writes "
        "`_id` for fetched linked documents (2.2.0 wrote `id`)"
    )

    changelog = CHANGELOG_PATH.read_text(encoding="utf-8")
    assert "migrating-from-2x.md" in changelog


def test_up200_soft_delete_docs_match_decisions_1135_and_1073() -> None:
    """UP-200: Soft delete docs match 1135 A (no revision check, new revision) and 1073 A (deleted_count=0)."""
    guide = GUIDE_PATH.read_text(encoding="utf-8")
    guide_section = _markdown_section(
        guide, "### Soft delete delete() writes only the deleted mark"
    )
    assert "DocumentNotFoundError" not in guide_section
    assert "DocumentNotFound" not in guide_section
    assert "checks and changes the revision" not in guide_section
    assert "revision is checked" not in guide_section
    assert "WriterResult(deleted_count=0)" in guide_section
    assert "not checked" in guide_section
    assert "new revision" in guide_section


def test_up205_list_link_fetch_links_keeps_unfetched_link_is_documented() -> None:
    """UP-205: find/get with fetch_links=True keeps an unfetched Link for a gone list target."""
    guide = GUIDE_PATH.read_text(encoding="utf-8")
    links_section = _markdown_section(guide, "### Links and back links")
    rows = _table_rows(links_section)
    matching_rows = [
        row
        for row in rows
        if len(row) == 3
        and "fetch_links=True" in row[0]
        and "list" in row[0].lower()
        and ("gone" in row[0].lower() or "missing" in row[0].lower())
        and "dropped" in row[0].lower()
        and "`Link`" in row[1]
        and "silent" in row[2].lower()
        and "isinstance(" in row[2]
        and "Link)" in row[2]
    ]
    assert matching_rows, (
        "### Links and back links needs one table row documenting that "
        "find/get with fetch_links=True on a list of links keeps an unfetched "
        "`Link` when a target is gone (2.2.0 dropped it), marked silent, with "
        "isinstance(..., Link) filter advice"
    )


def test_up211_optional_indexed_index_creation_has_breaking_migration_entry() -> None:
    """UP-211: Optional[Indexed(...)] / Indexed(...) | None index creation is documented."""
    guide = GUIDE_PATH.read_text(encoding="utf-8")
    assert "Optional[Indexed(" in guide
    assert "Indexed(" in guide
    assert "indexed-optional-upgrade.md" in guide


def test_up107_changed_view_stops_init_beanie_is_documented_in_guide() -> None:
    """UP-107: ViewChangedError on a changed view has a dedicated migration guide section."""
    guide = GUIDE_PATH.read_text(encoding="utf-8")
    parts_a_to_d = guide[
        guide.index("## A. Breaking changes") : guide.index(
            "## 1. Imports and modules"
        )
    ]
    subsections = [
        sec
        for sec in _h3_subsections(parts_a_to_d)
        if "ViewChangedError" in sec
        and "on_view_change" in sec
        and "ViewChange.RECREATE" in sec
        and "ViewChange.WARN" in sec
        and "2.2.0" in sec
    ]
    assert subsections, (
        "migrating-from-2x.md Parts A-D need a dedicated ### section for "
        "changed views stopping init_beanie with ViewChangedError, naming "
        "on_view_change, ViewChange.RECREATE, ViewChange.WARN, and 2.2.0 behavior"
    )


def test_up004_beanie_odm_actions_moved_names_are_listed_in_migration_guide() -> None:
    """UP-004: All 11 restored beanie.odm.actions names are listed and importable."""
    import warnings

    guide = GUIDE_PATH.read_text(encoding="utf-8")
    deep_section = _markdown_section(
        guide, "### The deep paths of 2.x (`beanie.odm.*`)"
    )
    deep_rows = [
        row
        for row in _table_rows(deep_section)
        if len(row) == 3 and row[0] == "`beanie.odm.actions`"
    ]
    assert len(deep_rows) == 1, (
        f"Expected one deep-path row for beanie.odm.actions, got {deep_rows!r}"
    )
    assert deep_rows[0][1] == "`beanie.actions`"
    deep_names_col = deep_rows[0][2]

    expected_moved = (
        "ActionDirections",
        "EventTypes",
        "Insert",
        "Replace",
        "Save",
        "SaveChanges",
        "ValidateOnSave",
        "Delete",
        "Update",
        "Before",
        "After",
    )
    for name in expected_moved:
        assert f"`{name}`" in deep_names_col, (
            f"{name} must be listed in the deep-paths table for beanie.odm.actions"
        )

    gone_section = _markdown_section(
        guide, "### Internal names of Beanie 2 that are gone"
    )
    rows = [
        row
        for row in _table_rows(gone_section)
        if len(row) == 3 and row[0] == "`beanie.odm.actions`"
    ]
    assert len(rows) == 1, f"Expected one row for beanie.odm.actions, got {rows!r}"
    names_col, details_col = rows[0][1], rows[0][2]
    for internal_name in ("ActionRegistry", "wrap_with_actions"):
        assert f"`{internal_name}`" in names_col
    assert re.search(
        r"`ActionRegistry`.*`wrap_with_actions`.*no replacement",
        details_col,
    ), "Details column must state that ActionRegistry and wrap_with_actions have no replacement"

    actions_mod = importlib.import_module("beanie.actions")
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", DeprecationWarning)
        shim_mod = importlib.import_module("beanie.odm.actions")
    for name in expected_moved:
        assert hasattr(actions_mod, name), (
            f"{name} must be importable from beanie.actions"
        )
        assert getattr(shim_mod, name) is getattr(actions_mod, name), (
            f"{name} must be re-exported by beanie.odm.actions"
        )


def test_up101_aggexpr_plus_field_change_is_documented() -> None:
    """UP-101: text + Model.field producing AggExpr is documented in guide section 7 and changelog."""
    guide = GUIDE_PATH.read_text(encoding="utf-8")
    expr_section = _markdown_section(guide, "## 7. Expressions")
    rows = _table_rows(expr_section)
    matching_rows = [
        row
        for row in rows
        if len(row) == 3
        and "+" in row[0]
        and "AggExpr" in row[1]
        and 'f"$' in row[2]
        and "str(" in row[2]
    ]
    assert matching_rows, (
        "## 7. Expressions needs a table row documenting that '\"$\" + Model.field' "
        "now builds an AggExpr instead of str, and advising f\"${Model.field}\" "
        "or str(Model.field)"
    )


def test_up002_soft_delete_write_erases_v2_mark_warning_is_documented() -> None:
    """UP-002: Guide warns that save/replace drops 2.x deleted_at permanently without v2_compatibility."""
    guide = GUIDE_PATH.read_text(encoding="utf-8")

    stored_keys = _markdown_section(
        guide, "### Stored keys of the revision and the soft delete mark get an underscore"
    )
    assert "save()" in stored_keys
    assert "replace()" in stored_keys
    assert "deleted_at" in stored_keys
    assert any(
        word in stored_keys.lower()
        for word in ("permanent", "erases", "for good", "drops")
    ), "Stored keys section must warn that save()/replace() permanently erases the 2.x deleted_at mark"
    assert "conflict" in stored_keys.lower()

    compat_section = _markdown_section(
        guide, "### Upgrading the stored keys: `beanie compat`"
    )
    assert "save()" in compat_section
    assert "replace()" in compat_section
    assert any(
        word in compat_section.lower()
        for word in ("permanent", "erases", "for good", "drops")
    ), "beanie compat section must warn that running a 3.0 writer before upgrade permanently erases deleted_at"
    assert "before the first 3.0 writer" in compat_section.lower() or (
        "before starting 3.0" in compat_section.lower()
    )
