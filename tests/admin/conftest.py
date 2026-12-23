"""Shared fixtures for beanie.platform.admin tests (database and ASGI clients only, never models)."""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable, Sequence
from contextlib import AsyncExitStack
from pathlib import Path
from typing import Any

import pytest
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from beanie.platform.access import Principal
from beanie.platform.admin import AdminConfig
from tests.support.admin import (
    AdminClient,
    SessionClient,
    open_admin_client,
    open_embedded_client,
    refuse_edit_log_writes,
)
from tests.support.chat_provider import ProviderScript, say
from tests.support.database import scratch_database
from tests.support.servers import LOCALHOST, Request, http_server


@pytest.fixture(autouse=True)
def _isolated_notebook_home(tmp_path: Path, monkeypatch: Any) -> None:
    """Keep local panel notebook files inside tmp_path instead of the real home directory."""
    home = tmp_path / "home"
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))


@pytest.fixture
async def scratch_db() -> AsyncIterator[AsyncDatabase[Any]]:
    """A unique throwaway database on the test MongoDB server."""
    async with scratch_database("admin") as db:
        yield db


@pytest.fixture
def admin_models() -> Sequence[type[Document]]:
    """The models the admin of a test module serves: a module that reads
    collections overrides this fixture with its own models (the admin shows
    only the collections that have a model)."""
    return ()


@pytest.fixture
async def make_client(
    scratch_db: AsyncDatabase[Any], admin_models: Sequence[type[Document]]
) -> AsyncIterator[Callable[..., Any]]:
    """Factory that opens admin ASGI clients and closes them cleanly on teardown."""
    async with AsyncExitStack() as stack:

        async def make(
            config: AdminConfig | None = None,
            signed_in: bool = True,
            host: str = LOCALHOST,
            **options: Any,
        ) -> AdminClient:
            db = None if "uri" in options else scratch_db
            options.setdefault("models", admin_models)
            return await stack.enter_async_context(
                open_admin_client(
                    db,
                    config=config,
                    signed_in=signed_in,
                    host=host,
                    **options,
                )
            )

        yield make


@pytest.fixture
async def make_embedded_client(
    scratch_db: AsyncDatabase[Any], admin_models: Sequence[type[Document]]
) -> AsyncIterator[Callable[..., Any]]:
    """Factory that opens embedded admin ASGI clients and closes them cleanly on teardown."""
    async with AsyncExitStack() as stack:

        async def make(
            config_options: dict[str, Any] | None = None,
            person: Principal | None = None,
            host: str = LOCALHOST,
            **options: Any,
        ) -> SessionClient:
            options.setdefault("models", admin_models)
            return await stack.enter_async_context(
                open_embedded_client(
                    scratch_db,
                    config_options=config_options,
                    person=person,
                    host=host,
                    **options,
                )
            )

        yield make


@pytest.fixture
def refuse_edit_log(
    scratch_db: AsyncDatabase[Any],
) -> Callable[[str | None], Any]:
    """Return a callable that makes `_beanie_admin` reject writes (all or one action)."""

    async def refuse(action: str | None = None) -> None:
        await refuse_edit_log_writes(scratch_db, action)

    return refuse


@pytest.fixture
async def script(
    monkeypatch: Any,
) -> AsyncIterator[Callable[..., ProviderScript]]:
    """Start a real local HTTP server for chat completions and point OLLAMA_BASE_URL to it."""
    holder: dict[str, ProviderScript] = {
        "script": ProviderScript(say("Hello from the model."))
    }

    def dispatch(request: Request) -> tuple[int, Any]:
        return holder["script"].handle(request)

    async with http_server(dispatch) as base_url:
        monkeypatch.setenv("OLLAMA_BASE_URL", f"{base_url}/v1")

        def use(*steps: Any) -> ProviderScript:
            holder["script"] = ProviderScript(*steps)
            return holder["script"]

        yield use
