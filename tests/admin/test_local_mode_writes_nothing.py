"""The local run never writes to the database of the person, except to the
collections the person asks to change: no service collection, no index, no
collection of the panel, the assistant or the MCP server. A real driver
listener sees every command the panel sends, and the collections and indexes
of the database are compared before and after."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest
from fastapi.routing import APIRoute
from pymongo import monitoring
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from beanie.platform.access import RunMode
from beanie.platform.access._journal import journal_collection
from beanie.platform.admin import AdminConfig, NotebookMode
from beanie.platform.admin._security import csrf_token
from tests.support.admin import KEY, open_admin_client
from tests.support.database import init_on, scratch_database, server_dsn
from tests.support.indexes import index_names
from tests.support.mcp import LocalAssistant
from tests.support.servers import Request, http_server

pytestmark = pytest.mark.feature

DATA = "audit_notes"
# what changes the database: every other command only reads
WRITES = frozenset(
    {
        "insert",
        "update",
        "delete",
        "findAndModify",
        "bulkWrite",
        "create",
        "createIndexes",
        "drop",
        "dropIndexes",
        "dropDatabase",
        "collMod",
        "renameCollection",
        "createSearchIndexes",
        "updateSearchIndex",
        "dropSearchIndex",
    }
)
TOKEN = {"X-CSRF-Token": csrf_token(KEY)}


class AuditNote(Document):
    text: str

    class Settings:
        name = DATA
        use_state_management = True
        use_soft_delete = True


@dataclass
class Sent:
    command: str
    collection: str | None
    stages: list[str] = field(default_factory=list)


class CommandLog(monitoring.CommandListener):
    """Every command a client sent, with the collection it names."""

    def __init__(self) -> None:
        self.sent: list[Sent] = []

    def clear(self) -> None:
        self.sent.clear()

    def started(self, event: monitoring.CommandStartedEvent) -> None:
        target = event.command.get(event.command_name)
        pipeline = event.command.get("pipeline") or []
        self.sent.append(
            Sent(
                event.command_name,
                target if isinstance(target, str) else None,
                [next(iter(stage), "") for stage in pipeline],
            )
        )

    def succeeded(self, event: monitoring.CommandSucceededEvent) -> None:
        pass

    def failed(self, event: monitoring.CommandFailedEvent) -> None:
        pass

    def writes_outside(self, collection: str) -> list[str]:
        """The commands that change something that is not `collection`."""
        found = [
            f"{s.command} {s.collection}"
            for s in self.sent
            if s.command in WRITES and s.collection != collection
        ]
        found += [
            f"{s.command} {s.collection} with {stage}"
            for s in self.sent
            for stage in s.stages
            if stage in ("$out", "$merge")
        ]
        return found


@dataclass
class Audit:
    database: AsyncDatabase[Any]
    log: CommandLog
    ids: list[Any]
    names: list[str]
    indexes: list[str]

    async def assert_untouched(self, *, read: bool = True) -> None:
        """Nothing was made or written outside the collection of the data
        (`read`: and the run did read it, so the log is not empty by chance)."""
        if read:
            assert any(
                s.command in ("find", "aggregate") for s in self.log.sent
            )
        assert self.log.writes_outside(DATA) == []
        assert sorted(await self.database.list_collection_names()) == (
            self.names
        )
        assert await index_names(self.database[DATA]) == self.indexes


@pytest.fixture
async def audit() -> AsyncIterator[Audit]:
    log = CommandLog()
    async with scratch_database("audit", listeners=[log]) as database:
        await init_on(database, AuditNote)
        done = await database[DATA].insert_many(
            [{"text": "one"}, {"text": "two"}, {"text": "three"}]
        )
        found = Audit(
            database,
            log,
            done.inserted_ids,
            sorted(await database.list_collection_names()),
            await index_names(database[DATA]),
        )
        log.clear()
        yield found


def _fill(path: str, audit: Audit) -> str:
    return path.format(
        collection=DATA,
        doc_id=str(audit.ids[0]),
        notebook_id="x",
        cell_id="x",
    )


async def test_every_page_of_the_local_panel_only_reads(
    audit: Audit, tmp_path: Path
) -> None:
    config = AdminConfig(key=KEY, notebook=NotebookMode.LOCAL)
    async with open_admin_client(
        audit.database, config, models=[AuditNote]
    ) as client:
        pages = [
            route.path
            for route in client.app.routes
            if isinstance(route, APIRoute) and "GET" in (route.methods or ())
        ]
        assert len(pages) > 20
        for path in pages:
            answer = await client.get(_fill(path, audit))
            assert answer.status_code < 500, path
    await audit.assert_untouched()


async def test_the_assistant_of_the_local_panel_writes_nothing(
    audit: Audit, monkeypatch: Any
) -> None:
    def answer(request: Request) -> tuple[int, Any]:
        return 200, {
            "id": "chatcmpl-test",
            "object": "chat.completion",
            "created": 1700000000,
            "model": "m",
            "choices": [
                {
                    "index": 0,
                    "message": {"role": "assistant", "content": "an answer"},
                    "finish_reason": "stop",
                }
            ],
            "usage": {
                "prompt_tokens": 1,
                "completion_tokens": 1,
                "total_tokens": 2,
            },
        }

    async with http_server(answer) as base_url:
        monkeypatch.setenv("OLLAMA_BASE_URL", f"{base_url}/v1")
        async with open_admin_client(
            audit.database, AdminConfig(key=KEY), models=[AuditNote]
        ) as client:
            for path, form in (
                ("/assistant/ask", {"text": "how many notes?"}),
                ("/assistant/new", {}),
                ("/assistant/mode", {"mode": "write"}),
                ("/assistant/ask", {"text": "and now?"}),
                ("/keys/add", {"provider": "openai", "key": "sk-" + "a" * 30}),
                ("/assistant/clear", {}),
            ):
                done = await client.post(path, data=form, headers=TOKEN)
                assert done.status_code < 500, path
            await client.get("/assistant/panel")
    await audit.assert_untouched(read=False)


async def test_saved_queries_and_notebooks_of_the_local_panel_write_nothing(
    audit: Audit,
) -> None:
    config = AdminConfig(key=KEY, notebook=NotebookMode.LOCAL)
    async with open_admin_client(
        audit.database, config, models=[AuditNote]
    ) as client:
        saved = await client.post(
            "/query/save",
            data={"q": json.dumps({"collection": DATA}), "name": "mine"},
            headers=TOKEN,
        )
        assert saved.status_code < 500
        listed = await client.get(f"/c/{DATA}/query")
        assert "mine" in listed.text
        assert (await client.get(f"/c/{DATA}")).status_code == 200
        created = await client.post("/notebook", headers=TOKEN)
        assert created.status_code < 500
    await audit.assert_untouched()


async def test_the_local_mcp_server_only_reads(audit: Audit) -> None:
    local = LocalAssistant(
        audit.database, f"{DATA}:view,query", models=[AuditNote]
    )
    await local.call("describe", {})
    found = await local.call(
        "query", {"collection": DATA, "pipeline": [{"$match": {}}]}
    )
    assert found["ok"] is True
    assert found["count"] == 3
    await local.call("saved", {})
    await audit.assert_untouched()


async def test_an_edit_of_the_local_panel_without_the_edit_log_writes_only_the_data(
    audit: Audit,
) -> None:
    config = AdminConfig(key=KEY, history=False)
    async with open_admin_client(
        audit.database, config, models=[AuditNote]
    ) as client:
        done = await client.post(
            f"/c/{DATA}/inline",
            json={
                "documents": [
                    {
                        "id": str(audit.ids[0]),
                        "fields": [{"name": "text", "old": "one", "new": "1"}],
                    }
                ]
            },
            headers=TOKEN,
        )
        assert done.json()["results"][0]["status"] == "saved"
        gone = await client.post(
            f"/c/{DATA}/d/{audit.ids[1]}/delete",
            data={"confirm": "yes"},
            headers=TOKEN,
        )
        assert gone.status_code < 500
    row = await audit.database[DATA].find_one({"_id": audit.ids[0]})
    assert row is not None
    assert row["text"] == "1"
    await audit.assert_untouched()


async def test_the_local_mcp_runtime_starts_and_answers_without_writing(
    audit: Audit,
) -> None:
    from beanie.platform.mcp import McpConfig, open_session

    config = McpConfig(run=RunMode.LOCAL)
    async with open_session(
        server_dsn(), audit.database.name, config, models=[AuditNote]
    ) as session:
        found = await session.local_toolbox().call(
            "query", {"collection": DATA, "pipeline": [{"$match": {}}]}
        )
    assert found["count"] == 3
    # the session has its own client: look at the database itself
    assert sorted(await audit.database.list_collection_names()) == audit.names
    assert await index_names(audit.database[DATA]) == audit.indexes


async def test_the_log_sees_a_write_to_a_service_collection(
    audit: Audit,
) -> None:
    await audit.database[journal_collection("_beanie_admin")].insert_one(
        {"security": False}
    )
    assert audit.log.writes_outside(DATA) == [
        f"insert {journal_collection('_beanie_admin')}"
    ]


async def _edit_delete_restore(client: Any, audit: Audit) -> None:
    done = await client.post(
        f"/c/{DATA}/inline",
        json={
            "documents": [
                {
                    "id": str(audit.ids[0]),
                    "fields": [{"name": "text", "old": "one", "new": "1"}],
                }
            ]
        },
        headers=TOKEN,
    )
    assert done.json()["results"][0]["status"] == "saved"
    gone = await client.post(
        f"/c/{DATA}/d/{audit.ids[1]}/delete",
        data={"confirm": "yes"},
        headers=TOKEN,
    )
    assert gone.status_code < 500
    back = await client.post(
        f"/c/{DATA}/d/{audit.ids[1]}/restore", headers=TOKEN
    )
    assert back.status_code < 500


async def test_an_edit_delete_and_restore_of_the_local_panel_make_no_collection(
    audit: Audit,
) -> None:
    async with open_admin_client(
        audit.database, AdminConfig(key=KEY), models=[AuditNote]
    ) as client:
        await _edit_delete_restore(client, audit)
        history = await client.get(f"/c/{DATA}/d/{audit.ids[0]}?view=history")
        security = await client.get("/admin/security")
    assert history.status_code == 200
    assert security.status_code < 500
    row = await audit.database[DATA].find_one({"_id": audit.ids[1]})
    assert row is not None
    assert row["_deleted_at"] is None
    await audit.assert_untouched()


async def test_the_history_tab_of_the_local_panel_lists_the_edit_from_memory(
    audit: Audit,
) -> None:
    async with open_admin_client(
        audit.database, AdminConfig(key=KEY), models=[AuditNote]
    ) as client:
        await _edit_delete_restore(client, audit)
        page = await client.get(f"/c/{DATA}/d/{audit.ids[0]}?view=history")
    assert page.status_code == 200
    assert "text" in page.text
    assert "cannot be written" not in page.text
    await audit.assert_untouched()


async def test_the_assistant_of_the_local_panel_may_write_with_the_log_in_memory(
    audit: Audit,
) -> None:
    async with open_admin_client(
        audit.database, AdminConfig(key=KEY), models=[AuditNote]
    ) as client:
        await client.post(
            "/assistant/mode", data={"mode": "write"}, headers=TOKEN
        )
        panel = await client.get("/assistant/panel")
    assert "The edit log is off" not in panel.text
    await audit.assert_untouched(read=False)


async def test_a_write_of_the_local_mcp_server_makes_no_collection(
    audit: Audit,
) -> None:
    local = LocalAssistant(
        audit.database,
        f"{DATA}:view,query,insert,update,delete",
        models=[AuditNote],
    )
    made = await local.call(
        "change",
        {
            "way": "object",
            "step": "insert",
            "collection": DATA,
            "documents": [{"text": "four"}],
        },
    )
    assert made["ok"] is True, made
    await audit.assert_untouched(read=False)
