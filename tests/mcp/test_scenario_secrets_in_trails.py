"""Scenario of what the journal, the stderr audit and a tool error say about the values of a request."""

from __future__ import annotations

import json
from typing import Any

import pytest
from pymongo import IndexModel

from beanie import Document
from beanie._modes import Mode
from beanie.platform.access import RunMode
from beanie.platform.access._accounts import SERVICE_COLLECTION
from beanie.platform.access._audit import stderr_audit
from beanie.platform.access._journal import journal_collection
from beanie.platform.access._presets import preset
from beanie.platform.mcp import McpConfig
from tests.support.database import init_on, scratch_database
from tests.support.mcp import connected, serving

pytestmark = pytest.mark.scenario

SCHEME = "mongodb"
"""The scheme of a connection string, kept apart so no address is written out."""


class Account(Document):
    email: str

    class Settings:
        indexes = [IndexModel([("email", 1)], unique=True)]


async def _call(
    client: Any, tool: str, arguments: dict[str, Any]
) -> dict[str, Any]:
    result = await client.call_tool(tool, arguments)
    answer: dict[str, Any] = json.loads(result.content[0].text)
    return answer


def _set_email(email: str, *, of: str) -> dict[str, Any]:
    return {
        "way": "query",
        "step": "update",
        "collection": "Account",
        "filter": {"email": of},
        "update": {"$set": {"email": email}},
    }


async def test_mcp_62_the_journal_the_audit_and_the_error_text_never_carry_a_value_or_a_credential(
    capfd: pytest.CaptureFixture[str],
) -> None:
    config = McpConfig(mode=Mode.NO_DELETE, run=RunMode.SERVER)
    async with scratch_database("mcp_trail_secrets") as db:
        await init_on(db, Account)
        await db["Account"].insert_many(
            [{"email": "pii@secret.io"}, {"email": "other@x.io"}]
        )
        async with serving(db, config, stderr_audit(), models=[Account]) as (
            url,
            accounts,
        ):
            editor = preset("editor").role("editor")
            await accounts.create_role(editor)
            await accounts.create_user("ann", [editor.name])
            secret, _ = await accounts.create_token(
                "ann", "laptop", mode=Mode.NO_DELETE
            )
            async with connected(url, secret) as client:
                clash = await _call(
                    client,
                    "change",
                    _set_email("pii@secret.io", of="other@x.io"),
                )
                done = await _call(
                    client,
                    "change",
                    _set_email("new@secret.io", of="other@x.io"),
                )
                long_bad_argument = await _call(
                    client,
                    "describe",
                    {
                        "topic": f"{SCHEME}://user:pass@db-host/db "
                        + "word " * 200
                    },
                )

        # a duplicate key says the kind and the code of the refusal, no value
        assert clash == {
            "ok": False,
            "error": "the database refused the request "
            "(DuplicateKey, code 11000)",
            "hint": "Look at the log of the database for the details.",
        }
        assert done["ok"] is True
        assert done["affected"] == 1
        stored = {row["email"] async for row in db["Account"].find({})}
        assert stored == {"pii@secret.io", "new@secret.io"}

        # the journal holds the field names and a placeholder, never a value
        journal = [
            row
            async for row in db[journal_collection(SERVICE_COLLECTION)]
            .find({"security": False})
            .sort("at", 1)
        ]
        assert [(row["action"], row["status"]) for row in journal] == [
            ("update", "failed"),
            ("update", "done"),
        ]
        for row in journal:
            assert row["detail"]["update"] == {"$set": {"email": "..."}}
            assert row["detail"]["filter"] == {"email": "..."}
        assert journal[0]["error"] == "DuplicateKeyDriverError"
        journal_text = str(journal)

        # the audit on stderr is one JSON line per call, with the same shape
        events = [
            json.loads(line)
            for line in capfd.readouterr().err.splitlines()
            if line.startswith("{")
        ]
        updates = [e for e in events if e["operation"] == "update"]
        assert [e["ok"] for e in updates] == [False, True]
        assert updates[0]["error"].startswith(
            "the database refused the request (DuplicateKey, code 11000)"
        )
        assert updates[1]["detail"]["update"] == {"$set": {"email": "..."}}
        audit_text = json.dumps(events)

        for value in ("pii@secret.io", "new@secret.io", "other@x.io"):
            assert value not in journal_text
            assert value not in audit_text

        # a bad argument that holds a connection string is scrubbed and cut at 500
        assert long_bad_argument["ok"] is False
        error = long_bad_argument["error"]
        assert error.startswith("unknown topic '<redacted-uri> word word")
        assert len(error) == 500
        assert error.endswith("...")
        assert "user:pass" not in str(long_bad_argument)
        assert "user:pass" not in audit_text
