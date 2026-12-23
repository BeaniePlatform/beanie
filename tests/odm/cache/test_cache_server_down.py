"""A cache server that is down (docs batteries/cache.md "Limits"): the first
error of a backend is a warning, the next ones are debug records, until a call
works again, and the warning of each kind of call says what happened to that
call. The server is a real client on a port with nothing listening."""

import logging
import re

import pytest
from redis.asyncio import Redis
from redis.exceptions import RedisError

from beanie import Document
from beanie.cache.redis import RedisCache
from tests.support.database import init
from tests.support.servers import closed_url

pytestmark = pytest.mark.feature


def down() -> RedisCache:
    return RedisCache(Redis.from_url(closed_url("redis")))


class Thing(Document):
    name: str = ""

    class Settings:
        use_cache = True
        cache_backend = down()


def records(caplog) -> list[logging.LogRecord]:
    return [r for r in caplog.records if r.name == "beanie.cache"]


async def test_a_server_that_stays_down_gives_one_warning_for_many_reads(
    caplog,
):
    async with init(Thing):
        with caplog.at_level(logging.DEBUG, logger="beanie.cache"):
            for _ in range(5):
                await Thing.find().to_list()

    assert [r.levelname for r in records(caplog)] == [
        "WARNING",
        "DEBUG",
        "DEBUG",
        "DEBUG",
        "DEBUG",
    ]


async def test_a_store_that_is_skipped_does_not_end_the_outage(caplog):
    backend = down()
    with caplog.at_level(logging.DEBUG, logger="beanie.cache"):
        await backend.get("db.things", "k")
        await backend.set("db.things", "k", [{"a": 1}], None)
        await backend.get("db.things", "k")

    assert [r.levelname for r in records(caplog)] == ["WARNING", "DEBUG"]


async def test_each_failed_call_says_what_happened_to_it(caplog):
    backend = down()
    with caplog.at_level(logging.DEBUG, logger="beanie.cache"):
        await backend.get("db.things", "k")
        await backend.set("db.things", "k", [{"a": 1}], "version")
        with pytest.raises(RedisError):
            await backend.invalidate("db.things")

    messages = [r.getMessage() for r in records(caplog)]
    assert len(messages) == 2
    assert re.fullmatch(
        r"RedisCache cache get failed, treated as a cache miss: \w+: .*",
        messages[0],
    )
    assert re.fullmatch(
        r"RedisCache cache set failed, the result is not cached: \w+: .*",
        messages[1],
    )
