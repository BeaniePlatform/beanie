"""docs/odm/errors.md, section "Error codes" (BEANI-521): one table of
`beanie_code` and class, equal to the codes written in the classes, in both
directions."""

import re
from functools import cache

from tests.ci.error_classes import classes
from tests.support.process import REPOSITORY

PAGE = REPOSITORY / "docs" / "odm" / "errors.md"
ROW = re.compile(r"^\| `([a-z0-9_]+)` \| `(\w+)` \|", re.MULTILINE)


@cache
def table() -> dict[str, str]:
    text = PAGE.read_text(encoding="utf8")
    assert "\n## Error codes\n" in text, "the page has no section Error codes"
    start = text.index("\n## Error codes\n")
    end = text.find("\n## ", start + 1)
    section = text[start : end if end != -1 else len(text)]
    return {code: name for code, name in ROW.findall(section)}


@cache
def written() -> dict[str, str]:
    """The `beanie_code` written in the body of each error class (the
    exceptions package and the driver wrappers)."""
    return {
        vars(cls)["beanie_code"]: cls.__name__
        for cls in classes()
        if "beanie_code" in vars(cls)
    }


def test_every_code_of_a_class_is_a_row_of_the_table():
    missing = sorted(set(written()) - set(table()))
    assert not missing, f"codes with no row: {missing}"


def test_every_row_is_the_code_of_that_class():
    codes = written()
    wrong = {
        code: (name, codes.get(code))
        for code, name in table().items()
        if codes.get(code) != name
    }
    assert not wrong, f"rows that do not match the classes: {wrong}"
