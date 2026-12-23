"""Contract checks that retired access/auth names are absent across code and docs.

`Caller` was replaced by `Principal`, `read_only_strict` by `read-only-strict`,
`beanie.auth` exports `AuthResult` (not `Principal`), and `beanie.platform.access._accounts`
uses `TokenHolder` (not `Principal`).
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from pathlib import Path

import pytest

import beanie.auth
import beanie.platform.access._accounts as accounts_module
from beanie.platform.access import _principal
from tests.support.process import REPOSITORY

pytestmark = pytest.mark.contract

OLD = {
    "Caller": re.compile(r"\bCaller\b"),
    "read_only_strict": re.compile(r"\bread_only_strict\b"),
}


def _source_files() -> Iterator[Path]:
    for folder, pattern in (("beanie", "*.py"), ("docs", "*.md")):
        yield from (REPOSITORY / folder).rglob(pattern)


@pytest.mark.parametrize("name", sorted(OLD))
def test_the_old_name_is_nowhere(name: str) -> None:
    found = [
        str(path.relative_to(REPOSITORY))
        for path in _source_files()
        if OLD[name].search(path.read_text(encoding="utf-8"))
    ]
    assert found == []


def test_auth_has_authresult_and_no_second_principal() -> None:
    assert hasattr(beanie.auth, "AuthResult")
    assert not hasattr(beanie.auth, "Principal")
    assert "Principal" not in beanie.auth.__all__
    assert "AuthResult" in beanie.auth.__all__
    assert _principal.Principal.__module__ == "beanie.platform.access"


def test_accounts_has_no_second_principal_or_token_holder() -> None:
    assert not hasattr(accounts_module, "TokenHolder")
    assert accounts_module.Principal is _principal.Principal
