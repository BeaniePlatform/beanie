"""Shared non-model helpers for `tests/odm/bulk_writer/` tests: write command
recording (including MongoDB 8+ admin `bulkWrite`), empty `WriterResult`
assertions, and send-path selection (`client_bulk_write` vs `queues`)."""

from dataclasses import replace
from typing import Any

from pymongo import AsyncMongoClient, monitoring

from beanie import Document
from beanie._odm import binding
from beanie.bulk import WriterResult
from tests.support.database import require_server_version


class WriteCommandLog(monitoring.CommandListener):
    """Records outgoing MongoDB write commands including admin `bulkWrite`."""

    WRITE_COMMANDS = frozenset({"insert", "update", "delete", "bulkWrite"})

    def __init__(self) -> None:
        self.commands: list[tuple[str, dict[str, Any]]] = []

    def started(self, event: monitoring.CommandStartedEvent) -> None:
        if event.command_name in self.WRITE_COMMANDS:
            self.commands.append((event.command_name, dict(event.command)))

    def succeeded(self, event: monitoring.CommandSucceededEvent) -> None:
        pass

    def failed(self, event: monitoring.CommandFailedEvent) -> None:
        pass

    def clear(self) -> None:
        self.commands.clear()

    def named(self, name: str) -> list[dict[str, Any]]:
        return [cmd for command, cmd in self.commands if command == name]

    def collection_names(self) -> list[list[str]]:
        seen: list[list[str]] = []
        for command, cmd in self.commands:
            if command == "bulkWrite":
                seen.append(
                    [entry["ns"].split(".")[1] for entry in cmd["nsInfo"]]
                )
            else:
                seen.append([cmd[command]])
        return seen

    def kinds(self) -> list[str]:
        return [
            "one request"
            if command == "bulkWrite"
            else "a request for a collection"
            for command, _ in self.commands
        ]


def assert_empty_result(result: WriterResult) -> None:
    """Assert that a `WriterResult` represents an empty acknowledged commit."""
    assert isinstance(result, WriterResult)
    assert result.acknowledged is True
    assert result.inserted_count == 0
    assert result.matched_count == 0
    assert result.modified_count == 0
    assert result.deleted_count == 0
    assert result.upserted_count == 0
    assert result.upserted_ids == {}
    assert result.batches == []
    assert result.client_result is None
    assert result.by_collection == {}


async def configure_send_way(
    client: AsyncMongoClient[Any],
    way: str,
    *models: type[Document],
) -> None:
    """Select the MongoDB 8+ `client_bulk_write` path or force the 6/7
    per-collection `queues` path for `models`."""
    if way == "client_bulk_write":
        await require_server_version(client, (8, 0))
    else:
        binding.record_client_version(client, 7)
        for model in models:
            entry = binding.bound(model)
            if entry is not None:
                binding.restore(
                    model, replace(entry, database_major_version=7)
                )
