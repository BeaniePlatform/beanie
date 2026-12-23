"""docs/odm/errors.md: the fields and the table of the driver errors say what
the code does (BEANI-1874)."""

import re

import pytest

import beanie.exceptions as exceptions
from beanie.exceptions import BeanieError
from tests.docs_odm.driver_classes import DRIVER_CLASSES
from tests.support.database import init
from tests.support.process import REPOSITORY

PAGE = REPOSITORY / "docs" / "odm" / "errors.md"


def driver_table() -> str:
    text = PAGE.read_text(encoding="utf8")
    start = text.index("| The driver raises |")
    return text[start : text.index("\n\n", start)]


@pytest.mark.parametrize("cls", DRIVER_CLASSES, ids=lambda cls: cls.__name__)
def test_every_public_driver_class_is_in_the_table_of_the_page(cls):
    name = cls.__name__
    table = driver_table()
    assert re.search(rf"`(?:bson\.errors\.)?{name}`", table), name


def test_the_example_of_the_fields_gives_what_the_page_says():
    error = BeanieError(
        "the collection is not ready",
        hint="Call init_beanie first.",
        code="collection_not_initialized",
    )
    assert (error.message, error.beanie_hint, error.beanie_code) == (
        "the collection is not ready",
        "Call init_beanie first.",
        "collection_not_initialized",
    )


@pytest.mark.parametrize(
    "driver_name,beanie_name",
    [
        ("AutoReconnect", "AutoReconnectDriverError"),
        ("NotPrimaryError", "NotPrimaryDriverError"),
        ("WaitQueueTimeoutError", "WaitQueueTimeoutDriverError"),
    ],
)
def test_the_page_lists_the_three_connection_classes_with_their_own_row(
    driver_name, beanie_name
):
    """BEANI-1943: each has a class of its own, not the group's. The table
    names the driver class and, in the same row, the class of Beanie."""
    rows = [
        line
        for line in driver_table().splitlines()
        if line.startswith(f"| `{driver_name}` ")
    ]
    assert rows, driver_name
    assert all(f"`{beanie_name}`" in row for row in rows), rows


def test_the_page_says_that_init_beanie_wraps_driver_errors_too():
    text = PAGE.read_text(encoding="utf8")
    start = text.index("### Errors of the driver")
    section = text[start : text.index("\n## ", start)]
    assert "`init_beanie`" in section


def test_the_page_says_how_a_wrapper_is_named():
    """BEANI-1949: the name is the one of the driver class without its ending
    and `DriverError`; the page gives the rule with an example."""
    text = PAGE.read_text(encoding="utf8")
    start = text.index("### Errors of the driver")
    section = text[start : text.index("\n## ", start)]
    assert "`DuplicateKeyDriverError`" in section
    assert "`DuplicateKeyError`" in section


def access_section() -> str:
    text = PAGE.read_text(encoding="utf8")
    start = text.index("## AccessError")
    return text[start : text.index("\n## ", start)]


def mcp_sentence() -> str:
    return next(
        line
        for line in access_section().splitlines()
        if line.startswith("The MCP server shows a client the text")
    )


def test_the_table_of_the_access_errors_gives_the_real_base_of_each():
    """BEANI-1872: one row for each class that left AccessError (and the row of
    PanelRefusalError that BEANI-863 added to the table), and the base of the
    row is the one base of the class."""
    rows = {}
    for line in access_section().splitlines():
        found = re.match(r"\| `(\w+)` \| `(\w+)` \|", line)
        if found:
            rows[found.group(1)] = found.group(2)
    assert set(rows) == {
        "JournalError",
        "ProviderKeyError",
        "ToolError",
        "ToolArgumentError",
        "MalformedQueryError",
        "QueryStoreUnavailableError",
        "PanelRefusalError",
    }
    for name, base in rows.items():
        assert getattr(exceptions, name).__bases__ == (
            getattr(exceptions, base),
        ), name


def test_the_page_names_the_classes_that_the_mcp_server_shows():
    sentence = mcp_sentence()
    for name in (
        "AccessError",
        "QueryError",
        "ToolArgumentError",
        "ToolError",
    ):
        assert f"`{name}`" in sentence, name


def test_the_page_says_that_a_failed_database_shows_its_short_text():
    sentence = mcp_sentence()
    assert "`database_failed`" in sentence
    assert "short fixed text" in sentence


def test_the_example_of_the_access_errors_separates_a_refusal_from_a_log():
    block = re.search(
        r"```python\n(.*?)```", access_section(), flags=re.DOTALL
    )
    assert block is not None
    namespace: dict[str, object] = {}
    exec(block.group(1), namespace)
    what_happened = namespace["what_happened"]
    assert callable(what_happened)
    assert what_happened(exceptions.PolicyError("no")) == (
        "refused by the policy, the mode or the privileges"
    )
    assert what_happened(exceptions.JournalError("down")) == (
        "nothing was changed: the edit log is not writable"
    )


def driver_section() -> str:
    text = PAGE.read_text(encoding="utf8")
    start = text.index("### Errors of the driver")
    return text[start : text.index("\n## ", start)]


def test_the_page_says_that_the_text_of_a_wrapped_error_is_short_and_fixed():
    """BEANI-601, decision 584 A: the text of the driver, which can hold the
    value of a key, is only in the cause."""
    section = driver_section()
    assert "`duplicate key (code 11000)`" in section
    assert "`str(error.__cause__)`" in section
    assert "`error.args`" in section


def test_the_migration_page_says_that_the_text_of_the_wrapper_is_short():
    page = REPOSITORY / "docs" / "project"
    row = next(
        line
        for line in (page / "migrating-from-2x.md")
        .read_text(encoding="utf8")
        .splitlines()
        if line.startswith("| a pymongo error as it came")
    )
    assert "with the same message" not in row
    assert "`str(e.__cause__)`" in row


def test_the_page_names_the_wrapper_of_an_int_over_64_bits_in_the_table():
    """BEANI-522: the built-in OverflowError has its own row."""
    rows = [
        line
        for line in driver_table().splitlines()
        if "`OverflowError`" in line and "`OverflowDriverError`" in line
    ]
    assert len(rows) == 1


async def test_the_example_of_the_big_int_runs_as_the_page_shows_it(capsys):
    """The block of the page is run as written: it prints the code of the
    error that the write of 2**70 raises."""
    from beanie import Document
    from beanie.exceptions import ExternalError

    text = PAGE.read_text(encoding="utf8")
    start = text.index("await Counter(big=2**70).insert()")
    begin = text.rindex("```python", 0, start)
    block = text[begin + len("```python") : text.index("```", start)]
    lines = block.strip("\n").splitlines()
    source = "async def example():\n" + "\n".join(f"    {x}" for x in lines)

    class Counter(Document):
        big: int = 1

        class Settings:
            name = "errors_page_counter"

    namespace = {"Counter": Counter, "ExternalError": ExternalError}
    async with init(Counter):
        exec(source, namespace)
        await namespace["example"]()
    assert capsys.readouterr().out.strip() == "integer_overflow"


def test_the_page_says_where_an_error_of_init_happened():
    text = " ".join(PAGE.read_text(encoding="utf8").split())
    assert (
        "the errors that `init_beanie()` raises (`database` when the call "
        "names one, the database you pass or the one in the connection "
        "string; `collection` once the class is bound to its collection)"
    ) in text


# -- the cause of an error (BEANI-2135) ---------------------------------------


def test_the_page_names_the_place_that_cuts_the_cause():
    text = PAGE.read_text(encoding="utf8")
    section = text[text.index("## The cause of an error") :]
    section = section[: section.index("\n## ", 5)]
    assert "parse_login" in section
    assert "beanie/notebook/_container/login.py" in section


def test_the_place_is_the_one_that_says_so_in_the_code():
    """The page names the places; the code says `from None` on purpose in
    exactly this one, with the decision in a comment."""
    root = REPOSITORY / "beanie"
    marked = sorted(
        str(path.relative_to(root))
        for path in root.rglob("*.py")
        if "`from None` on purpose" in path.read_text(encoding="utf8")
    )
    assert marked == ["notebook/_container/login.py"]


def test_the_example_of_the_connection_string_gives_what_the_page_says():
    from beanie.notebook._container.login import parse_login

    with pytest.raises(Exception) as caught:
        parse_login("mongodb" + "://ann:s3cret@db.example.com:notaport/")
    error = caught.value
    text = str(error)
    assert text.startswith(
        "the connection string of the notebook login cannot be read: "
        "Port contains non-digit characters."
    )
    assert "s3cret" not in text
    assert error.__cause__ is None
    assert error.__suppress_context__ is True


def test_the_page_documents_bulk_write_and_duplicate_key_as_importable():
    section = driver_section()
    export_paragraphs = [
        paragraph
        for paragraph in section.split("\n\n")
        if "`BulkWriteDriverError`" in paragraph
        and "`DuplicateKeyDriverError`" in paragraph
        and "beanie.exceptions" in paragraph
    ]
    assert export_paragraphs, (
        "Expected a paragraph or import block in 'Errors of the driver' "
        "showing both BulkWriteDriverError and DuplicateKeyDriverError are "
        "importable from beanie.exceptions."
    )


def test_the_page_says_clear_cache_raises_cache_backend_error_for_server_caches():
    text = PAGE.read_text(encoding="utf8")
    row = next(
        line
        for line in text.splitlines()
        if line.startswith("| `CacheBackendError` |")
    )
    assert "do not raise them" not in row
    assert "backend of your own" not in row
    assert "`clear_cache()`" in row
    assert any(
        word in row.lower() for word in ("every", "all", "any", "redis")
    )
