"""docs/batteries/fastapi.md, "The same body in another framework":
`beanie.web.describe` does what the page says."""

import re

import beanie.fastapi
from beanie.exceptions import (
    BeanieError,
    DocumentNotFoundError,
    RevisionConflictError,
)
from beanie.web import describe
from tests.support.process import REPOSITORY

PAGE = REPOSITORY / "docs" / "batteries" / "fastapi.md"


def test_the_example_of_the_page_is_the_real_result():
    text = PAGE.read_text(encoding="utf8")
    block = re.search(
        r"```python\n(from beanie.exceptions import RevisionConflictError\n.*?)```",
        text,
        re.S,
    )
    assert block
    code = block.group(1)
    shown = re.search(r"\n# (\{.*\})\n", code).group(1)
    scope: dict = {}
    exec(code.replace("describe(", "result = describe(", 1), scope)
    assert scope["result"] == eval(shown)


def test_the_three_keys_hint_none_and_code_none():
    plain = describe(BeanieError("x"))
    assert plain == {"message": "x", "hint": None, "code": None}
    assert (
        describe(DocumentNotFoundError("gone"))["code"] == "document_not_found"
    )
    assert describe(RevisionConflictError("c", hint="again")) == {
        "message": "c",
        "hint": "again",
        "code": "revision_conflict",
    }


def test_the_cause_is_never_in_the_dictionary():
    try:
        try:
            raise ValueError("secret value from the database")
        except ValueError as cause:
            raise BeanieError("failed") from cause
    except BeanieError as error:
        body = describe(error)
    assert "secret" not in repr(body)
    assert set(body) == {"message", "hint", "code"}


def test_error_handler_table_documents_all_registered_handlers():
    text = PAGE.read_text(encoding="utf8")
    section = re.search(
        r"## Errors of Beanie as answers\n(.*?)\n### ", text, re.S
    )
    assert section is not None
    body = section.group(1)
    table_lines = [line for line in body.splitlines() if line.startswith("|")]
    rows = [
        [cell.strip() for cell in line.strip("|").split("|")]
        for line in table_lines[2:]
    ]
    by_error = {row[0]: row for row in rows}
    expected = [
        ("RevisionConflictError", "409"),
        ("DocumentNotFoundError", "404"),
        ("AuthRefusedError", "status"),
        ("AuthServiceUnavailableError", "503"),
        ("BeanieError", "500"),
    ]
    for name, status_token in expected:
        matched = [row for key, row in by_error.items() if name in key]
        assert matched, f"{name} missing from error handler table"
        assert status_token in matched[0][1]
    unavailable_row = [
        row
        for key, row in by_error.items()
        if "AuthServiceUnavailableError" in key
    ][0]
    assert "Retry-After" in unavailable_row[2]
    after_table = body.split(table_lines[-1], 1)[1]
    assert "AuthServiceUnavailableError" in after_table


def test_fastapi_page_intro_lists_all_four_helpers():
    text = PAGE.read_text(encoding="utf8")
    intro = text.split("\n## ", 1)[0]
    assert "three" not in intro.lower()
    assert "four" in intro.lower()
    assert (
        "error handler" in intro.lower()
        or "add_beanie_error_handlers" in intro
    )


def test_fastapi_package_docstring_lists_all_four_helpers():
    doc = beanie.fastapi.__doc__ or ""
    assert "three" not in doc.lower()
    assert "lifespan" in doc.lower()
    assert "id" in doc.lower()
    assert "paging" in doc.lower() or "pagination" in doc.lower()
    assert "error handler" in doc.lower() or "add_beanie_error_handlers" in doc
