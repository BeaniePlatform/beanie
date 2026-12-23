"""Unit tests for provider keys: session and environment sources, TTL, masking, scrubbing, and docs."""

from __future__ import annotations

import copy
import pickle
from collections.abc import Callable

import pytest

from beanie.exceptions import ProviderKeyError
from beanie.platform.admin._key_vault import MemoryKeyVault
from beanie.platform.admin._keys import (
    LOOKS_LIKE_A_KEY,
    ProviderKeys,
    Secret,
    check_key_id,
    clean_key,
    mask,
    scrub_text,
)
from tests.support.process import REPOSITORY

pytestmark = pytest.mark.unit

DOCS_CLAIM = "encrypted"

ANN = ("ann", "session-1")
ANN_ELSEWHERE = ("ann", "session-2")
BOB = ("bob", "session-3")
KEY = "sk-ant-api-0123456789abcdef"
OTHER = "sk-other-0123456789abcdef"
ENV = "sk-from-env-0123456789ab"


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def keys(clock: Clock) -> ProviderKeys:
    return ProviderKeys(
        MemoryKeyVault(clock=clock), env={"ANTHROPIC_API_KEY": ENV}
    )


# ------------------------------------------------------------------- Secret


def test_a_secret_does_not_show_itself() -> None:
    secret = Secret(KEY)
    for shown in (
        repr(secret),
        str(secret),
        f"{secret}",
        f"{secret!r}",
    ):
        assert KEY not in shown
        assert "cdef" in shown
    assert secret.reveal() == KEY


def test_a_secret_is_not_copied_or_saved() -> None:
    secret = Secret(KEY)
    with pytest.raises(TypeError):
        pickle.dumps(secret)
    with pytest.raises(TypeError):
        copy.deepcopy(secret)


def test_a_mask_shows_only_the_end_of_a_long_key() -> None:
    assert mask(KEY) == "...cdef"
    assert mask("short-key") == "..."


def test_scrubbing_hides_the_key_and_anything_shaped_like_one() -> None:
    text = (
        f"401 for {KEY}; also sk-unknown-abcdefghijklmnop"
        " and AIzaSyabcdefghijklmnop"
    )
    cleaned = scrub_text(text, Secret(KEY))
    assert KEY not in cleaned
    assert "sk-unknown" not in cleaned
    assert "AIzaSy" not in cleaned
    assert cleaned.count("[key]") == 3
    assert LOOKS_LIKE_A_KEY.search("an ordinary sentence") is None


@pytest.mark.parametrize(
    "key",
    [
        "sk-ant-api03-abcdefghijklmnop",
        "sk-or-v1-abcdefghijklmnopqrstuv",
        "gsk_A1b2C3d4E5f6G7h8I9j0",
        "xai-A1b2C3d4E5f6G7h8I9j0",
        "hf_A1b2C3d4E5f6G7h8I9j0K1l2",
        "AIzaSyA1b2C3d4E5f6G7h8I9",
    ],
)
def test_a_key_of_every_prefixed_provider_is_hidden_without_its_secret(
    key: str,
) -> None:
    assert scrub_text(f"401 for {key} here") == "401 for [key] here"


@pytest.mark.parametrize(
    "text",
    [
        "the keyword_arguments_are_missing here",
        "the skeleton_configuration_value is wrong",
        "a monkey_patched_attribute_name was seen",
        "the hf and the xai are two words",
    ],
)
def test_ordinary_words_are_not_hidden_as_keys(text: str) -> None:
    assert scrub_text(text) == text


# ----------------------------------------------------------------- the rules


@pytest.mark.parametrize("name", ["anthropic", "open-ai", "my_provider2"])
def test_good_provider_names(name: str) -> None:
    assert check_key_id(name) == name


@pytest.mark.parametrize(
    "name", ["", "Anthropic", "1a", "a b", "a" * 33, "a/b"]
)
def test_bad_provider_names(name: str) -> None:
    with pytest.raises(ProviderKeyError) as caught:
        check_key_id(name)
    assert caught.value.beanie_hint


def test_a_key_is_trimmed_and_checked() -> None:
    assert clean_key("  sk-abcdefgh\n") == "sk-abcdefgh"
    for bad in ("short", "has space inside1", "x" * 1001, "a\nb12345678"):
        with pytest.raises(ProviderKeyError) as caught:
            clean_key(bad)
        assert caught.value.beanie_hint


def test_the_length_of_a_key_has_its_edges() -> None:
    assert clean_key("k" * 8) == "k" * 8
    assert clean_key("k" * 1000) == "k" * 1000
    with pytest.raises(ProviderKeyError, match="from 8 to 1000"):
        clean_key("k" * 7)
    with pytest.raises(ProviderKeyError, match="from 8 to 1000"):
        clean_key("k" * 1001)


# --------------------------------------------------------------- the sources


async def test_the_environment_is_read_without_anything_else(
    keys: ProviderKeys,
) -> None:
    found = await keys.resolve(ANN, "anthropic")
    assert found is not None
    assert found.reveal() == ENV
    assert await keys.resolve(ANN, "openai") is None


async def test_a_key_for_this_session_beats_the_environment(
    keys: ProviderKeys,
) -> None:
    await keys.save(ANN, "anthropic", KEY)
    resolved_ann = await keys.resolve(ANN, "anthropic")
    resolved_other = await keys.resolve(ANN_ELSEWHERE, "anthropic")
    resolved_bob = await keys.resolve(BOB, "anthropic")
    assert resolved_ann is not None
    assert resolved_ann.reveal() == KEY
    assert resolved_other is not None
    assert resolved_other.reveal() == ENV
    assert resolved_bob is not None
    assert resolved_bob.reveal() == ENV


async def test_a_session_key_can_be_replaced_and_removed(
    keys: ProviderKeys,
) -> None:
    await keys.save(ANN, "openai", KEY)
    await keys.save(ANN, "openai", OTHER)
    resolved = await keys.resolve(ANN, "openai")
    assert resolved is not None
    assert resolved.reveal() == OTHER
    await keys.delete(ANN, "openai")
    assert await keys.resolve(ANN, "openai") is None
    await keys.delete(ANN, "openai")


@pytest.mark.parametrize(
    "provider, variable",
    [
        ("anthropic", "ANTHROPIC_API_KEY"),
        ("openai", "OPENAI_API_KEY"),
        ("google", "GEMINI_API_KEY"),
        ("google", "GOOGLE_API_KEY"),
        ("mistral", "MISTRAL_API_KEY"),
        ("cohere", "CO_API_KEY"),
        ("cohere", "COHERE_API_KEY"),
        ("groq", "GROQ_API_KEY"),
    ],
)
async def test_every_provider_is_read_from_its_variable(
    clock: Clock, provider: str, variable: str
) -> None:
    found = ProviderKeys(MemoryKeyVault(clock=clock), env={variable: ENV})
    resolved = await found.resolve(ANN, provider)
    assert resolved is not None
    assert resolved.reveal() == ENV
    row = {r.provider: r for r in await found.rows(ANN)}[provider]
    assert row.env_name == variable
    assert row.active == "env"


@pytest.mark.parametrize(
    "provider, first, second",
    [
        ("google", "GEMINI_API_KEY", "GOOGLE_API_KEY"),
        ("cohere", "CO_API_KEY", "COHERE_API_KEY"),
    ],
)
async def test_the_first_variable_of_a_provider_wins(
    clock: Clock, provider: str, first: str, second: str
) -> None:
    both = ProviderKeys(
        MemoryKeyVault(clock=clock), env={first: ENV, second: OTHER}
    )
    resolved = await both.resolve(ANN, provider)
    assert resolved is not None
    assert resolved.reveal() == ENV


async def test_a_variable_of_another_provider_is_not_used(
    clock: Clock,
) -> None:
    other = ProviderKeys(
        MemoryKeyVault(clock=clock), env={"OPENAI_API_KEY": ENV}
    )
    assert await other.resolve(ANN, "anthropic") is None


async def test_a_session_key_does_not_show_in_the_text_of_the_keys(
    keys: ProviderKeys,
) -> None:
    await keys.save(ANN, "openai", KEY)
    assert KEY not in repr(keys)
    assert KEY not in repr(vars(keys))
    assert KEY not in repr(await keys.rows(ANN))


# ------------------------------------------------------------ memory and time


async def test_keys_typed_for_a_session_are_forgotten_after_an_hour(
    keys: ProviderKeys, clock: Clock
) -> None:
    await keys.save(ANN, "openai", KEY)
    clock.advance(59 * 60)
    assert await keys.resolve(ANN, "openai") is not None
    clock.advance(59 * 60)
    assert await keys.resolve(ANN, "openai") is not None
    clock.advance(61 * 60)
    assert await keys.resolve(ANN, "openai") is None


async def test_the_end_of_a_session_forgets_its_keys(
    keys: ProviderKeys,
) -> None:
    await keys.save(ANN, "openai", KEY)
    await keys.save(ANN_ELSEWHERE, "openai", OTHER)
    await keys.end_session(ANN)
    assert await keys.resolve(ANN, "openai") is None
    remaining = await keys.resolve(ANN_ELSEWHERE, "openai")
    assert remaining is not None
    assert remaining.reveal() == OTHER


async def test_the_memory_is_bounded(clock: Clock) -> None:
    small = ProviderKeys(MemoryKeyVault(clock=clock), env={})
    for n in range(300):
        await small.save(("p", f"s{n}"), "openai", KEY)
        clock.advance(0.001)
    kept = [
        n
        for n in range(300)
        if await small.resolve(("p", f"s{n}"), "openai") is not None
    ]
    assert len(kept) == 200
    assert kept[0] == 100
    assert kept[-1] == 299


# ------------------------------------------------------------------- the rows


async def test_the_rows_show_only_masked_tails(keys: ProviderKeys) -> None:
    await keys.save(ANN, "mistral", OTHER)
    rows = {r.provider: r for r in await keys.rows(ANN)}
    assert rows["anthropic"].env_name == "ANTHROPIC_API_KEY"
    assert rows["anthropic"].env_masked == mask(ENV)
    assert rows["anthropic"].active == "env"
    assert rows["mistral"].session_masked == "...cdef"
    assert rows["mistral"].active == "session"
    assert not rows["mistral"].unreadable
    assert rows["groq"].active is None
    assert KEY not in repr(rows)
    assert OTHER not in repr(rows)
    assert ENV not in repr(rows)


async def test_the_session_is_the_active_source_over_the_environment(
    keys: ProviderKeys,
) -> None:
    await keys.save(ANN, "anthropic", KEY)
    row = {r.provider: r for r in await keys.rows(ANN)}["anthropic"]
    assert row.active == "session"
    assert row.env_masked == mask(ENV)
    assert row.session_masked == mask(KEY)


async def test_a_provider_of_your_own_is_listed_once_it_has_a_key(
    keys: ProviderKeys,
) -> None:
    await keys.save(ANN, "my-proxy", KEY)
    assert "my-proxy" in [r.provider for r in await keys.rows(ANN)]
    assert "my-proxy" not in [r.provider for r in await keys.rows(BOB)]


@pytest.mark.parametrize(
    "call, argument, advice",
    [
        (check_key_id, "Bad Name", "Use a name such as"),
        (clean_key, "short", "type it again"),
        (clean_key, "has space inside1", "without spaces or line breaks"),
    ],
)
def test_a_refused_name_or_key_says_what_to_do(
    call: Callable[[str], str], argument: str, advice: str
) -> None:
    with pytest.raises(ProviderKeyError) as refused:
        call(argument)
    assert refused.value.beanie_hint is not None
    assert advice in refused.value.beanie_hint


# -------------------------------------------------------------- docs and copy


def test_the_docs_say_the_key_is_stored_encrypted() -> None:
    text = (REPOSITORY / "docs/batteries/admin-assistant.md").read_text(
        encoding="utf-8"
    )
    assert DOCS_CLAIM in text
    assert "never written to the database" not in text
    assert "in the memory of the panel process" in text  # the local mode


def test_the_keys_page_says_the_key_is_stored_encrypted() -> None:
    text = (
        REPOSITORY / "beanie/platform/admin/templates/keys.html"
    ).read_text(encoding="utf-8")
    assert DOCS_CLAIM in text


async def test_the_providers_with_a_key_are_told_in_the_order_asked(
    keys: ProviderKeys,
) -> None:
    await keys.save(ANN, "openai", KEY)
    assert await keys.available(ANN, ["openai", "mistral", "anthropic"]) == [
        "openai",
        "anthropic",
    ]  # typed, none, from the environment
    assert await keys.available(BOB, ["openai", "mistral"]) == []
