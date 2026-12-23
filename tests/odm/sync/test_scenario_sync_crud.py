"""End-to-end sync CRUD scenario using beanie.sync against real MongoDB."""

from typing import Any

import pytest
from pymongo import AsyncMongoClient
from pymongo.errors import DuplicateKeyError

from beanie import Document
from beanie.sync import run, run_all, stop
from tests.support.database import init_on, server_dsn, unique_database_name

pytestmark = pytest.mark.scenario


class Note(Document):
    title: str
    body: str


async def _connect(db_name: str) -> AsyncMongoClient[Any]:
    client: AsyncMongoClient[Any] = AsyncMongoClient(server_dsn())
    await init_on(client[db_name], Note)
    return client


def test_sync_crud_run_all_close_stop_and_restart():
    db_name = unique_database_name("sync_crud")
    client: AsyncMongoClient[Any] | None = None
    try:
        client = run(_connect(db_name))

        first = run(Note(title="alpha", body="first note").insert())
        second = run(Note(title="beta", body="second note").insert())
        assert first.id is not None
        assert second.id is not None
        assert run(Note.find().count()) == 2

        found_alpha, ordered_notes, total = run_all(
            Note.find_one(Note.title == "alpha"),
            Note.find().sort("+title").to_list(),
            Note.find().count(),
        )
        assert found_alpha is not None
        assert found_alpha.body == "first note"
        assert [note.title for note in ordered_notes] == ["alpha", "beta"]
        assert total == 2

        found_alpha.body = "updated note"
        run(found_alpha.save())
        run(second.delete())
        assert run(Note.find().count()) == 1

        run(client.close())
        client = None
        stop()

        client = run(_connect(db_name))
        reloaded = run(Note.find_one(Note.title == "alpha"))
        assert reloaded is not None
        assert reloaded.body == "updated note"

        run(Note(title="gamma", body="after restart").insert())
        assert run(Note.find().count()) == 2
    finally:
        if client is None:
            client = run(_connect(db_name))
        try:
            run(client.drop_database(db_name))
        finally:
            run(client.close())
            stop()


def test_sync_database_error_propagates_and_bridge_recovers():
    db_name = unique_database_name("sync_err")
    client: AsyncMongoClient[Any] | None = None
    try:
        client = run(_connect(db_name))
        original = run(Note(title="unique", body="first").insert())

        with pytest.raises(DuplicateKeyError):
            run(Note(id=original.id, title="dup", body="second").insert())

        assert run(Note.find().count()) == 1
        found = run(Note.get(original.id))
        assert found is not None
        assert found.title == "unique"
    finally:
        if client is not None:
            try:
                run(client.drop_database(db_name))
            finally:
                run(client.close())
                stop()
