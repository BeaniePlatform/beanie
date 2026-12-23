"""Authentication assurance (AMR factor count and auth_time freshness) via public OIDC API."""

from __future__ import annotations

import time
from collections.abc import AsyncIterator
from datetime import timedelta
from pathlib import Path
from typing import Any, cast
from urllib.parse import parse_qs, urlparse

import pytest

from beanie.auth.oauth import ACCESS_DENIED, OIDC, Assurance
from beanie.exceptions import BeanieError, OAuthError, OAuthSetupError
from tests.support.oauth_providers import (
    ISSUER,
    LocalOIDC,
    LoopbackRoutingTransport,
    oidc_login,
    serve_oidc,
)

pytestmark = pytest.mark.unit

REDIRECT = "https://app.example.test/oauth/fake/callback"
DISCOVERY = f"{ISSUER}/.well-known/openid-configuration"
FIVE = timedelta(minutes=5)


@pytest.fixture
async def oidc_server(
    tmp_path: Path,
) -> AsyncIterator[tuple[LocalOIDC, LoopbackRoutingTransport]]:
    async with serve_oidc(tmp_path) as pair:
        yield pair


@pytest.fixture
def idp(
    oidc_server: tuple[LocalOIDC, LoopbackRoutingTransport],
) -> LocalOIDC:
    return oidc_server[0]


def make_provider(
    oidc_server: tuple[LocalOIDC, LoopbackRoutingTransport],
    *,
    assurance: Assurance | None = None,
    extra_params: dict[str, str] | None = None,
) -> OIDC:
    server, transport = oidc_server
    return OIDC(
        "fake",
        discovery_url=DISCOVERY,
        client_id=server.client_id,
        client_secret=server.client_secret,
        transport=transport,
        assurance=assurance,
        extra_params=extra_params,
    )


def fresh(**more: Any) -> dict[str, Any]:
    return {"auth_time": int(time.time()) - 30, **more}


# -- Assurance setup validation ------------------------------------------------


@pytest.mark.parametrize("bad", [-1, 3, True, 1.5, "2", None])
def test_a_wrong_count_of_factors_is_refused_when_the_rule_is_made(
    bad: Any,
) -> None:
    with pytest.raises(OAuthSetupError, match=r"factors=\.\.\."):
        Assurance(factors=bad)


@pytest.mark.parametrize(
    "bad", [-1, 300, 1.5, timedelta(seconds=-1), "5m", True]
)
def test_a_wrong_age_is_refused_when_the_rule_is_made(bad: Any) -> None:
    with pytest.raises(OAuthSetupError, match="timedelta"):
        Assurance(max_age=bad)


def test_the_setup_error_is_a_beanie_error() -> None:
    with pytest.raises(BeanieError):
        Assurance(factors=9)


def test_a_rule_that_is_not_an_assurance_is_refused() -> None:
    with pytest.raises(OAuthSetupError, match="Assurance"):
        OIDC(
            "fake",
            discovery_url=DISCOVERY,
            client_id="client-1",
            client_secret="secret-1",
            assurance=cast(Any, {"factors": 2}),
        )


# -- authorization request parameters ------------------------------------------


async def test_the_request_asks_the_provider_for_the_age_in_seconds(
    oidc_server: tuple[LocalOIDC, LoopbackRoutingTransport],
) -> None:
    provider = make_provider(
        oidc_server, assurance=Assurance(max_age=timedelta(minutes=15))
    )
    start = await provider.start(REDIRECT)
    query = parse_qs(urlparse(start.url).query)
    assert query["max_age"] == ["900"]


async def test_a_part_of_a_second_is_asked_as_a_whole_second_up(
    oidc_server: tuple[LocalOIDC, LoopbackRoutingTransport],
) -> None:
    provider = make_provider(
        oidc_server, assurance=Assurance(max_age=timedelta(milliseconds=1500))
    )
    start = await provider.start(REDIRECT)
    query = parse_qs(urlparse(start.url).query)
    assert query["max_age"] == ["2"]


async def test_the_request_asks_for_nothing_that_was_not_asked(
    oidc_server: tuple[LocalOIDC, LoopbackRoutingTransport],
) -> None:
    provider = make_provider(oidc_server, assurance=Assurance(factors=2))
    start = await provider.start(REDIRECT)
    query = parse_qs(urlparse(start.url).query)
    assert "max_age" not in query


async def test_an_extra_parameter_still_works_beside_the_rule(
    oidc_server: tuple[LocalOIDC, LoopbackRoutingTransport],
) -> None:
    provider = make_provider(
        oidc_server,
        assurance=Assurance(max_age=timedelta(0)),
        extra_params={"prompt": "login"},
    )
    start = await provider.start(REDIRECT)
    query = parse_qs(urlparse(start.url).query)
    assert query["prompt"] == ["login"]
    assert query["max_age"] == ["0"]


# -- AMR factor counting via public OIDC.identify ------------------------------


@pytest.mark.parametrize(
    "amr, expected_factors",
    [
        (["pwd"], 1),
        (["pwd", "otp"], 2),
        (["otp", "pwd"], 2),
        (["mfa"], 2),
        (["pwd", "mfa"], 2),
        (["pwd", "pin"], 1),
        (["otp", "sms"], 1),
        (["hwk"], 1),
        (["hwk", "pin"], 2),
        (["hwk", "fpt"], 2),
        (["swk", "face"], 2),
        (["pwd", "pwd", "pwd"], 1),
        (["pwd", "unknown-method"], 1),
        (["PWD", "OTP"], 0),
        ([], 0),
        (None, 0),
        ("pwd otp", 0),
        (["pwd", 1], 1),
        ([["pwd"], "otp"], 1),
        ({"pwd": 1}, 0),
    ],
)
async def test_the_kinds_of_proof_in_amr_are_counted(
    oidc_server: tuple[LocalOIDC, LoopbackRoutingTransport],
    amr: Any,
    expected_factors: int,
) -> None:
    idp, _ = oidc_server
    idp.id_token_overrides = fresh(amr=amr)

    one_factor = make_provider(oidc_server, assurance=Assurance(factors=1))
    if expected_factors >= 1:
        assert (await oidc_login(idp, one_factor)).subject == "u-1"
    else:
        with pytest.raises(OAuthError) as caught:
            await oidc_login(idp, one_factor)
        assert caught.value.beanie_code == ACCESS_DENIED
        assert "1 factors" in str(caught.value)

    two_factors = make_provider(oidc_server, assurance=Assurance(factors=2))
    if expected_factors >= 2:
        assert (await oidc_login(idp, two_factors)).subject == "u-1"
    else:
        with pytest.raises(OAuthError) as caught:
            await oidc_login(idp, two_factors)
        assert caught.value.beanie_code == ACCESS_DENIED
        assert "2 factors" in str(caught.value)


async def test_a_login_with_no_amr_is_refused_when_two_factors_are_asked(
    oidc_server: tuple[LocalOIDC, LoopbackRoutingTransport],
) -> None:
    idp, _ = oidc_server
    provider = make_provider(oidc_server, assurance=Assurance(factors=2))
    idp.id_token_overrides = fresh()
    with pytest.raises(OAuthError) as caught:
        await oidc_login(idp, provider)
    assert caught.value.beanie_code == ACCESS_DENIED
    assert "2 factors" in str(caught.value)


# -- auth_time freshness checks via public OIDC.identify -----------------------


async def test_nothing_asked_nothing_refused(
    oidc_server: tuple[LocalOIDC, LoopbackRoutingTransport],
) -> None:
    idp, _ = oidc_server
    provider = make_provider(oidc_server, assurance=Assurance())
    assert (await oidc_login(idp, provider)).subject == "u-1"


async def test_without_a_rule_nothing_changes(
    oidc_server: tuple[LocalOIDC, LoopbackRoutingTransport],
) -> None:
    idp, _ = oidc_server
    provider = make_provider(oidc_server)
    idp.id_token_overrides = fresh(amr=["pwd"])
    assert (await oidc_login(idp, provider)).subject == "u-1"


async def test_a_login_that_is_fresh_enough_passes(
    oidc_server: tuple[LocalOIDC, LoopbackRoutingTransport],
) -> None:
    idp, _ = oidc_server
    provider = make_provider(oidc_server, assurance=Assurance(max_age=FIVE))
    idp.id_token_overrides = {"auth_time": int(time.time()) - 299}
    assert (await oidc_login(idp, provider)).subject == "u-1"
    idp.id_token_overrides = {"auth_time": int(time.time()) - 300}
    assert (await oidc_login(idp, provider)).subject == "u-1"


async def test_an_old_login_is_refused(
    oidc_server: tuple[LocalOIDC, LoopbackRoutingTransport],
) -> None:
    idp, _ = oidc_server
    provider = make_provider(oidc_server, assurance=Assurance(max_age=FIVE))
    idp.id_token_overrides = {"auth_time": int(time.time()) - 4000}
    with pytest.raises(OAuthError) as caught:
        await oidc_login(idp, provider)
    assert caught.value.beanie_code == ACCESS_DENIED
    assert "too old" in str(caught.value)


async def test_the_difference_of_clocks_is_a_minute(
    oidc_server: tuple[LocalOIDC, LoopbackRoutingTransport],
) -> None:
    idp, _ = oidc_server
    provider = make_provider(oidc_server, assurance=Assurance(max_age=FIVE))
    idp.id_token_overrides = {"auth_time": int(time.time()) - 340}
    assert (await oidc_login(idp, provider)).subject == "u-1"
    idp.id_token_overrides = {"auth_time": int(time.time()) - 365}
    with pytest.raises(OAuthError) as caught:
        await oidc_login(idp, provider)
    assert caught.value.beanie_code == ACCESS_DENIED
    assert "too old" in str(caught.value)


async def test_a_proof_from_the_future_is_refused(
    oidc_server: tuple[LocalOIDC, LoopbackRoutingTransport],
) -> None:
    idp, _ = oidc_server
    provider = make_provider(oidc_server, assurance=Assurance(max_age=FIVE))
    idp.id_token_overrides = {"auth_time": int(time.time()) + 30}
    assert (await oidc_login(idp, provider)).subject == "u-1"
    idp.id_token_overrides = {"auth_time": int(time.time()) + 3600}
    with pytest.raises(OAuthError) as caught:
        await oidc_login(idp, provider)
    assert caught.value.beanie_code == ACCESS_DENIED
    assert "future" in str(caught.value)


@pytest.mark.parametrize("auth_time", [None, "now", [], True, 10**400])
async def test_a_missing_or_wrong_auth_time_is_refused_when_an_age_is_asked(
    oidc_server: tuple[LocalOIDC, LoopbackRoutingTransport],
    auth_time: Any,
) -> None:
    idp, _ = oidc_server
    provider = make_provider(oidc_server, assurance=Assurance(max_age=FIVE))
    idp.id_token_overrides = {"auth_time": auth_time}
    with pytest.raises(OAuthError) as caught:
        await oidc_login(idp, provider)
    assert caught.value.beanie_code == ACCESS_DENIED
    assert "auth_time" in str(caught.value)


async def test_an_age_of_zero_asks_for_a_login_just_now(
    oidc_server: tuple[LocalOIDC, LoopbackRoutingTransport],
) -> None:
    idp, _ = oidc_server
    provider = make_provider(
        oidc_server, assurance=Assurance(max_age=timedelta(0))
    )
    idp.id_token_overrides = {"auth_time": int(time.time()) - 10}
    assert (await oidc_login(idp, provider)).subject == "u-1"
    idp.id_token_overrides = {"auth_time": int(time.time()) - 120}
    with pytest.raises(OAuthError) as caught:
        await oidc_login(idp, provider)
    assert caught.value.beanie_code == ACCESS_DENIED
    assert "too old" in str(caught.value)


async def test_all_the_rules_must_hold(
    oidc_server: tuple[LocalOIDC, LoopbackRoutingTransport],
) -> None:
    idp, _ = oidc_server
    rule = Assurance(factors=2, max_age=FIVE)
    provider = make_provider(oidc_server, assurance=rule)
    assert provider.assurance == rule

    idp.id_token_overrides = fresh(amr=["pwd", "otp"])
    assert (await oidc_login(idp, provider)).subject == "u-1"

    idp.id_token_overrides = fresh(amr=["pwd"])
    with pytest.raises(OAuthError) as caught:
        await oidc_login(idp, provider)
    assert caught.value.beanie_code == ACCESS_DENIED
    assert "2 factors" in str(caught.value)

    idp.id_token_overrides = {
        "amr": ["pwd", "otp"],
        "auth_time": int(time.time()) - 1000,
    }
    with pytest.raises(OAuthError) as caught:
        await oidc_login(idp, provider)
    assert caught.value.beanie_code == ACCESS_DENIED
    assert "too old" in str(caught.value)


async def test_the_claims_are_read_from_the_verified_token_only(
    oidc_server: tuple[LocalOIDC, LoopbackRoutingTransport],
) -> None:
    idp, _ = oidc_server
    provider = make_provider(oidc_server, assurance=Assurance(factors=2))
    idp.forged_id_token = "a.b.c"
    with pytest.raises(OAuthError) as caught:
        await oidc_login(idp, provider)
    assert caught.value.beanie_code == "provider_error"
    assert "three parts with a JSON object header" in str(caught.value)
