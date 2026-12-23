"""`beanie admin` and the assistant stop with words a person can act on."""

from __future__ import annotations

from collections.abc import Callable
from html import unescape
from typing import Any

import pytest
from pydantic_ai.providers import infer_provider_class

from beanie.platform.admin import AdminConfig
from beanie.platform.admin._providers import TABLE, ChatProvider
from beanie.platform.admin._security import csrf_token
from tests.support.admin import KEY, invoke_admin
from tests.support.servers import closed_dsn

pytestmark = pytest.mark.scenario


def test_no_models_stops_and_names_the_two_ways_to_make_them() -> None:
    result = invoke_admin("--connection-string", closed_dsn("db"))
    assert result.exit_code != 0
    assert "no models were given" in result.output
    assert "beanie generate models" in result.output
    assert "beanie generate app" in result.output
    assert "--models models.shop" in result.output


def test_models_that_do_not_import_stop_naming_the_module_and_the_ways_to_find_it() -> (
    None
):
    result = invoke_admin(
        "--connection-string",
        closed_dsn("db"),
        "--models",
        "nope.models",
    )
    assert result.exit_code != 0
    assert "nope.models" in result.output
    assert "PYTHONPATH" in result.output
    assert "--root" in result.output
    assert "project root" in result.output


def _provider_without_its_package() -> ChatProvider:
    for row in TABLE:
        if not row.env:
            continue
        try:
            infer_provider_class(row.name)
        except ImportError:
            return row
    pytest.skip("every provider package of the table is installed here")


async def test_a_provider_whose_package_is_missing_says_the_command_and_the_variable(
    make_client: Callable[..., Any],
) -> None:
    row = _provider_without_its_package()
    client = await make_client(AdminConfig(key=KEY, assistant=True))
    token = {"X-CSRF-Token": csrf_token(KEY)}
    await client.post(
        "/keys/add",
        data={"provider": row.name, "key": "k-0123456789abcdef0123"},
        headers=token,
    )
    asked = await client.post(
        "/assistant/ask",
        data={"text": "hello", "provider": row.name},
        headers=token,
    )
    said = unescape(asked.text)
    command = (
        "pip install 'beanie[admin-chat]'"
        if row.in_admin_chat
        else f"pip install 'pydantic-ai-slim[{row.extra}]'"
    )
    assert f"the package for {row.name} " in said
    assert f": {command} (its key is read from" in said
    assert f"(its key is read from {' or '.join(row.env)})" in said
