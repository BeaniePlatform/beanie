"""BEANI-2042 S6: one EJSON layer. A user-visible JSON text is made and read
by `beanie._codec.ejson`; `json_util.dumps` and `json_util.loads` stay only in
the places where the form is a storage format. The storage forms are pinned
below, so the fingerprint of a document, the text of an index spec and the
cursor of a page do not move.
Mutation: put `json_util.dumps(` into a panel file and the scan names it."""

import ast
from pathlib import Path

import beanie

ROOT = Path(beanie.__file__).parent

# the storage forms (canonical Extended JSON): changing one moves a stored
# or hashed value, so they keep their own call and are pinned in this file
STORAGE = {
    ("_odm/queries/find/paginate.py", "dumps"): "the cursor of a page",
    ("_odm/queries/find/paginate.py", "loads"): "the cursor of a page",
    ("_codec/ejson.py", "dumps"): "the layer itself",
    ("_codec/ejson.py", "object_hook"): "the layer itself",
    ("_codec/ejson.py", "JSONOptions"): "the layer itself",
}


def _json_util_calls() -> set[tuple[str, str]]:
    found = set()
    for path in ROOT.rglob("*.py"):
        tree = ast.parse(path.read_text())
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and isinstance(node.func.value, ast.Name)
                and node.func.value.id == "json_util"
            ):
                found.add(
                    (
                        str(path.relative_to(ROOT)).replace("\\", "/"),
                        node.func.attr,
                    )
                )
    return found


def test_json_util_is_used_only_for_storage_forms():
    assert _json_util_calls() - set(STORAGE) == set()


def test_a_storage_place_that_lost_its_call_leaves_the_list():
    assert set(STORAGE) - _json_util_calls() == set()
