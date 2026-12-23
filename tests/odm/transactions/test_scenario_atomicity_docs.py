"""The code of docs/odm/atomicity.md.

Every ```python block is run in order, in one namespace, with top-level
`await`. The ```text block after a block is the output it must print. A block
whose first line is `# needs a replica set` runs only on a server that has
transactions (the CI job runs on a replica set).
"""

import ast
import contextlib
import io
import re
from collections.abc import AsyncIterator
from typing import Any

import pytest
from pymongo import AsyncMongoClient
from pymongo.asynchronous.database import AsyncDatabase

from tests.support.database import is_replica_set_reply, scratch_database
from tests.support.process import REPOSITORY

pytestmark = pytest.mark.scenario

PAGES = (
    REPOSITORY / "docs" / "odm" / "atomicity.md",
    REPOSITORY / "docs" / "odm" / "multi-doc-atomicity.md",
)
TEXTS = [(page, page.read_text(encoding="utf-8")) for page in PAGES]
BLOCK = re.compile(
    r"```python\n(?P<code>.*?)```\n(?:\n```text\n(?P<out>.*?)```\n)?", re.S
)
NEEDS_REPLICA_SET = "# needs a replica set"


@pytest.fixture
async def scratch_env() -> AsyncIterator[
    tuple[AsyncMongoClient[Any], AsyncDatabase[Any], bool]
]:
    """A throw-away database on the test server, dropped after the test."""
    async with scratch_database("atomicity") as scratch_db:
        client = scratch_db.client
        hello = await client.admin.command("hello")
        has_transactions = (
            is_replica_set_reply(hello) or hello.get("msg") == "isdbgrid"
        )
        yield client, scratch_db, has_transactions


def make_client_factory(
    client: AsyncMongoClient[Any], scratch_db: AsyncDatabase[Any]
) -> Any:
    """What the page calls `AsyncMongoClient(...)`: the test client, with the
    database `client.shop` replaced by a scratch database."""

    class PageClient:
        def __getattr__(self, name: str) -> Any:
            if name == "shop":
                return scratch_db
            return getattr(client, name)

    def factory(*args: Any, **kwargs: Any) -> PageClient:
        return PageClient()

    return factory


async def run_block(
    code: str, namespace: dict[str, Any], filename: str
) -> None:
    compiled = compile(
        code, filename, "exec", flags=ast.PyCF_ALLOW_TOP_LEVEL_AWAIT
    )
    result = eval(compiled, namespace)
    if result is not None:
        await result


def test_the_page_has_blocks_and_outputs() -> None:
    blocks = [m for _, text in TEXTS for m in BLOCK.finditer(text)]
    assert len(blocks) >= 28
    assert sum(1 for b in blocks if b["out"] is not None) >= 16


def test_the_page_is_plain_ascii_text() -> None:
    for page, text in TEXTS:
        assert text.isascii(), page


def test_the_page_is_listed_in_the_docs_config() -> None:
    config = (REPOSITORY / "zensical.toml").read_text(encoding="utf-8")
    assert "odm/atomicity.md" in config
    assert "odm/multi-doc-atomicity.md" in config


async def test_the_blocks_run_in_order_and_print_what_the_page_shows(
    scratch_env: tuple[AsyncMongoClient[Any], AsyncDatabase[Any], bool],
) -> None:
    client, scratch_db, has_transactions = scratch_env
    checked = 0
    ran = 0
    for page, text in TEXTS:
        namespace: dict[str, Any] = {"__builtins__": __builtins__}
        first = True
        for match in BLOCK.finditer(text):
            code = match["code"]
            if code.startswith(NEEDS_REPLICA_SET) and not has_transactions:
                continue
            if first:
                # Each page opens the client itself: redirect `client.shop` to
                # the throw-away database.
                code = code.replace(
                    "from pymongo import AsyncMongoClient, IndexModel",
                    "from pymongo import IndexModel",
                )
                namespace["AsyncMongoClient"] = make_client_factory(
                    client, scratch_db
                )
                first = False
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                await run_block(code, namespace, str(page))
            ran += 1
            if match["out"] is not None:
                assert out.getvalue().strip() == match["out"].strip(), code
                checked += 1
    assert ran >= 25
    assert checked >= 23
