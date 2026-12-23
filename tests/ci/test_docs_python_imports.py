"""CI gate: verify every `beanie` import in documentation Python snippets resolves.

Scans every fenced Python block across `docs/**/*.md` (excluding historical
`docs/project/changelog.md` and legacy 2.x comparison blocks in
`docs/project/migrating-from-2x.md`) and checks that every `from beanie... import ...`
and `import beanie...` statement imports cleanly from the live `beanie` package.
"""

from __future__ import annotations

import ast
import importlib
import re
import textwrap
import warnings
from dataclasses import dataclass
from pathlib import Path

import pytest

from tests.support.process import REPOSITORY

pytestmark = pytest.mark.unit

DOCS_ROOT = REPOSITORY / "docs"
MIGRATION_GUIDE = "project/migrating-from-2x.md"
SKIP_PAGES = frozenset({"project/changelog.md"})
SKIP_MIGRATION_TABS = frozenset({"Beanie 2.x", "Before"})
EXPECTED_ERROR_MARKERS = (
    "RemovedNameError",
    "ModuleNotFoundError",
    "ImportError",
)

FENCE_OPEN_RE = re.compile(r"^([ \t]*)(`{3,})(?:python|py)(?:\b|$)")
TAB_HEADER_RE = re.compile(r'^([ \t]*)===\s+"([^"]+)"\s*$')
FALLBACK_IMPORT_FROM_RE = re.compile(
    r"^\s*from\s+(beanie(?:\.[A-Za-z_][A-Za-z0-9_]*)*)\s+import\s+(.+)$"
)


@dataclass(frozen=True, slots=True)
class DocImportRef:
    """A single `beanie` import found in a documentation fenced block."""

    rel_path: str
    line_no: int
    module: str
    name: str | None


def _is_beanie_module(module: str | None) -> bool:
    return module is not None and (
        module == "beanie" or module.startswith("beanie.")
    )


def _documents_expected_import_error(
    block_lines: list[str], start_idx: int, end_idx: int
) -> bool:
    """Return True when a migration-guide snippet annotates an expected error."""
    window_end = min(len(block_lines), end_idx + 2)
    window = "\n".join(block_lines[start_idx:window_end])
    return "#" in window and any(
        marker in window for marker in EXPECTED_ERROR_MARKERS
    )


def _parse_block_ast(code: str) -> tuple[ast.AST | None, int]:
    """Parse a snippet into an AST, returning `(tree, line_offset)`."""
    try:
        return ast.parse(code), 0
    except SyntaxError:
        wrapped = "async def _beanie_doc_snippet():\n" + textwrap.indent(
            code, "    "
        )
        try:
            return ast.parse(wrapped), 1
        except SyntaxError:
            return None, 0


def _extract_imports_from_block(
    rel_path: str,
    fence_start_line: int,
    raw_block_lines: list[str],
    *,
    allow_documented_errors: bool,
) -> list[DocImportRef]:
    code = textwrap.dedent("\n".join(raw_block_lines))
    dedented_lines = code.splitlines()
    tree, line_offset = _parse_block_ast(code)
    refs: list[DocImportRef] = []

    if tree is not None:
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and _is_beanie_module(
                node.module
            ):
                assert node.module is not None
                stmt_start = max(0, node.lineno - 1 - line_offset)
                stmt_end = max(
                    stmt_start,
                    (node.end_lineno or node.lineno) - 1 - line_offset,
                )
                if (
                    allow_documented_errors
                    and _documents_expected_import_error(
                        dedented_lines, stmt_start, stmt_end
                    )
                ):
                    continue
                for alias in node.names:
                    if alias.name == "*":
                        continue
                    refs.append(
                        DocImportRef(
                            rel_path=rel_path,
                            line_no=fence_start_line + 1 + stmt_start,
                            module=node.module,
                            name=alias.name,
                        )
                    )
            elif isinstance(node, ast.Import):
                stmt_start = max(0, node.lineno - 1 - line_offset)
                stmt_end = max(
                    stmt_start,
                    (node.end_lineno or node.lineno) - 1 - line_offset,
                )
                if (
                    allow_documented_errors
                    and _documents_expected_import_error(
                        dedented_lines, stmt_start, stmt_end
                    )
                ):
                    continue
                for alias in node.names:
                    if _is_beanie_module(alias.name):
                        refs.append(
                            DocImportRef(
                                rel_path=rel_path,
                                line_no=fence_start_line + 1 + stmt_start,
                                module=alias.name,
                                name=None,
                            )
                        )
        return refs

    # Fallback for partial snippets with intentional non-Python ellipsis.
    for offset, line in enumerate(dedented_lines):
        match = FALLBACK_IMPORT_FROM_RE.match(line)
        if match is None:
            continue
        if allow_documented_errors and _documents_expected_import_error(
            dedented_lines, offset, offset
        ):
            continue
        module = match.group(1)
        names_part = match.group(2).split("#", 1)[0].strip().strip("()")
        for raw_name in names_part.split(","):
            token = raw_name.strip().split(" as ", 1)[0].strip()
            if token and token != "*":
                refs.append(
                    DocImportRef(
                        rel_path=rel_path,
                        line_no=fence_start_line + 1 + offset,
                        module=module,
                        name=token,
                    )
                )
    return refs


def collect_doc_beanie_imports(docs_root: Path) -> list[DocImportRef]:
    """Collect all `beanie` imports from active Python blocks under `docs_root`."""
    refs: list[DocImportRef] = []
    for path in sorted(docs_root.rglob("*.md")):
        rel = path.relative_to(docs_root)
        if "build" in rel.parts:
            continue
        rel_posix = rel.as_posix()
        if rel_posix in SKIP_PAGES:
            continue

        is_migration_guide = rel_posix == MIGRATION_GUIDE
        lines = path.read_text(encoding="utf-8").splitlines()
        idx = 0
        current_tab: str | None = None
        tab_indent = -1
        prev_prose = ""

        while idx < len(lines):
            line = lines[idx]
            tab_match = TAB_HEADER_RE.match(line)
            if tab_match is not None:
                current_tab = tab_match.group(2)
                tab_indent = len(tab_match.group(1))
                prev_prose = ""
                idx += 1
                continue

            if current_tab is not None and line.strip():
                leading = len(line) - len(line.lstrip(" \t"))
                if leading <= tab_indent:
                    current_tab = None
                    tab_indent = -1

            fence_match = FENCE_OPEN_RE.match(line)
            if fence_match is not None:
                ticks = fence_match.group(2)
                fence_start_line = idx + 1
                idx += 1
                block_lines: list[str] = []
                close_re = re.compile(rf"^[ \t]*{re.escape(ticks)}\s*$")
                while idx < len(lines) and not close_re.match(lines[idx]):
                    block_lines.append(lines[idx])
                    idx += 1
                if idx < len(lines):
                    idx += 1

                skip_block = is_migration_guide and (
                    current_tab in SKIP_MIGRATION_TABS
                    or prev_prose == "Old (2.2.0):"
                )
                if not skip_block:
                    refs.extend(
                        _extract_imports_from_block(
                            rel_posix,
                            fence_start_line,
                            block_lines,
                            allow_documented_errors=is_migration_guide,
                        )
                    )
                prev_prose = ""
                continue

            if line.strip():
                prev_prose = line.strip()
            idx += 1

    return refs


def find_broken_doc_imports(docs_root: Path) -> list[str]:
    """Return human-readable failure lines for broken `beanie` doc imports."""
    failures: list[str] = []
    for ref in collect_doc_beanie_imports(docs_root):
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("ignore", DeprecationWarning)
                mod = importlib.import_module(ref.module)
        except Exception as exc:
            stmt = (
                f"from {ref.module} import {ref.name}"
                if ref.name is not None
                else f"import {ref.module}"
            )
            failures.append(
                f"  - docs/{ref.rel_path}:{ref.line_no}: `{stmt}` -> "
                f"{type(exc).__name__}: {exc}"
            )
            continue

        if ref.name is None:
            continue

        if hasattr(mod, ref.name):
            continue

        # Support `from beanie.pkg import submod` when submod is a submodule.
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("ignore", DeprecationWarning)
                importlib.import_module(f"{ref.module}.{ref.name}")
        except Exception:
            failures.append(
                f"  - docs/{ref.rel_path}:{ref.line_no}: "
                f"`from {ref.module} import {ref.name}` -> "
                f"ImportError: cannot import name {ref.name!r} from {ref.module!r}"
            )
    return failures


def test_all_doc_python_beanie_imports_resolve() -> None:
    refs = collect_doc_beanie_imports(DOCS_ROOT)
    assert len(refs) > 0, "expected to find beanie imports in docs/**/*.md"
    failures = find_broken_doc_imports(DOCS_ROOT)
    assert failures == [], (
        "Broken `beanie` import(s) found in documentation snippets:\n"
        + "\n".join(failures)
        + "\nHint: update the snippet to import from the current Beanie 3 "
        "public module."
    )


def test_find_broken_doc_imports_catches_bad_imports_and_respects_skips(
    tmp_path: Path,
) -> None:
    (tmp_path / "project").mkdir()
    (tmp_path / "odm").mkdir()

    (tmp_path / "odm" / "guide.md").write_text(
        "# Guide\n\n"
        "```python\n"
        "from beanie import Document\n"
        "from beanie.views import ViewChange\n"
        "from beanie.exceptions import RevisionIdChangedError\n"
        "```\n",
        encoding="utf-8",
    )
    (tmp_path / "project" / "changelog.md").write_text(
        "# Changelog\n\n"
        "```python\n"
        "from beanie.nonexistent_legacy import Gone\n"
        "```\n",
        encoding="utf-8",
    )
    (tmp_path / "project" / "migrating-from-2x.md").write_text(
        "# Migration\n\n"
        '=== "Beanie 2.x"\n\n'
        "    ```python\n"
        "    from beanie import DocumentWithSoftDelete\n"
        "    ```\n\n"
        '=== "Before"\n\n'
        "    ```python\n"
        "    from beanie.odm.fields import ExpressionField\n"
        "    ```\n\n"
        '=== "Beanie 3.0"\n\n'
        "    ```python\n"
        "    from beanie.documents import ViewChange\n"
        "    from beanie.exceptions import RevisionConflictError\n"
        "    ```\n",
        encoding="utf-8",
    )

    failures = find_broken_doc_imports(tmp_path)
    assert len(failures) == 2
    assert any(
        "from beanie.views import ViewChange" in line for line in failures
    )
    assert any(
        "from beanie.exceptions import RevisionIdChangedError" in line
        for line in failures
    )
