"""Shared fixtures for executor CLI tests (database only, never models)."""

from collections.abc import Iterator
from typing import Any

import pytest
from pymongo import MongoClient
from pymongo.database import Database

from tests.support.database import server_dsn, unique_database_name


@pytest.fixture
def sync_database() -> Iterator[Database[Any]]:
    client: MongoClient[Any] = MongoClient(server_dsn())
    name = unique_database_name("exec")
    client.drop_database(name)
    try:
        yield client[name]
    finally:
        client.drop_database(name)
        client.close()
