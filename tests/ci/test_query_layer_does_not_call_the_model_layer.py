"""The ODM query layer does not call the model layer.

A query that needs a query of its model builds it itself, so that the database
of the query is not lost on the way (a call of `document_model.find_many`
starts a new query that has no database).
"""

import ast
from pathlib import Path

import pytest

import beanie

pytestmark = pytest.mark.unit

QUERIES = Path(beanie.__file__).parent / "_odm" / "queries"
MODEL_CALLS = {"find_many", "find_one", "insert_one", "get_pymongo_collection"}
PRIVATE_NAMES = {"_database", "_document_models", "_children"}


def _is_the_model(node: ast.expr) -> bool:
    return isinstance(node, ast.Attribute) and node.attr == "document_model"


def _violations_in(source: str, name: str) -> list[str]:
    found = []
    for node in ast.walk(ast.parse(source)):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if (
            isinstance(func, ast.Attribute)
            and func.attr in MODEL_CALLS
            and _is_the_model(func.value)
        ):
            found.append(f"{name}:{node.lineno} {func.attr}")
        if (
            isinstance(func, ast.Name)
            and func.id == "getattr"
            and len(node.args) >= 2
            and isinstance(node.args[1], ast.Constant)
            and node.args[1].value in PRIVATE_NAMES
        ):
            found.append(f"{name}:{node.lineno} getattr")
    return found


def _violations() -> list[str]:
    return [
        found
        for path in sorted(QUERIES.rglob("*.py"))
        for found in _violations_in(path.read_text("utf-8"), path.name)
    ]


def test_the_query_layer_does_not_call_the_model_layer():
    assert list(QUERIES.rglob("*.py")), (
        f"no query modules found under {QUERIES}"
    )
    assert _violations() == []


def test_the_guard_sees_a_call_of_the_model_and_a_private_read():
    source = (
        "self.document_model.find_many(1)\n"
        "self.document_model.find_one(1)\n"
        "self.document_model.insert_one(doc)\n"
        "self.document_model.get_pymongo_collection()\n"
        "getattr(self, '_database', None)\n"
        "getattr(self, '_document_models', None)\n"
        "getattr(self, '_children', None)\n"
        "getattr(self, 'name', None)\n"
        "other.find_many(1)\n"
    )
    assert _violations_in(source, "sample.py") == [
        "sample.py:1 find_many",
        "sample.py:2 find_one",
        "sample.py:3 insert_one",
        "sample.py:4 get_pymongo_collection",
        "sample.py:5 getattr",
        "sample.py:6 getattr",
        "sample.py:7 getattr",
    ]
