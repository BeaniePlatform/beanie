"""BEANI-1869: the section "Hooks and several databases" of
docs/odm/multiple-databases.md. Its example runs as written on a real server
and every comment says where the row goes; the text says that a hook does not
inherit the database of the document and names `remembered_database()`.
Mutation: bring back the hidden swap for hooks and the example's first
comment is wrong, the test turns red."""

import re
import types
from uuid import uuid4

from pymongo import AsyncMongoClient

from beanie.database import Database
from tests.support.database import server_dsn
from tests.support.process import REPOSITORY

DOCS = REPOSITORY / "docs"
TITLE = "### Hooks and several databases"


def section() -> str:
    text = (DOCS / "odm" / "multiple-databases.md").read_text(encoding="utf-8")
    start = text.index(TITLE)
    end = text.find("\n##", start + 1)
    return text[start:end]


def test_the_section_says_what_a_hook_gets():
    text = section()
    assert "does **not** inherit that database" in text
    assert "remembered_database()" in text
    assert "runs where the code that called the write runs" in text
    # BEANI-2296: the document that was never saved has no database
    assert "`remembered_database()` is `None` for a document" in text
    assert "`Database(None)` raises `InitError`" in text


async def test_the_example_runs_and_the_comments_are_true():
    match = re.search(r"```python[^\n]*\n(.*?)```", section(), re.S)
    assert match is not None
    source = match.group(1)
    async with AsyncMongoClient(server_dsn()) as raw_client:
        main = raw_client[f"doc_1869_{uuid4().hex[:8]}_main"]
        customer_a = raw_client[f"doc_1869_{uuid4().hex[:8]}_a"]
        client = types.SimpleNamespace(main=main, customer_a=customer_a)
        # top-level `await` and `async with` of the page: the lines become the
        # body of an async function (the imports and the classes stay in it)
        body = "\n".join("    " + line for line in source.splitlines())
        scope: dict = {"client": client, "Database": Database}
        exec(f"async def example():\n{body}\n", scope)
        try:
            await scope["example"]()
            notes = {}
            for name, database in (("main", main), ("a", customer_a)):
                rows = await database["AuditLog"].find({}).to_list(None)
                notes[name] = sorted(row["note"] for row in rows)
        finally:
            await raw_client.drop_database(main.name)
            await raw_client.drop_database(customer_a.name)
    assert notes == {"main": ["caller Lindt"], "a": ["product Lindt"]}
