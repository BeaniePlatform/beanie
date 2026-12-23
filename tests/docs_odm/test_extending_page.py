"""BEANI-1905 (decision 90 A, item 6): the page "Extending Beanie" lists every
extension point with the members to write, the bundled implementations pass
the check of their protocol (`isinstance`), and a minimal foreign
implementation from the page works.
Mutation: take `runtime_checkable` off `Strategy` or `AsyncTransport`, or drop a
row of a table of the page, and a test turns red."""

import re

import httpx2
import pytest

from beanie import Document, agg
from beanie._odm.cache import BACKEND_MEMBERS
from beanie.auth import (
    BasicStrategy,
    JWTStrategy,
    SessionStrategy,
    Strategy,
    TokenStrategy,
)
from beanie.auth.external import ExternalJWTStrategy, Lookup
from beanie.auth.transport import AsyncTransport
from beanie.cache import CacheBackend, LRUCache
from tests.support.database import init
from tests.support.process import REPOSITORY

PAGE = (REPOSITORY / "docs" / "project" / "extending-beanie.md").read_text(
    encoding="utf-8"
)


def section(title: str) -> str:
    start = PAGE.index(f"## {title}")
    end = PAGE.find("\n## ", start + 1)
    return PAGE[start:] if end == -1 else PAGE[start:end]


def test_the_list_names_every_extension_point():
    text = section("The list")
    for name in ("CacheBackend", "Accumulator", "Strategy", "AsyncTransport"):
        assert f"`{name}`" in text
    assert "not an extension point in 3.x" in PAGE


def test_the_cache_table_has_every_member_of_the_protocol():
    text = section("A cache backend")
    for member in BACKEND_MEMBERS:
        assert f"`{member}(" in text, member


def test_the_accumulator_table_has_the_three_members():
    text = section("An accumulator")
    for member in ("compile()", "post(name)", "extra(name)"):
        assert f"`{member}`" in text, member


def test_the_bundled_cache_passes_the_protocol():
    assert isinstance(LRUCache(32, 60), CacheBackend)


def test_the_bundled_strategies_pass_the_protocol():
    strategies = [
        SessionStrategy(),
        TokenStrategy(),
        JWTStrategy(),
        BasicStrategy(),
    ]
    assert all(isinstance(item, Strategy) for item in strategies)
    external = ExternalJWTStrategy.from_url(
        "https://idp.example/jwks",
        issuer="https://idp.example",
        audience="api",
        user=Lookup("idp"),
    )
    assert isinstance(external, Strategy)


def test_a_mock_transport_passes_the_protocol():
    transport = httpx2.MockTransport(lambda request: httpx2.Response(200))
    assert isinstance(transport, AsyncTransport)


def test_the_strategy_example_of_the_page_is_a_strategy():
    source = re.search(
        r"```python\n(.*?)```",
        section("A way to prove who sends a request"),
        re.S,
    ).group(1)
    scope: dict = {}
    exec(source, scope)
    assert isinstance(scope["FixedKeyStrategy"](), Strategy)


class Order(Document):
    status: str
    total: int

    class Settings:
        name = "extending_1905_orders"


async def test_the_accumulator_example_runs_through_a_frame():
    async with init(Order):
        await Order(status="a", total=2).insert()
        await Order(status="a", total=3).insert()
        source = re.search(
            r"```python\n(.*?)```", section("An accumulator"), re.S
        ).group(1)
        lines = source.rstrip().splitlines()
        assert lines[-1].startswith("await Order.find()")
        definition = "\n".join(lines[:-1])
        scope: dict = {"agg": agg}
        exec(definition, scope)
        rows = await (
            Order.find()
            .frame()
            .group_by("status")
            .agg(squares=scope["SumOfSquares"]("total"))
            .to_list()
        )
        assert rows == [{"status": "a", "squares": 13}]


@pytest.mark.parametrize("member", ["compile", "post", "extra"])
def test_the_accumulator_base_has_the_members_the_page_names(member):
    assert callable(getattr(agg.Accumulator, member))
