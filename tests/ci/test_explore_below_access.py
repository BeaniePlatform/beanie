"""The query layer (explore) sits below the data-access layer: no module of
the query package imports `beanie.platform.access`, and the runner that calls the data
service lives in the access package (BEANI-1888, decision 77 A: the order is
introspection, explore, access, then admin and mcp)."""

import ast
import importlib
import importlib.util
import pathlib


def _package_dir(name: str) -> pathlib.Path:
    spec = importlib.util.find_spec(name)
    assert spec is not None
    assert spec.submodule_search_locations
    return pathlib.Path(next(iter(spec.submodule_search_locations)))


def _absolute(node: ast.ImportFrom, package: str) -> str:
    """The dotted module of a `from` import, a relative one resolved."""
    if not node.level:
        return node.module or ""
    parts = package.split(".")[: len(package.split(".")) - node.level + 1]
    return ".".join([*parts, *([node.module] if node.module else [])])


def _imported_modules(path: pathlib.Path) -> list[tuple[str, int]]:
    """(module, line) of every import outside `if TYPE_CHECKING:`."""
    package = f"beanie.platform.explore.{path.stem}".rsplit(".", 1)[0]
    tree = ast.parse(path.read_text(encoding="utf-8"))
    found: list[tuple[str, int]] = []

    def visit(nodes: list[ast.stmt]) -> None:
        for node in nodes:
            if isinstance(node, ast.If) and ast.unparse(node.test) in (
                "TYPE_CHECKING",
                "typing.TYPE_CHECKING",
            ):
                visit(node.orelse)
                continue
            if isinstance(node, ast.Import):
                found.extend((alias.name, node.lineno) for alias in node.names)
            elif isinstance(node, ast.ImportFrom):
                base = _absolute(node, package)
                found.append((base, node.lineno))
                # `from beanie import access` names a module by its alias
                found.extend(
                    (f"{base}.{a.name}", node.lineno) for a in node.names
                )
            for field in ("body", "orelse", "finalbody", "handlers"):
                inner = getattr(node, field, None)
                if isinstance(inner, list):
                    visit([n for n in inner if isinstance(n, ast.stmt)])
                    for handler in inner:
                        if isinstance(handler, ast.ExceptHandler):
                            visit(handler.body)

    visit(tree.body)
    return found


def test_no_module_of_the_query_package_imports_access() -> None:
    offenders = [
        f"{path.name}:{line} imports {module}"
        for path in sorted(
            _package_dir("beanie.platform.explore").glob("*.py")
        )
        for module, line in _imported_modules(path)
        if module == "beanie.platform.access"
        or module.startswith("beanie.platform.access.")
    ]
    assert offenders == []


def test_the_query_runner_lives_in_the_access_package() -> None:
    assert not (_package_dir("beanie.platform.explore") / "_run.py").exists()
    runner = importlib.import_module("beanie.platform.access._query_run")
    assert {"QueryRunner", "QueryResult"} <= set(vars(runner))


def test_the_scan_sees_every_form(tmp_path: pathlib.Path) -> None:
    source = tmp_path / "x.py"
    source.write_text(
        "from typing import TYPE_CHECKING\n"
        "from beanie.platform import access\n"
        "from beanie.platform.access import y\n"
        "from .. import access as z\n"
        "def f():\n"
        "    import beanie.platform.access.w\n"
        "if not TYPE_CHECKING:\n"
        "    from beanie.platform.access import v\n"
        "if TYPE_CHECKING:\n"
        "    from beanie.platform.access import hidden\n",
        encoding="utf-8",
    )
    lines = {
        line
        for module, line in _imported_modules(source)
        if module == "beanie.platform.access"
        or module.startswith("beanie.platform.access.")
    }
    assert lines == {2, 3, 4, 6, 8}
