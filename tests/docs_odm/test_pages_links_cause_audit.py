"""BEANI-2222, 2225, 2226: three notes of the docs (rows 815, 820, 819).
The example of the link note runs on a real server and its comment is true;
the other notes are pinned by the sentences that carry the rule.
Mutation: remove a sentence (or change the comment of the example) and the
matching test turns red."""

import re

from beanie import Document
from beanie.database import Database, add_database
from beanie.fields import Link
from tests.support.database import init, unique_database_name
from tests.support.process import REPOSITORY

DOCS = REPOSITORY / "docs"


def page(*parts: str) -> str:
    return DOCS.joinpath(*parts).read_text(encoding="utf-8")


def section(text: str, title: str) -> str:
    start = text.index(title)
    end = text.find("\n##", start + 1)
    return text[start:] if end == -1 else text[start:end]


class Tag(Document):
    name: str

    class Settings:
        name = "docs_2222_tags"


class Note(Document):
    title: str
    tag: Link[Tag] | None = None

    class Settings:
        name = "docs_2222_notes"


def test_the_link_note_says_where_a_link_is_read_from():
    text = section(
        page("odm", "multiple-databases.md"),
        "### Links and several databases",
    )
    assert "read from the database of the document that holds it" in text
    assert "not from the database of the block" in text
    assert "It is not an error" in text
    assert "`Link.fetch_list()`" in text


async def test_the_link_example_runs_and_its_comment_is_true():
    text = section(
        page("odm", "multiple-databases.md"),
        "### Links and several databases",
    )
    source = re.search(r"```python\n(.*?)```", text, re.S).group(1)
    async with init(Note, Tag) as thrown:
        customer_a = thrown.database
        customer_b = thrown.client[unique_database_name("doc_b")]
        try:
            await add_database(customer_b, document_models=[Note, Tag])
            async with Database(customer_a):
                tag = Tag(name="from a")
                await tag.insert()
                await Note(title="Hello", tag=tag).insert()
            body = "\n".join("    " + line for line in source.splitlines())
            scope = {
                "Note": Note,
                "Database": Database,
                "customer_a": customer_a,
                "customer_b": customer_b,
                "seen": [],
            }
            exec(
                "async def example():\n"
                + body
                + "\n    seen.append(note.tag.name)\n",
                scope,
            )
            await scope["example"]()
        finally:
            await thrown.client.drop_database(customer_b.name)
    assert scope["seen"] == ["from a"]


def test_the_sensitive_page_keeps_the_cause_for_the_developer():
    text = section(
        page("odm", "sensitive.md"), "### The driver error in `__cause__`"
    )
    assert "never has a `Sensitive` value" in text
    assert "OperationFailure" in text
    assert "16755" in text
    assert "the cause is for the developer" in text
    assert "do not send the cause to a client" in text
    assert (
        "duplicate key error of a unique index on a `Sensitive` field" in text
    )
    assert "keeps the value in the cause" in text


def test_the_audit_notes_say_the_audit_holds_the_short_text():
    mcp_text = page("batteries", "mcp.md")
    assert "does not know which paths are `Sensitive`" not in mcp_text
    assert "names and shape, never" in mcp_text
    assert "never the text of the driver" in mcp_text
    assert "treat the place where the audit" in mcp_text.lower()

    admin_text = page("batteries", "admin-data.md")
    assert "does not know which paths are `Sensitive`" not in admin_text
    assert "never values" in admin_text
    assert "never document values or raw driver" in admin_text
