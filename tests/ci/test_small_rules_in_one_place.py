"""BEANI-1575, the small duplicates: a rule that was written in several
places has one place, and a scan keeps it so.

- The collection name patterns (`only`, `exclude`) are matched by
  `beanie.platform.introspection._select.matches`. `fnmatch` is imported only there
  and in the two modules that match policy patterns (roles and reveal rules,
  which have their own rule of segments).
- The check of a Bearer token header is `bearer_matches` of
  `beanie.notebook._container.token`, with a constant time comparison.
"""

import ast

import pytest

from beanie.notebook._container.token import bearer_matches
from tests.support.process import REPOSITORY

ROOT = REPOSITORY

FNMATCH_ALLOWED: dict[str, str] = {}
BEARER_ALLOWED = {
    "beanie/notebook/_container/token.py": "the one check of the header",
}


def _files():
    for path in sorted((ROOT / "beanie").rglob("*.py")):
        yield path.relative_to(ROOT).as_posix(), path


def _imports_fnmatch(tree: ast.AST) -> bool:
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            if any(alias.name == "fnmatch" for alias in node.names):
                return True
        if isinstance(node, ast.ImportFrom) and node.module == "fnmatch":
            return True
    return False


def test_fnmatch_is_used_only_where_the_rule_is():
    found = {
        name
        for name, path in _files()
        if _imports_fnmatch(ast.parse(path.read_text("utf-8")))
    }
    assert found <= set(FNMATCH_ALLOWED), sorted(found - set(FNMATCH_ALLOWED))
    assert found == set(FNMATCH_ALLOWED), "an allowed entry is stale"


def test_the_bearer_prefix_is_read_only_in_the_one_check():
    found = set()
    for name, path in _files():
        for node in ast.walk(ast.parse(path.read_text("utf-8"))):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr in {"startswith", "removeprefix"}
                and node.args
                and isinstance(node.args[0], ast.Constant)
                and node.args[0].value == "Bearer "
            ):
                found.add(name)
    assert found == set(BEARER_ALLOWED), sorted(found)


@pytest.mark.parametrize(
    "header,secret,answer",
    [
        ("Bearer s3cret", b"s3cret", True),
        ("Bearer wrong", b"s3cret", False),
        ("Bearer ", b"s3cret", False),
        ("s3cret", b"s3cret", False),
        ("bearer s3cret", b"s3cret", False),
        ("", b"s3cret", False),
    ],
)
def test_the_bearer_check(header, secret, answer):
    assert bearer_matches(header, secret) is answer
