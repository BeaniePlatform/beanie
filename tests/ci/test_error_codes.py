"""BEANI-521 (decision 81 A): every error of Beanie has a `beanie_code`, a
stable machine name. The code is written in the class body of each class
(not inherited, not generated), it is snake_case and unique.

The modules listed here are the Core ones. The classes of a surface (access,
admin, auth, charts, fastapi, introspection, mcp, migrations) are other
packages: their owner adds the module to MODULES when the classes there get
their codes. The driver wrappers (beanie/_odm/utils/driver_errors.py) have
theirs already and are listed too."""

import ast
import re

import pytest

from tests.ci.error_classes import classes
from tests.support.process import REPOSITORY

SNAKE_CASE = re.compile(r"[a-z][a-z0-9]*(_[a-z0-9]+)*")


def test_the_listed_modules_have_classes():
    assert len(classes()) > 80


@pytest.mark.parametrize("cls", classes(), ids=lambda cls: cls.__name__)
def test_a_class_has_a_code_of_its_own(cls):
    assert "beanie_code" in vars(cls), (
        f"{cls.__name__} has no beanie_code in its class body: give it a "
        "stable snake_case name, for example beanie_code = 'duplicate_key'"
    )
    code = vars(cls)["beanie_code"]
    assert isinstance(code, str)
    assert SNAKE_CASE.fullmatch(code), f"{cls.__name__}: {code!r}"


def test_no_two_classes_share_a_code():
    owners: dict[str, list[str]] = {}
    for cls in classes():
        code = vars(cls).get("beanie_code")
        if code is not None:
            owners.setdefault(code, []).append(cls.__name__)
    shared = {code: names for code, names in owners.items() if len(names) > 1}
    assert not shared, shared


# A raise site can give a more exact code than its class: `code="..."` in
# the call. Such a code is snake_case and is not the code of a class.
SOURCE = REPOSITORY / "beanie"


def raise_site_codes() -> dict[str, set[str]]:
    found: dict[str, set[str]] = {}
    for path in sorted(SOURCE.rglob("*.py")):
        for node in ast.walk(ast.parse(path.read_text())):
            if not isinstance(node, ast.Call):
                continue
            for keyword in node.keywords:
                value = keyword.value
                if (
                    keyword.arg == "code"
                    and isinstance(value, ast.Constant)
                    and isinstance(value.value, str)
                ):
                    found.setdefault(value.value, set()).add(
                        path.relative_to(SOURCE).as_posix()
                    )
    return found


def test_a_code_at_a_raise_site_is_snake_case():
    found = raise_site_codes()
    assert len(found) > 10
    bad = sorted(code for code in found if not SNAKE_CASE.fullmatch(code))
    assert not bad, bad


def test_a_code_at_a_raise_site_is_not_the_code_of_a_class():
    taken = {
        vars(cls)["beanie_code"]
        for cls in classes()
        if "beanie_code" in vars(cls)
    }
    clash = sorted(set(raise_site_codes()) & taken)
    assert not clash, clash
