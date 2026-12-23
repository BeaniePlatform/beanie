"""Database selection and credential detection in the access connection helper.

`pick_database` does not read environment variables: the name comes from the
explicit argument or from the connection string. `uses_credentials` checks
whether a connection string carries userinfo or an authMechanism parameter.
"""

from __future__ import annotations

from typing import Any
from urllib.parse import urlunsplit

import pytest
from pymongo import AsyncMongoClient

from beanie.exceptions import AccessError
from beanie.platform.access._connect import pick_database, uses_credentials

pytestmark = pytest.mark.unit

ENV_NAMES = ("BEANIE_DB", "BEANIE_DB_NAME", "BEANIE_DATABASE_NAME")


def _uri(netloc: str, path: str = "/", query: str = "") -> str:
    return urlunsplit(("mongodb", netloc, path, query, ""))


def _client_for(uri: str) -> AsyncMongoClient[dict[str, object]]:
    return AsyncMongoClient(uri, connect=False)


@pytest.mark.parametrize("variable", ENV_NAMES)
def test_environment_variable_is_not_read_when_uri_names_database(
    monkeypatch: Any, variable: str
) -> None:
    for name in ENV_NAMES:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv(variable, "from_env")
    client = _client_for(_uri("db.example:1", "/from_uri"))
    assert pick_database(client, None).name == "from_uri"


@pytest.mark.parametrize("variable", ENV_NAMES)
def test_missing_database_raises_access_error_with_hint_without_env(
    monkeypatch: Any, variable: str
) -> None:
    for name in ENV_NAMES:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv(variable, "from_env")
    with pytest.raises(AccessError) as caught:
        pick_database(_client_for(_uri("db.example:1", "/")), None)
    text = f"{caught.value} {caught.value.beanie_hint}"
    assert "no database" in str(caught.value)
    assert caught.value.beanie_hint
    assert "BEANIE_" not in text
    assert "environment" not in text


def test_argument_wins_over_uri_database(monkeypatch: Any) -> None:
    for name in ENV_NAMES:
        monkeypatch.delenv(name, raising=False)
    client = _client_for(_uri("db.example:1", "/from_uri"))
    assert pick_database(client, "from_flag").name == "from_flag"


@pytest.mark.parametrize(
    "uri, expected",
    [
        (_uri("db.example", "/shop"), False),
        (_uri("alice:secret@db.example", "/shop"), True),
        (_uri("db.example", "/shop", "authMechanism=MONGODB-X509"), True),
        (_uri("db.example", "/shop", "authmechanism=SCRAM-SHA-256"), True),
        (_uri("db.example", "/shop", "directConnection=true"), False),
    ],
)
def test_uses_credentials_detects_userinfo_and_auth_mechanism(
    uri: str, expected: bool
) -> None:
    assert uses_credentials(uri) is expected


@pytest.mark.parametrize("name", ["a b", "a.b", "a$b", "a/b"])
def test_a_bad_database_name_is_an_access_error_that_names_it(
    name: str,
) -> None:
    client = _client_for(_uri("db.example:1", "/"))
    with pytest.raises(AccessError) as caught:
        pick_database(client, name)
    assert repr(name) in str(caught.value)
    assert caught.value.beanie_hint
    assert caught.value.__cause__ is not None
