"""AST import scanner shared by CI layer-order tests."""

import ast

EXPAND_BASES = frozenset(
    {
        "beanie",
        "beanie.platform",
        "beanie.platform.introspection",
        "beanie.platform.explore",
        "beanie.platform.access",
        "beanie.platform.admin",
        "beanie.platform.mcp",
        "beanie.auth",
    }
)


def _is_type_checking(test: ast.expr) -> bool:
    return (isinstance(test, ast.Name) and test.id == "TYPE_CHECKING") or (
        isinstance(test, ast.Attribute) and test.attr == "TYPE_CHECKING"
    )


def imports_of(
    source: str,
    package: str = "beanie",
    *,
    include_type_checking: bool = False,
) -> list[tuple[str, int]]:
    """(module, line) of every import; functions and every compound statement
    are read. By default imports under `if TYPE_CHECKING:` are skipped; pass
    `include_type_checking=True` to include them. A relative import is resolved
    against `package` (the package of the module); `from beanie import admin`
    gives `beanie.admin`."""
    found: list[tuple[str, int]] = []

    def visit(node: ast.AST) -> None:
        if (
            not include_type_checking
            and isinstance(node, ast.If)
            and _is_type_checking(node.test)
        ):
            for child in node.orelse:
                visit(child)
            return
        if isinstance(node, ast.Import):
            found.extend((a.name, node.lineno) for a in node.names)
        elif isinstance(node, ast.ImportFrom):
            base = node.module or ""
            if node.level:
                parts = package.split(".")
                parts = parts[: len(parts) - node.level + 1]
                base = ".".join([*parts, *([base] if base else [])])
            found.append((base, node.lineno))
            if base in EXPAND_BASES:
                found.extend(
                    (f"{base}.{a.name}", node.lineno) for a in node.names
                )
        for inner in ast.iter_child_nodes(node):
            visit(inner)

    visit(ast.parse(source))
    return found
