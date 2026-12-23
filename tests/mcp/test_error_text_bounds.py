"""Feature tests for bounded and scrubbed MCP tool, resource, and prompt errors."""

from __future__ import annotations

import time
from collections.abc import AsyncIterator
from typing import Any

import pytest
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from beanie._modes import Mode
from beanie._odm.utils.error_text import MAX_PUBLIC_ERROR_LENGTH
from beanie.platform.access._policy import Policy
from beanie.platform.access._service import DataService
from beanie.platform.mcp._toolbox import Toolbox
from tests.support.database import init_on, scratch_database

pytestmark = pytest.mark.feature


def _uri(scheme: str, rest: str) -> str:
    return f"{scheme}://{rest}"


mcp = pytest.importorskip("mcp")
server_module = pytest.importorskip("beanie.platform.mcp._server")
exceptions = pytest.importorskip("mcp.shared.exceptions")


class Order(Document):
    plan: str
    amount: int

    class Settings:
        name = "orders"


@pytest.fixture
async def shop() -> AsyncIterator[AsyncDatabase[Any]]:
    async with scratch_database("mcp_err_bounds") as db:
        await init_on(db, Order, skip_indexes=True)
        await db["orders"].insert_one({"plan": "pro", "amount": 10})
        yield db


def _make(db: AsyncDatabase[Any]) -> tuple[Toolbox, Any]:
    toolbox = Toolbox(
        DataService(db, Policy(mode=Mode.READ_ONLY), models={"orders": Order})
    )
    return toolbox, server_module.build_server(toolbox, name="t", version="1")


async def test_describe_huge_topic_and_collection_return_bounded_errors_quickly(
    shop: AsyncDatabase[Any],
) -> None:
    toolbox, _ = _make(shop)

    start = time.perf_counter()
    topic_answer = await toolbox.call("describe", {"topic": "a" * 50_000})
    topic_elapsed = time.perf_counter() - start
    assert topic_elapsed < 0.5, (
        f"describe huge topic took {topic_elapsed:.3f}s"
    )
    assert topic_answer["ok"] is False
    assert "unknown topic" in topic_answer["error"]
    assert len(topic_answer["error"]) <= MAX_PUBLIC_ERROR_LENGTH
    assert topic_answer["error"].endswith("...")
    assert topic_answer["hint"] is not None
    assert "Topics:" in topic_answer["hint"]
    assert len(topic_answer["hint"]) <= MAX_PUBLIC_ERROR_LENGTH

    start = time.perf_counter()
    col_answer = await toolbox.call(
        "describe", {"topic": "collection", "collection": "b" * 50_000}
    )
    col_elapsed = time.perf_counter() - start
    assert col_elapsed < 0.5, (
        f"describe huge collection took {col_elapsed:.3f}s"
    )
    assert col_answer["ok"] is False
    assert "there is no collection" in col_answer["error"]
    assert len(col_answer["error"]) <= MAX_PUBLIC_ERROR_LENGTH
    assert col_answer["error"].endswith("...")
    assert col_answer["hint"] is not None
    assert "Collections:" in col_answer["hint"]
    assert len(col_answer["hint"]) <= MAX_PUBLIC_ERROR_LENGTH


async def test_unknown_tool_name_is_bounded_and_scrubbed(
    shop: AsyncDatabase[Any],
) -> None:
    toolbox, _ = _make(shop)

    start = time.perf_counter()
    huge = await toolbox.call("t" * 50_000, {})
    elapsed = time.perf_counter() - start
    assert elapsed < 0.5, f"unknown huge tool took {elapsed:.3f}s"
    assert huge["ok"] is False
    assert "there is no tool" in huge["error"]
    assert len(huge["error"]) <= MAX_PUBLIC_ERROR_LENGTH
    assert huge["error"].endswith("...")
    assert huge["hint"] is not None
    assert "Tools:" in huge["hint"]
    assert len(huge["hint"]) <= MAX_PUBLIC_ERROR_LENGTH

    secret_uri = _uri("mongodb", "admin:hunter2@db.internal/shop")
    leaked = await toolbox.call(secret_uri, {})
    assert leaked["ok"] is False
    assert "there is no tool" in leaked["error"]
    assert "hunter2" not in leaked["error"]
    assert "db.internal" not in leaked["error"]
    assert "<redacted-uri>" in leaked["error"]
    assert leaked["hint"] is not None
    assert "Tools:" in leaked["hint"]
    assert len(leaked["hint"]) <= MAX_PUBLIC_ERROR_LENGTH

    long_with_secret = f"bad {secret_uri} " + ("a" * 1_000)
    long_leaked = await toolbox.call(long_with_secret, {})
    assert long_leaked["ok"] is False
    assert "there is no tool" in long_leaked["error"]
    assert len(long_leaked["error"]) <= MAX_PUBLIC_ERROR_LENGTH
    assert long_leaked["error"].endswith("...")
    assert "hunter2" not in long_leaked["error"]
    assert "<redacted-uri>" in long_leaked["error"]


async def test_unknown_argument_name_is_bounded_and_scrubbed(
    shop: AsyncDatabase[Any],
) -> None:
    toolbox, _ = _make(shop)

    start = time.perf_counter()
    huge = await toolbox.call("describe", {"x" * 50_000: "value"})
    elapsed = time.perf_counter() - start
    assert elapsed < 0.5, f"unknown huge arg took {elapsed:.3f}s"
    assert huge["ok"] is False
    assert "has no argument" in huge["error"]
    assert len(huge["error"]) <= MAX_PUBLIC_ERROR_LENGTH
    assert huge["error"].endswith("...")
    assert huge["hint"] is not None
    assert "Arguments:" in huge["hint"]
    assert len(huge["hint"]) <= MAX_PUBLIC_ERROR_LENGTH

    secret_uri = _uri("mongodb", "admin:hunter2@db.internal/shop")
    leaked = await toolbox.call("describe", {secret_uri: "value"})
    assert leaked["ok"] is False
    assert "has no argument" in leaked["error"]
    assert "hunter2" not in leaked["error"]
    assert "db.internal" not in leaked["error"]
    assert "<redacted-uri>" in leaked["error"]
    assert leaked["hint"] is not None
    assert "Arguments:" in leaked["hint"]
    assert len(leaked["hint"]) <= MAX_PUBLIC_ERROR_LENGTH

    long_key_arg = "bad sk-1234567890abcdef1234567890 " + ("b" * 1_000)
    key_leaked = await toolbox.call("describe", {long_key_arg: "value"})
    assert key_leaked["ok"] is False
    assert "has no argument" in key_leaked["error"]
    assert len(key_leaked["error"]) <= MAX_PUBLIC_ERROR_LENGTH
    assert key_leaked["error"].endswith("...")
    assert "sk-" not in key_leaked["error"]
    assert "[key]" in key_leaked["error"]


async def test_catalog_resource_errors_are_bounded_and_scrubbed(
    shop: AsyncDatabase[Any],
) -> None:
    _, server = _make(shop)
    async with mcp.Client(server) as client:
        start = time.perf_counter()
        with pytest.raises(exceptions.MCPError) as huge_err:
            await client.read_resource("beanie://nope/" + "x" * 50_000)
        elapsed = time.perf_counter() - start
        assert elapsed < 0.5, f"huge resource read took {elapsed:.3f}s"
        huge_msg = huge_err.value.error.message
        assert "unknown resource" in huge_msg
        assert len(huge_msg) <= MAX_PUBLIC_ERROR_LENGTH
        assert huge_msg.endswith("...")

        secret_uri = _uri("mongodb", "admin:hunter2@db.internal/shop")
        with pytest.raises(exceptions.MCPError) as secret_err:
            await client.read_resource(secret_uri)
        secret_msg = secret_err.value.error.message
        assert "unknown resource" in secret_msg
        assert "resources start with beanie://" in secret_msg
        assert "hunter2" not in secret_msg
        assert "db.internal" not in secret_msg
        assert "<redacted-uri>" in secret_msg

        start = time.perf_counter()
        with pytest.raises(exceptions.MCPError) as col_err:
            await client.read_resource("beanie://collection/" + "x" * 50_000)
        col_elapsed = time.perf_counter() - start
        assert col_elapsed < 0.5, (
            f"huge collection resource took {col_elapsed:.3f}s"
        )
        col_msg = col_err.value.error.message
        assert "there is no collection" in col_msg
        assert len(col_msg) <= MAX_PUBLIC_ERROR_LENGTH
        assert col_msg.endswith("...")


async def test_catalog_prompt_errors_are_bounded_scrubbed_and_keep_hint(
    shop: AsyncDatabase[Any],
) -> None:
    _, server = _make(shop)
    async with mcp.Client(server) as client:
        start = time.perf_counter()
        with pytest.raises(exceptions.MCPError) as huge_err:
            await client.get_prompt("p" * 50_000, {})
        elapsed = time.perf_counter() - start
        assert elapsed < 0.5, f"huge prompt name took {elapsed:.3f}s"
        huge_msg = huge_err.value.error.message
        assert "no prompt" in huge_msg
        assert len(huge_msg) <= MAX_PUBLIC_ERROR_LENGTH
        assert huge_msg.endswith("...")

        secret_uri = _uri("mongodb", "admin:hunter2@db.internal/shop")
        with pytest.raises(exceptions.MCPError) as secret_err:
            await client.get_prompt(secret_uri, {})
        secret_msg = secret_err.value.error.message
        assert "no prompt" in secret_msg
        assert "prompts:" in secret_msg
        assert "hunter2" not in secret_msg
        assert "db.internal" not in secret_msg
        assert "<redacted-uri>" in secret_msg

        with pytest.raises(exceptions.MCPError) as field_err:
            await client.get_prompt(
                "top_values", {"collection": "orders", "field": "$plan"}
            )
        field_msg = field_err.value.error.message
        assert "without a leading $" in field_msg
        assert "without the $" in field_msg

        with pytest.raises(exceptions.MCPError) as int_err:
            await client.get_prompt(
                "top_values",
                {
                    "collection": "orders",
                    "field": "plan",
                    "n": secret_uri,
                },
            )
        int_msg = int_err.value.error.message
        assert "must be a whole number" in int_msg
        assert "hunter2" not in int_msg
        assert "db.internal" not in int_msg
        assert "<redacted-uri>" in int_msg
        assert len(int_msg) <= MAX_PUBLIC_ERROR_LENGTH

        start = time.perf_counter()
        with pytest.raises(exceptions.MCPError) as huge_int_err:
            await client.get_prompt(
                "top_values",
                {
                    "collection": "orders",
                    "field": "plan",
                    "n": "x" * 50_000,
                },
            )
        huge_int_elapsed = time.perf_counter() - start
        assert huge_int_elapsed < 0.5
        huge_int_msg = huge_int_err.value.error.message
        assert "must be a whole number" in huge_int_msg
        assert len(huge_int_msg) <= MAX_PUBLIC_ERROR_LENGTH
        assert huge_int_msg.endswith("...")

        with pytest.raises(exceptions.MCPError) as bad_arg_secret_err:
            await client.get_prompt(
                "top_values",
                {
                    "collection": "orders",
                    "field": "plan",
                    secret_uri: "x",
                },
            )
        bad_arg_secret_msg = bad_arg_secret_err.value.error.message
        assert "hunter2" not in bad_arg_secret_msg
        assert "db.internal" not in bad_arg_secret_msg
        assert "<redacted-uri>" in bad_arg_secret_msg
        assert len(bad_arg_secret_msg) <= MAX_PUBLIC_ERROR_LENGTH

        start = time.perf_counter()
        with pytest.raises(exceptions.MCPError) as bad_arg_huge_err:
            await client.get_prompt(
                "top_values",
                {
                    "collection": "orders",
                    "field": "plan",
                    "k" * 50_000: "x",
                },
            )
        bad_arg_huge_elapsed = time.perf_counter() - start
        assert bad_arg_huge_elapsed < 0.5
        bad_arg_huge_msg = bad_arg_huge_err.value.error.message
        assert len(bad_arg_huge_msg) <= MAX_PUBLIC_ERROR_LENGTH
        assert bad_arg_huge_msg.endswith("...")
