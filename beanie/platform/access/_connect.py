"""
Reaching the database: which one to serve, and whether the login is real.

Shared by every battery that serves a database (the MCP server and the admin
panel), so they pick the database and judge the connection the same way.
"""

from __future__ import annotations

from typing import Any
from urllib.parse import urlsplit

from pymongo import AsyncMongoClient
from pymongo.asynchronous.database import AsyncDatabase
from pymongo.errors import ConfigurationError, InvalidName

from beanie.exceptions import AccessError


def pick_database(
    client: AsyncMongoClient[Any], database: str | None
) -> AsyncDatabase[Any]:
    """The database to serve: the name that is given, or the one in the
    connection string. The environment is not read here: a command
    reads `BEANIE_DB` and passes the name."""
    try:
        return client[database] if database else client.get_default_database()
    except ConfigurationError as error:
        raise AccessError(
            "no database: no name was given and the connection string has "
            "none",
            hint="Pass the database name, or put it in the connection "
            'string, for example "mongodb://localhost/shop".',
        ) from error
    except InvalidName as error:
        raise AccessError(
            f"{database or 'the database in the connection string'!r} is "
            f"not a usable database name: {error}",
            hint="Pass a database name without spaces, dots, slashes or "
            "dollar signs, or fix the one in the connection string.",
        ) from error


def uses_credentials(uri: str) -> bool:
    """Whether a connection string logs in (user info or an auth mechanism)."""
    parts = urlsplit(uri)
    return "@" in parts.netloc or "authmechanism" in parts.query.lower()
