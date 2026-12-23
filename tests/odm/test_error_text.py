"""Unit tests for linear-time URI/key scrubbing and bounded public error text."""

from __future__ import annotations

import time

import pytest

from beanie._odm.utils.error_text import (
    MAX_PUBLIC_ERROR_LENGTH,
    public_parts,
    public_text,
    scrub_public_text,
    scrub_uri,
)
from beanie.exceptions import BeanieError

pytestmark = pytest.mark.unit


def _uri(scheme: str, rest: str) -> str:
    return f"{scheme}://{rest}"


@pytest.mark.parametrize(
    "text, expected_redacted",
    [
        ("a" * 60_000, False),
        ("a:" + "b" * 60_000, False),
        ("https://" + "a" * 60_000, False),
        ("x.y-" * 15_000, False),
        ("a://b" * 15_000, False),
        ("a:b," * 15_000, False),
        (_uri("mongodb", "a" * 60_000), True),
    ],
)
def test_scrub_uri_completes_in_linear_time_on_pathological_inputs(
    text: str, expected_redacted: bool
) -> None:
    start = time.perf_counter()
    cleaned = scrub_uri(text)
    elapsed = time.perf_counter() - start
    assert elapsed < 0.2, f"scrub_uri took {elapsed:.3f}s on {len(text)} chars"
    if expected_redacted:
        assert cleaned == "<redacted-uri>"
    else:
        assert cleaned == text


def test_scrub_uri_redacts_trailing_uri_after_pathological_prefix() -> None:
    uri = _uri("mongodb", "user:pass@host.example/db")
    text = ("x.y-" * 15_000) + " " + uri
    start = time.perf_counter()
    cleaned = scrub_uri(text)
    elapsed = time.perf_counter() - start
    assert elapsed < 0.2, f"scrub_uri took {elapsed:.3f}s on {len(text)} chars"
    assert "pass" not in cleaned
    assert "host.example" not in cleaned
    assert cleaned.endswith(" <redacted-uri>")


@pytest.mark.parametrize(
    "text",
    [
        "a" * 60_000,
        "a:" + "b" * 60_000,
        "https://" + "a" * 60_000,
        ("x.y-" * 15_000),
        ("a://b" * 15_000),
        ("a:b," * 15_000),
    ],
)
def test_scrub_public_text_completes_in_linear_time_and_bounds_length(
    text: str,
) -> None:
    start = time.perf_counter()
    cleaned = scrub_public_text(text)
    elapsed = time.perf_counter() - start
    assert elapsed < 0.2, (
        f"scrub_public_text took {elapsed:.3f}s on {len(text)} chars"
    )
    assert len(cleaned) == MAX_PUBLIC_ERROR_LENGTH
    assert cleaned.endswith("...")


def test_scrub_public_text_exact_length_boundary() -> None:
    exact = "a" * MAX_PUBLIC_ERROR_LENGTH
    assert scrub_public_text(exact) == exact
    assert len(scrub_public_text(exact)) == MAX_PUBLIC_ERROR_LENGTH

    over = "a" * (MAX_PUBLIC_ERROR_LENGTH + 1)
    truncated = scrub_public_text(over)
    assert len(truncated) == MAX_PUBLIC_ERROR_LENGTH
    assert truncated == "a" * (MAX_PUBLIC_ERROR_LENGTH - 3) + "..."


@pytest.mark.parametrize(
    "prefix_len, secret, forbidden, expected_marker",
    [
        (
            480,
            _uri("mongodb", "admin:supersecret@db.internal/app"),
            (_uri("mongodb", ""), "admin", "supersecret", "db.internal"),
            "<redacted-uri>",
        ),
        (
            480,
            _uri("https", "alice:hunter2pass@api.example.com/v1/items"),
            ("https://al", "alice", "hunter2", "api.example.com"),
            "<redacted-uri>",
        ),
        (
            482,
            "alice:hunter2pass@db.internal/app",
            ("alice", "hunter2", "db.internal"),
            "<redacted-uri>",
        ),
        (
            484,
            "sk-1234567890abcdef1234567890",
            ("sk-", "1234567", "abcdef"),
            "[key]",
        ),
    ],
)
def test_scrub_public_text_redacts_secrets_crossing_truncation_boundary(
    prefix_len: int,
    secret: str,
    forbidden: tuple[str, ...],
    expected_marker: str,
) -> None:
    prefix = ("x " * (prefix_len // 2))[:prefix_len]
    assert len(prefix) == prefix_len
    assert prefix_len + len(secret) > MAX_PUBLIC_ERROR_LENGTH
    text = f"{prefix}{secret} trailing detail " + ("z" * 10_000)
    start = time.perf_counter()
    cleaned = scrub_public_text(text)
    elapsed = time.perf_counter() - start
    assert elapsed < 0.2
    assert len(cleaned) <= MAX_PUBLIC_ERROR_LENGTH
    assert expected_marker in cleaned
    for leaked in forbidden:
        assert leaked not in cleaned


@pytest.mark.parametrize(
    "secret, forbidden, expected_marker",
    [
        (
            _uri("mongodb", "admin:supersecret@db.internal/app"),
            (_uri("mongodb", ""), "admin", "supersecret", "db.internal"),
            "<redacted-uri>",
        ),
        (
            _uri("https", "alice:hunter2pass@api.example.com/v1/items"),
            ("https://al", "alice", "hunter2", "api.example.com"),
            "<redacted-uri>",
        ),
        (
            "alice:hunter2pass@db.internal/app",
            ("alice", "hunter2", "db.internal"),
            "<redacted-uri>",
        ),
        (
            "sk-1234567890abcdef1234567890",
            ("sk-", "1234567", "abcdef"),
            "[key]",
        ),
    ],
)
def test_scrub_public_text_redacts_secrets_before_long_trailing_suffix(
    secret: str, forbidden: tuple[str, ...], expected_marker: str
) -> None:
    text = f"failed {secret} " + ("z" * 10_000)
    start = time.perf_counter()
    cleaned = scrub_public_text(text)
    elapsed = time.perf_counter() - start
    assert elapsed < 0.2
    assert len(cleaned) == MAX_PUBLIC_ERROR_LENGTH
    assert cleaned.endswith("...")
    assert expected_marker in cleaned
    for leaked in forbidden:
        assert leaked not in cleaned


def test_public_text_and_public_parts_scrub_and_bound_beanie_error() -> None:
    uri = _uri("mongodb", "admin:supersecret@db.internal/app")
    key = "sk-1234567890abcdef1234567890"
    huge_err = BeanieError(
        f"connect {uri} failed " + ("a" * 60_000),
        hint=f"check token {key} " + ("b" * 60_000),
    )

    start = time.perf_counter()
    message, hint = public_parts(huge_err)
    elapsed = time.perf_counter() - start
    assert elapsed < 0.2
    assert len(message) == MAX_PUBLIC_ERROR_LENGTH
    assert message.endswith("...")
    assert "<redacted-uri>" in message
    assert "supersecret" not in message
    assert "db.internal" not in message
    assert hint is not None
    assert len(hint) == MAX_PUBLIC_ERROR_LENGTH
    assert hint.endswith("...")
    assert "[key]" in hint
    assert "sk-" not in hint

    start = time.perf_counter()
    rendered = public_text(huge_err)
    elapsed = time.perf_counter() - start
    assert elapsed < 0.2
    assert len(rendered) == MAX_PUBLIC_ERROR_LENGTH
    assert rendered.endswith("...")
    assert "<redacted-uri>" in rendered
    assert "supersecret" not in rendered

    short_err = BeanieError(f"bad {uri} failed", hint=f"drop {key}")
    short_rendered = public_text(short_err)
    assert short_rendered == "bad <redacted-uri> failed. drop [key]"


@pytest.mark.parametrize(
    "uri, secret_part",
    [
        (_uri("mongodb", "user:pass@host.example/db"), "pass"),
        (
            _uri(
                "mongodb+srv",
                "user:pass@cluster.example.net/prod?retryWrites=true",
            ),
            "pass",
        ),
        (_uri("http", "user:pass@host.example:8080/path"), "pass"),
        (_uri("https", "user:pass@host.example/path"), "pass"),
        (_uri("postgres", "user:pass@host.example:5432/app"), "pass"),
        (_uri("redis", ":pass@host.example/0"), "pass"),
        (_uri("custom+scheme-1.0", "user:pass@host.example/path"), "pass"),
        ("user:pass@host.example/db", "pass"),
    ],
)
def test_scrub_uri_preserves_credential_and_scheme_redaction(
    uri: str, secret_part: str
) -> None:
    cleaned = scrub_uri(f"failed against {uri} during connect")
    assert secret_part not in cleaned
    assert "host.example" not in cleaned
    assert "cluster.example.net" not in cleaned
    assert cleaned == "failed against <redacted-uri> during connect"


@pytest.mark.parametrize(
    "safe_text",
    [
        "see https://docs.example.com/guide for details",
        "listening on http://api.example.com:8000/health",
        "validation error: field must be positive",
        "label:value without credentials",
    ],
)
def test_scrub_uri_leaves_non_credential_text_intact(safe_text: str) -> None:
    assert scrub_uri(safe_text) == safe_text


@pytest.mark.parametrize(
    "token",
    [
        "sk-1234567890abcdef123456",
        "pk-1234567890abcdef123456",
        "rk-1234567890abcdef123456",
        "gsk_1234567890abcdef123456",
        "xai-1234567890abcdef123456",
        "hf_1234567890abcdef123456",
        "AIza1234567890abcdef123456",
    ],
)
def test_scrub_public_text_redacts_provider_keys(token: str) -> None:
    cleaned = scrub_public_text(f"rejected token {token} in header")
    assert token not in cleaned
    assert cleaned == "rejected token [key] in header"
