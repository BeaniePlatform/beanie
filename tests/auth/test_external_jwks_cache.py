"""JWKSCache behavior over real local HTTPS: caching, TTL, stale fallback, and deadlines."""

import asyncio
import base64
import json
import time
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from joserfc.jwk import ECKey, RSAKey

from beanie.auth import (
    Auth,
    Backend,
    BearerTransport,
    Identifier,
    Identifiers,
    IdentifyReason,
    MFARealm,
    PasswordHasher,
    ProviderIdentity,
    RequestInfo,
    SocialAccount,
    SocialSettings,
    Token,
    TokenSettings,
    User,
)
from beanie.auth.external import ExternalJWTStrategy, JWKSCache, Lookup
from tests.support.auth_providers import (
    EXTERNAL_AUDIENCE,
    EXTERNAL_ISSUER,
    EXTERNAL_PROVIDER,
    LocalIdP,
    ProviderClock,
    by_hand,
    serve_idp,
    serve_jwks,
    sign_rs256_raw,
)
from tests.support.database import init
from tests.support.servers import closed_url

pytestmark = pytest.mark.feature

PASSWORD = "a long enough password"
JWKS_UNAVAILABLE_RESPONSE = (
    b"HTTP/1.1 503 Service Unavailable\r\n"
    b"Content-Length: 0\r\nConnection: close\r\n\r\n"
)


class CacheMember(User):
    pass


class CacheIdentifier(Identifier):
    pass


class CacheToken(Token):
    pass


class CacheSocial(SocialAccount):
    pass


def bearer(token: str) -> RequestInfo:
    return RequestInfo(headers={"authorization": f"Bearer {token}"})


def make_auth(strategy: ExternalJWTStrategy) -> Auth[CacheMember]:
    return Auth(
        user_model=CacheMember,
        identifier_model=CacheIdentifier,
        token_model=CacheToken,
        hasher=PasswordHasher(scrypt_n=2**12),
        identifiers=[Identifiers.email()],
        social=SocialSettings(social_model=CacheSocial),
        tokens=TokenSettings(backends=[Backend(BearerTransport(), strategy)]),
        mfa=MFARealm.disabled(),
    )


async def link_member(auth: Auth[CacheMember]) -> CacheMember:
    user = await auth.register(
        identifiers={"email": "ann@example.com"}, password=PASSWORD
    )
    await auth.link_account(
        user,
        ProviderIdentity(provider=EXTERNAL_PROVIDER, subject="idp-user-1"),
    )
    return user


def write_jwks_response(
    writer: asyncio.StreamWriter, jwk: dict[str, Any], *, max_age: int
) -> None:
    body = json.dumps({"keys": [jwk]}).encode("utf-8")
    headers = (
        "HTTP/1.1 200 OK\r\n"
        f"Cache-Control: max-age={max_age}\r\n"
        f"Content-Length: {len(body)}\r\n"
        "Connection: close\r\n\r\n"
    )
    writer.write(headers.encode("ascii") + body)


async def let_tasks_run() -> None:
    for _ in range(20):
        await asyncio.sleep(0)


def test_jwks_cache_repr_shows_url_only() -> None:
    url = "https://idp.example.test/.well-known/jwks.json"
    assert repr(JWKSCache(url)) == f"JWKSCache({url!r})"


async def test_jwks_caching_rotation_and_unknown_kid_flood_protection(
    tmp_path: Path,
) -> None:
    idp = LocalIdP()
    clock = ProviderClock()
    async with serve_idp(tmp_path, idp, clock) as (
        _url,
        _tr,
        _cache,
        strategy,
    ):
        auth = make_auth(strategy)
        async with init(*auth.models):
            await link_member(auth)

            # fetched once for many tokens
            for _ in range(5):
                assert (
                    await auth.identify(bearer(idp.token()))
                ).principal is not None
            assert idp.calls == 1

            # flood of unknown kids triggers at most one forced refresh
            claims = {
                "iss": EXTERNAL_ISSUER,
                "sub": "idp-user-1",
                "aud": EXTERNAL_AUDIENCE,
                "exp": int(time.time()) + 600,
            }
            for idx in range(20):
                forged = by_hand(
                    {"alg": "RS256", "kid": f"fake-{idx}", "typ": "at+jwt"},
                    claims,
                )
                assert (await auth.identify(bearer(forged))).principal is None
            assert idp.calls <= 2

            # after refresh_pause, rotated key fetches once
            idp.add_key("k2")
            clock.advance(120)
            calls_before = idp.calls
            assert (
                await auth.identify(bearer(idp.token("k2")))
            ).principal is not None
            assert idp.calls == calls_before + 1


async def test_concurrent_initial_lookups_fetch_once(tmp_path: Path) -> None:
    idp = LocalIdP()
    idp.add_key("k2")
    clock = ProviderClock()
    async with serve_idp(tmp_path, idp, clock) as (
        _url,
        _tr,
        _cache,
        strategy,
    ):
        auth = make_auth(strategy)
        async with init(*auth.models):
            await link_member(auth)
            token = idp.token("k2")
            results = await asyncio.gather(
                *(auth.identify(bearer(token)) for _ in range(10))
            )
            assert all(r.principal is not None for r in results)
            assert idp.calls == 1


@pytest.mark.parametrize(
    "header,expected_ttl",
    [
        pytest.param("public, MAX-AGE= 90 , private", 90, id="ascii-digits"),
        pytest.param("max-age=0", 60, id="zero-clamped-to-min"),
        pytest.param("max-age=999999999", 86400, id="clamped-to-max"),
        pytest.param(
            "max-age=\u00b2, max-age=75", 75, id="later-valid-directive"
        ),
        pytest.param("max-age=-12", 600, id="negative-falls-back"),
        pytest.param("max-age=+12", 600, id="plus-sign-falls-back"),
        pytest.param("max-age=1.5", 600, id="fractional-falls-back"),
        pytest.param("max-age=1e3", 600, id="scientific-falls-back"),
        pytest.param("max-age=\u00b2", 600, id="superscript-falls-back"),
        pytest.param("no-cache, max-age=soon", 600, id="invalid-falls-back"),
    ],
)
async def test_cache_control_max_age_parsing_and_clamping(
    tmp_path: Path, header: str, expected_ttl: int
) -> None:
    idp = LocalIdP()
    idp.cache_control = header
    clock = ProviderClock()
    async with serve_idp(
        tmp_path,
        idp,
        clock,
        cache_options={
            "min_ttl": timedelta(seconds=60),
            "default_ttl": timedelta(seconds=600),
            "max_ttl": timedelta(seconds=86400),
        },
    ) as (_url, _tr, _cache, strategy):
        auth = make_auth(strategy)
        async with init(*auth.models):
            await link_member(auth)
            long_exp = int(clock.now().timestamp()) + 200_000
            token = idp.token(exp=long_exp)
            assert (await auth.identify(bearer(token))).principal is not None
            assert idp.calls == 1
            clock.advance(expected_ttl - 5)
            assert (await auth.identify(bearer(token))).principal is not None
            assert idp.calls == 1
            clock.advance(10)
            assert (await auth.identify(bearer(token))).principal is not None
            assert idp.calls == 2


async def test_stale_fallback_pause_and_fail_closed_when_provider_down(
    tmp_path: Path,
) -> None:
    idp = LocalIdP()
    clock = ProviderClock()
    async with serve_idp(
        tmp_path,
        idp,
        clock,
        cache_options={"stale_for": timedelta(minutes=30)},
    ) as (_url, _tr, _cache, strategy):
        auth = make_auth(strategy)
        async with init(*auth.models):
            await link_member(auth)
            token = idp.token(exp=int(time.time()) + 86400)
            assert (await auth.identify(bearer(token))).principal is not None
            assert idp.calls == 1

            idp.status = 503
            clock.advance(3600 + 60)
            # stale copy serves while provider is down
            assert (await auth.identify(bearer(token))).principal is not None
            calls_after_retry = idp.calls
            # inside refresh_pause: stale copy serves without another fetch
            assert (await auth.identify(bearer(token))).principal is not None
            assert idp.calls == calls_after_retry

            # past stale_for: fails closed with UNAVAILABLE
            clock.advance(31 * 60)
            failed = await auth.identify(bearer(token))
            assert failed.principal is None
            assert failed.reason == IdentifyReason.UNAVAILABLE
            # repeated immediately inside pause: still closed
            again = await auth.identify(bearer(token))
            assert again.principal is None
            assert again.reason == IdentifyReason.UNAVAILABLE


@pytest.mark.parametrize(
    "setup",
    [
        "status_503",
        "redirect",
        "not_json",
        "not_object",
        "no_keys",
        "empty_keys",
        "deep_json",
        "huge_body",
    ],
)
async def test_bad_jwks_answers_fail_closed_with_unavailable(
    tmp_path: Path, setup: str
) -> None:
    idp = LocalIdP()
    if setup == "status_503":
        idp.status = 503
    elif setup == "redirect":
        idp.redirect = True
    else:
        idp.body_override = {
            "not_json": b"<html>",
            "not_object": b"[1, 2]",
            "no_keys": b"{}",
            "empty_keys": b'{"keys": []}',
            "deep_json": b"[" * 70_000,
            "huge_body": b'{"keys": [], "pad": "' + b"x" * 1_100_000 + b'"}',
        }[setup]
    clock = ProviderClock()
    async with serve_idp(tmp_path, idp, clock) as (
        _url,
        _tr,
        _cache,
        strategy,
    ):
        auth = make_auth(strategy)
        async with init(*auth.models):
            await link_member(auth)
            found = await auth.identify(bearer(idp.token()))
            assert found.principal is None
            assert found.reason == IdentifyReason.UNAVAILABLE


async def test_network_error_to_closed_port_returns_unavailable() -> None:
    idp = LocalIdP()
    cache = JWKSCache(f"{closed_url('https')}/.well-known/jwks.json")
    strategy = ExternalJWTStrategy(
        jwks=cache,
        issuer=EXTERNAL_ISSUER,
        audience=EXTERNAL_AUDIENCE,
        user=Lookup(EXTERNAL_PROVIDER),
    )
    auth = make_auth(strategy)
    async with init(*auth.models):
        await link_member(auth)
        found = await auth.identify(bearer(idp.token()))
        assert found.principal is None
        assert found.reason == IdentifyReason.UNAVAILABLE


async def test_non_signing_malformed_and_huge_rsa_keys_are_skipped(
    tmp_path: Path,
) -> None:
    def uint_b64(value: int) -> str:
        raw = value.to_bytes((value.bit_length() + 7) // 8, "big")
        return base64.urlsafe_b64encode(raw).decode().rstrip("=")

    enc_key = RSAKey.generate_key(2048, {"kid": "enc-1"})
    enc_jwk = enc_key.as_dict(private=False)
    enc_jwk["use"] = "enc"

    pinned_hs_key = RSAKey.generate_key(2048, {"kid": "pinned-hs"})
    pinned_hs_jwk = pinned_hs_key.as_dict(private=False)
    pinned_hs_jwk["alg"] = "HS256"

    idp = LocalIdP()
    idp.extra_jwks = [
        "a text, not a key",
        enc_jwk,
        {"kty": "oct", "kid": "weird", "k": "AAAA"},
        {"kty": "nonsense"},
        pinned_hs_jwk,
        {"kty": "RSA", "kid": "broken", "n": "!!!", "e": "AQAB"},
        {
            "kty": "RSA",
            "kid": "huge",
            "n": uint_b64((1 << 9000) + 1),
            "e": uint_b64(65537),
        },
    ]
    clock = ProviderClock()
    async with serve_idp(tmp_path, idp, clock) as (
        _url,
        _tr,
        _cache,
        strategy,
    ):
        auth = make_auth(strategy)
        async with init(*auth.models):
            await link_member(auth)
            assert (
                await auth.identify(bearer(idp.token()))
            ).principal is not None

            valid_claims = {
                "iss": EXTERNAL_ISSUER,
                "sub": "idp-user-1",
                "aud": EXTERNAL_AUDIENCE,
                "exp": int(time.time()) + 600,
            }
            # Real RSA signature with enc-only key and HS256-pinned key must be rejected
            for real_key, kid in (
                (enc_key, "enc-1"),
                (pinned_hs_key, "pinned-hs"),
            ):
                signed = sign_rs256_raw(
                    real_key,
                    {"alg": "RS256", "kid": kid, "typ": "at+jwt"},
                    valid_claims,
                )
                found = await auth.identify(bearer(signed))
                assert found.principal is None
                assert found.reason == IdentifyReason.INVALID

            # Malformed / oversized keys are skipped and never match
            for skipped in ("broken", "huge"):
                forged = by_hand(
                    {"alg": "RS256", "kid": skipped, "typ": "at+jwt"},
                    valid_claims,
                )
                found = await auth.identify(bearer(forged))
                assert found.principal is None
                assert found.reason == IdentifyReason.INVALID


async def test_jwks_download_deadline_and_chunked_response(
    tmp_path: Path,
) -> None:
    idp = LocalIdP()
    body = json.dumps(idp.document()).encode("utf-8")

    # Slow chunked body exceeds total timeout -> UNAVAILABLE
    async def slow_respond(writer: asyncio.StreamWriter) -> None:
        head = (
            "HTTP/1.1 200 OK\r\n"
            f"Content-Length: {len(body)}\r\n"
            "Connection: close\r\n\r\n"
        )
        writer.write(head.encode("ascii"))
        await writer.drain()
        for start in range(0, len(body), 40):
            await asyncio.sleep(0.08)
            writer.write(body[start : start + 40])
            await writer.drain()

    slow_dir = tmp_path / "slow"
    slow_dir.mkdir()
    async with serve_jwks(slow_dir, slow_respond) as (url, transport):
        cache = JWKSCache(url, transport=transport, timeout=0.2)
        auth = make_auth(
            ExternalJWTStrategy(
                jwks=cache,
                issuer=EXTERNAL_ISSUER,
                audience=EXTERNAL_AUDIENCE,
                user=Lookup(EXTERNAL_PROVIDER),
            )
        )
        async with init(*auth.models):
            await link_member(auth)
            found = await auth.identify(bearer(idp.token()))
            assert found.principal is None
            assert found.reason == IdentifyReason.UNAVAILABLE

    # Fast chunked body completes within deadline
    async def chunked_ok(writer: asyncio.StreamWriter) -> None:
        head = (
            "HTTP/1.1 200 OK\r\n"
            f"Content-Length: {len(body)}\r\n"
            "Connection: close\r\n\r\n"
        )
        middle = len(body) // 2
        writer.write(head.encode("ascii") + body[:middle])
        await writer.drain()
        await asyncio.sleep(0)
        writer.write(body[middle:])
        await writer.drain()

    fast_dir = tmp_path / "fast"
    fast_dir.mkdir()
    async with serve_jwks(fast_dir, chunked_ok) as (url, transport):
        cache = JWKSCache(url, transport=transport, timeout=5.0)
        auth = make_auth(
            ExternalJWTStrategy(
                jwks=cache,
                issuer=EXTERNAL_ISSUER,
                audience=EXTERNAL_AUDIENCE,
                user=Lookup(EXTERNAL_PROVIDER),
            )
        )
        async with init(*auth.models):
            await link_member(auth)
            assert (
                await auth.identify(bearer(idp.token()))
            ).principal is not None


@pytest.mark.parametrize(
    "refresh_succeeds", [True, False], ids=["replacement", "stale-fallback"]
)
async def test_jwks_serves_fresh_known_key_during_concurrent_refresh(
    tmp_path: Path, refresh_succeeds: bool
) -> None:
    fresh_for = 5
    refresh_pause = 3
    stale_for = 2
    idp = LocalIdP()
    idp.keys["k1"] = ECKey.generate_key("P-256", {"kid": "k1"})
    rotated_key = ECKey.generate_key("P-256", {"kid": "rotated-key"})
    idp.keys["rotated-key"] = rotated_key
    first_jwk = idp.keys["k1"].as_dict(private=False)
    rotated_jwk = rotated_key.as_dict(private=False)

    refresh_started = asyncio.Event()
    finish_refresh = asyncio.Event()
    calls = 0

    async def respond(writer: asyncio.StreamWriter) -> None:
        nonlocal calls
        calls += 1
        if calls == 1:
            write_jwks_response(writer, first_jwk, max_age=fresh_for)
        else:
            refresh_started.set()
            await finish_refresh.wait()
            if refresh_succeeds:
                write_jwks_response(writer, rotated_jwk, max_age=fresh_for)
            else:
                writer.write(JWKS_UNAVAILABLE_RESPONSE)

    async with serve_jwks(tmp_path, respond) as (url, transport):
        clock = ProviderClock()
        cache = JWKSCache(
            url,
            transport=transport,
            _clock=clock.monotonic,
            min_ttl=timedelta(seconds=1),
            refresh_pause=timedelta(seconds=refresh_pause),
            stale_for=timedelta(seconds=stale_for),
        )
        auth = make_auth(
            ExternalJWTStrategy(
                jwks=cache,
                issuer=EXTERNAL_ISSUER,
                audience=EXTERNAL_AUDIENCE,
                user=Lookup(EXTERNAL_PROVIDER),
                algorithms=("ES256",),
                _clock=clock.now,
            )
        )
        async with init(*auth.models):
            await link_member(auth)
            k1_token = idp.token("k1", alg="ES256")
            rotated_token = idp.token("rotated-key", alg="ES256")

            assert (
                await auth.identify(bearer(k1_token))
            ).principal is not None

            clock.advance(refresh_pause)
            async with asyncio.TaskGroup() as readers:
                refresh_task = readers.create_task(
                    auth.identify(bearer(rotated_token))
                )
                try:
                    async with asyncio.timeout(5):
                        await refresh_started.wait()
                        # fresh known key does not wait for refresh
                        fresh_res = await auth.identify(bearer(k1_token))

                    # past fresh_for: expired copy waits for in-flight refresh
                    clock.advance(fresh_for + 0.5 - refresh_pause)
                    expired_task = readers.create_task(
                        auth.identify(bearer(k1_token))
                    )
                    await let_tasks_run()
                    expired_finished_early = expired_task.done()
                finally:
                    finish_refresh.set()

            assert fresh_res.principal is not None
            assert not expired_finished_early
            assert calls == 2
            if refresh_succeeds:
                assert expired_task.result().principal is None
                assert refresh_task.result().principal is not None
            else:
                assert expired_task.result().principal is not None
                assert refresh_task.result().principal is None
                clock.advance(9.0 - fresh_for - 0.5)
                past_stale = await auth.identify(bearer(k1_token))
                assert past_stale.reason == IdentifyReason.UNAVAILABLE
                assert calls == 3


async def test_jwks_fails_closed_when_stale_window_ends_during_refresh(
    tmp_path: Path,
) -> None:
    fresh_for = 1
    stale_for = 3
    idp = LocalIdP()
    idp.keys["k1"] = ECKey.generate_key("P-256", {"kid": "k1"})
    jwk = idp.keys["k1"].as_dict(private=False)
    refresh_started = asyncio.Event()
    finish_refresh = asyncio.Event()
    calls = 0

    async def respond(writer: asyncio.StreamWriter) -> None:
        nonlocal calls
        calls += 1
        if calls == 1:
            write_jwks_response(writer, jwk, max_age=fresh_for)
        else:
            refresh_started.set()
            await finish_refresh.wait()
            writer.write(JWKS_UNAVAILABLE_RESPONSE)

    async with serve_jwks(tmp_path, respond) as (url, transport):
        clock = ProviderClock()
        cache = JWKSCache(
            url,
            transport=transport,
            _clock=clock.monotonic,
            min_ttl=timedelta(seconds=fresh_for),
            stale_for=timedelta(seconds=stale_for),
            refresh_pause=timedelta(0),
        )
        auth = make_auth(
            ExternalJWTStrategy(
                jwks=cache,
                issuer=EXTERNAL_ISSUER,
                audience=EXTERNAL_AUDIENCE,
                user=Lookup(EXTERNAL_PROVIDER),
                algorithms=("ES256",),
                _clock=clock.now,
            )
        )
        async with init(*auth.models):
            await link_member(auth)
            token = idp.token("k1", alg="ES256")
            assert (await auth.identify(bearer(token))).principal is not None

            clock.advance(fresh_for)
            async with asyncio.TaskGroup() as readers:
                refresh_task = readers.create_task(
                    auth.identify(bearer(token))
                )
                try:
                    async with asyncio.timeout(5):
                        await refresh_started.wait()
                    clock.advance(stale_for + 0.5)
                    await let_tasks_run()
                    assert not refresh_task.done()
                finally:
                    finish_refresh.set()

            assert calls == 2
            assert refresh_task.result().principal is None
            assert refresh_task.result().reason == IdentifyReason.UNAVAILABLE
