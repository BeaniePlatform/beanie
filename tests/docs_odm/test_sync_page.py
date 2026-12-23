"""BEANI-423: the sync page. Its `python sync` blocks are run in order, in one
namespace, in a thread (the bridge refuses to run inside an event loop), and
the page is listed in the docs config."""

import re
import threading

import pytest
from pymongo import MongoClient

from tests.support.database import server_dsn, unique_database_name
from tests.support.process import REPOSITORY

ROOT = REPOSITORY
PAGE = ROOT / "docs" / "odm" / "sync.md"
TEXT = PAGE.read_text(encoding="utf8")
BLOCKS = re.findall(r"^```python sync\n(.*?)^```", TEXT, re.M | re.S)


def test_the_page_is_listed_in_the_docs_config():
    config = (ROOT / "zensical.toml").read_text(encoding="utf8")
    assert "odm/sync.md" in config


def test_the_page_says_bunnet_is_not_the_way():
    assert "Bunnet" in TEXT
    assert "not developed any more" in TEXT


def test_the_blocks_run_and_print_what_the_page_shows(capfd):
    assert len(BLOCKS) == 3
    dsn = server_dsn()
    code = re.sub(
        r'AsyncMongoClient\("[^"]*"\)',
        lambda _: f"AsyncMongoClient({dsn!r})",
        "\n".join(BLOCKS),
    )
    name = unique_database_name("doc_sync")
    code = code.replace("client.shop", f"client['{name}']")
    failure: list[BaseException] = []

    def work():
        try:
            exec(compile(code, "sync.md", "exec"), {"__name__": "sync_page"})
        except BaseException as error:
            failure.append(error)

    thread = threading.Thread(target=work)
    thread.start()
    thread.join(60)
    with MongoClient(dsn) as plain:
        plain.drop_database(name)
    if failure:
        pytest.fail(repr(failure[0]))
    assert capfd.readouterr().out.strip().splitlines()[-1].isdigit()
