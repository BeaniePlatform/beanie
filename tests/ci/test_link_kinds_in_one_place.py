"""BEANI-1135: what kind of link a field is, and which document is "the same
one", are answered in one place (`beanie/_odm/fields/link.py`).

Before, the kinds were asked through string sets that each module made again
(`encoder.py`), and the identity of a document was decided by two functions
that answered differently for an object without an id. A module that wants to
know "is it a back link", "is it a list", "is it optional" asks `LinkTypes`;
a module that wants to know "is it the same document" asks
`document_identity`.
"""

import ast

from beanie._odm import cascade
from beanie._odm.fields.link import LinkTypes
from tests.support.process import REPOSITORY

ROOT = REPOSITORY / "beanie"
# "LIST" and "DIRECT" alone are ordinary words in other modules; the other
# six names are specific to links
KIND_NAMES = {
    member.name
    for member in LinkTypes
    if "BACK" in member.name or member.name.startswith("OPTIONAL_")
}


def test_no_module_but_link_py_writes_the_name_of_a_link_kind_as_text():
    """The mutation: put `{"BACK_DIRECT", ...}` back into any module and this
    test names the file."""
    found: list[str] = []
    for path in (ROOT / "_odm").rglob("*.py"):
        relative = path.relative_to(ROOT).as_posix()
        if relative == "_odm/fields/link.py":
            continue
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if (
                isinstance(node, ast.Constant)
                and isinstance(node.value, str)
                and node.value in KIND_NAMES
            ):
                found.append(f"{relative}:{node.lineno} {node.value!r}")
    assert found == []


def test_the_cascade_has_no_identity_function_of_its_own():
    assert not hasattr(cascade, "_identity")
