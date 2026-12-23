"""Fixtures that the whole tests/ tree gets (a plugin of the root conftest:
`pytest_plugins` in tests/conftest.py). Only a fixture form of a helper of
tests/support lives here; a model never does."""

from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import AsyncExitStack
from typing import Any

import pytest

from tests.support.database import init


@pytest.fixture
async def fresh() -> AsyncIterator[Callable[..., Awaitable[Any]]]:
    """The fixture form of `init` (a plugin of the root conftest): `await
    fresh(Model, ...)` binds the models to a new database and returns it;
    every database is dropped when the test ends."""
    async with AsyncExitStack() as stack:

        async def make(*models: type[Any], **options: Any) -> Any:
            thrown = await stack.enter_async_context(init(*models, **options))
            return thrown.database

        yield make
