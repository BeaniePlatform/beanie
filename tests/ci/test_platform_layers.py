"""BEANI-1888 (decisions 77 A, 76, 72, 73): the layers of `beanie.platform`.

The panel, the MCP server and their shared layers live under `beanie.platform`
in five packages and stand in one order, each package knowing only the ones
before it:

    introspection -> explore -> access -> admin, mcp

`explore` is the old `beanie.query`. `admin` may use `mcp` (the assistant
reads the toolbox) and `mcp` never uses `admin`. Nothing is imported the other
way: the run of a query (`_query_run.py`, which calls the data service) belongs
to `access` or to its callers, not to `explore`, so `access` and `explore` form
no cycle.

Every package has an explicit non-empty `__all__`. A module with a `_` in its
path that belongs to another package is not imported: that is a ratchet. The
snapshot `platform_private_imports.json` holds how many such imports each pair
of packages has today; a number may go down (lower it in the snapshot) and
never up. An import under `if TYPE_CHECKING:` does not count."""

import ast
import importlib
import importlib.util
import json
import pathlib

from tests.ci.import_scan import imports_of
from tests.support.process import REPOSITORY

BEANIE = REPOSITORY / "beanie"
PLATFORM = BEANIE / "platform"
OLD = ("admin", "mcp", "access", "query", "introspection")
NEW = ("introspection", "explore", "access", "admin", "mcp")
# the rank of each package: a package imports the ones of a lower rank only
RANK = {"introspection": 0, "explore": 1, "access": 2, "admin": 3, "mcp": 3}
# (importer, imported) pairs of the same rank that are allowed, and why
SIDEWAYS = {("admin", "mcp"): "the assistant of the panel reads the toolbox"}
SNAPSHOT = pathlib.Path(__file__).parent / "platform_private_imports.json"


def _package_of(path: pathlib.Path) -> str:
    return ".".join(("beanie", *path.relative_to(BEANIE).parts[:-1]))


def _files(name: str) -> list[pathlib.Path]:
    return sorted((PLATFORM / name).rglob("*.py"))


def _require_platform_packages() -> None:
    missing = [n for n in NEW if not _files(n)]
    assert missing == [], f"beanie/platform has no python files for {missing}"


def test_the_five_packages_live_under_platform() -> None:
    assert (PLATFORM / "__init__.py").is_file(), (
        "beanie/platform/__init__.py is missing"
    )
    missing = [n for n in NEW if not (PLATFORM / n / "__init__.py").is_file()]
    assert missing == [], f"beanie/platform has no package {missing}"
    importlib.import_module("beanie.platform")
    for name in NEW:
        module = importlib.import_module(f"beanie.platform.{name}")
        assert module.__name__ == f"beanie.platform.{name}"
    left = [o for o in OLD if (BEANIE / o).exists()]
    assert left == [], f"the old folders are still there: {left}"
    still_importable = [
        o for o in OLD if importlib.util.find_spec(f"beanie.{o}") is not None
    ]
    assert still_importable == [], (
        f"the old packages are still importable: {still_importable}"
    )


def test_no_module_in_beanie_imports_old_platform_paths() -> None:
    found: list[str] = []
    for path in sorted(BEANIE.rglob("*.py")):
        for module, line in imports_of(
            path.read_text(encoding="utf-8"),
            _package_of(path),
            include_type_checking=True,
        ):
            parts = module.split(".")
            if len(parts) >= 2 and parts[0] == "beanie" and parts[1] in OLD:
                where = path.relative_to(BEANIE).as_posix()
                found.append(f"{where}:{line} imports {module}")
    assert found == [], f"stale old-path imports in beanie/: {found[:10]}"


def test_no_package_imports_a_package_above_it() -> None:
    _require_platform_packages()
    found: list[str] = []
    for name in NEW:
        for path in _files(name):
            for module, line in imports_of(
                path.read_text(encoding="utf-8"), _package_of(path)
            ):
                parts = module.split(".")
                if parts[:2] != ["beanie", "platform"] or len(parts) < 3:
                    continue
                other = parts[2]
                if other == name or other not in RANK:
                    continue
                rank, other_rank = RANK[name], RANK[other]
                if other_rank < rank or (name, other) in SIDEWAYS:
                    continue
                where = path.relative_to(BEANIE).as_posix()
                found.append(f"{where}:{line} {name} imports {other}")
    assert found == []


def test_the_packages_form_no_cycle() -> None:
    _require_platform_packages()
    edges: dict[str, set[str]] = {n: set() for n in NEW}
    for name in NEW:
        for path in _files(name):
            for module, _ in imports_of(
                path.read_text(encoding="utf-8"), _package_of(path)
            ):
                parts = module.split(".")
                if (
                    parts[:2] == ["beanie", "platform"]
                    and len(parts) > 2
                    and parts[2] in edges
                    and parts[2] != name
                ):
                    edges[name].add(parts[2])
    cycles: list[str] = []
    for start in NEW:
        stack: list[tuple[str, list[str]]] = [(start, [start])]
        while stack:
            node, trail = stack.pop()
            for nxt in sorted(edges[node]):
                if nxt == start:
                    cycles.append(" -> ".join([*trail, nxt]))
                elif nxt not in trail:
                    stack.append((nxt, [*trail, nxt]))
    assert cycles == []


def _all_of(path: pathlib.Path) -> list[str] | None:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for node in tree.body:
        targets: list[ast.expr] = []
        value: ast.expr | None = None
        if isinstance(node, ast.Assign):
            targets, value = node.targets, node.value
        elif isinstance(node, ast.AnnAssign):
            targets, value = [node.target], node.value
        if value is not None and any(
            isinstance(t, ast.Name) and t.id == "__all__" for t in targets
        ):
            return [
                e.value
                for e in ast.walk(value)
                if isinstance(e, ast.Constant) and isinstance(e.value, str)
            ]
    return None


def test_every_package_names_its_interface() -> None:
    _require_platform_packages()
    without: list[str] = []
    missing_symbols: list[str] = []
    for name in NEW:
        init_path = PLATFORM / name / "__init__.py"
        if not init_path.is_file():
            without.append(name)
            continue
        names = _all_of(init_path)
        if not names:
            without.append(name)
            continue
        module = importlib.import_module(f"beanie.platform.{name}")
        for symbol in names:
            if not hasattr(module, symbol):
                missing_symbols.append(f"beanie.platform.{name}.{symbol}")
    assert without == [], f"missing or empty __all__ in the packages {without}"
    assert missing_symbols == [], (
        f"symbols in __all__ missing from imported packages: {missing_symbols}"
    )


def _private_imports() -> dict[str, int]:
    counts: dict[str, int] = {}
    roots = [(n, PLATFORM / n) for n in NEW] + [("outside", BEANIE)]
    for group, root in roots:
        for path in sorted(root.rglob("*.py")):
            if group == "outside" and (
                PLATFORM in path.parents or path.parent == PLATFORM
            ):
                continue
            for module, _ in imports_of(
                path.read_text(encoding="utf-8"), _package_of(path)
            ):
                parts = module.split(".")
                if parts[:2] != ["beanie", "platform"] or len(parts) < 4:
                    continue
                target = parts[2]
                if target == group or target not in RANK:
                    continue
                if any(p.startswith("_") for p in parts[3:]):
                    key = f"{group} -> {target}"
                    counts[key] = counts.get(key, 0) + 1
    return counts


def test_a_private_module_of_another_package_is_imported_no_more_than_today() -> (
    None
):
    _require_platform_packages()
    now = _private_imports()
    allowed = json.loads(SNAPSHOT.read_text(encoding="utf-8"))
    more = {k: v for k, v in now.items() if v > allowed.get(k, 0)}
    assert more == {}, f"more private imports than the snapshot: {more}"
    fewer = {k: v for k, v in allowed.items() if now.get(k, 0) < v}
    assert fewer == {}, f"lower the snapshot, the numbers went down: {fewer}"


def test_the_pending_list_of_the_move_is_gone() -> None:
    text = (REPOSITORY / "tests/ci/test_public_module_rules.py").read_text(
        encoding="utf-8"
    )
    assert "PENDING_1888" not in text


def test_the_layer_scan_sees_platform_forms() -> None:
    source = (
        "from typing import TYPE_CHECKING\n"
        "from beanie.platform import admin\n"
        "from .. import admin as panel\n"
        "from beanie.platform.explore import _cost\n"
        "from ..explore import _cost as rel_cost\n"
        "if TYPE_CHECKING:\n"
        "    from beanie.query import hidden\n"
        "if not TYPE_CHECKING:\n"
        "    from beanie.platform.introspection import _schema\n"
    )
    runtime = [m for m, _ in imports_of(source, "beanie.platform.mcp")]
    assert "beanie.platform.admin" in runtime
    assert runtime.count("beanie.platform.admin") == 2
    assert "beanie.platform.explore._cost" in runtime
    assert runtime.count("beanie.platform.explore._cost") == 2
    assert "beanie.platform.introspection._schema" in runtime
    assert "beanie.query" not in runtime

    with_tc = [
        m
        for m, _ in imports_of(
            source, "beanie.platform.mcp", include_type_checking=True
        )
    ]
    assert "beanie.query" in with_tc
    assert "beanie.platform.introspection._schema" in with_tc
