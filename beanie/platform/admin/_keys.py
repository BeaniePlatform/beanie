"""
Provider keys for the assistant, and where they come from.

A key for a provider (anthropic, openai, ...) can come from two places:

- the environment of the panel (read only here),
- this session only, typed in the panel and kept by a vault (`_key_vault`).

When the assistant asks for a key it gets the first it finds in the order
session, environment. A key is handed over as a `Secret`, whose text form is
masked, so it does not end up in a log, an error or a page by accident. Only
a masked tail ever goes to a browser.

What is kept, and for how long: keys typed for a session (an hour without
use, or until the session ends). In the shared modes they are sealed rows of
the service collection, so every process of the panel sees them; the local
mode keeps them in memory and writes nothing.
"""

from __future__ import annotations

import os
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING, Any

from beanie._odm.utils.error_text import LOOKS_LIKE_A_KEY
from beanie.exceptions import ProviderKeyError, SecretError
from beanie.platform.admin._providers import TABLE

if TYPE_CHECKING:
    from beanie.platform.admin._key_vault import Held, KeyVault

# the providers that need a key, from the one table of the panel
PROVIDERS: dict[str, tuple[str, ...]] = {
    row.name: row.env for row in TABLE if row.env
}
MIN_KEY = 8
MAX_KEY = 1000
KEY_ID = re.compile(r"^[a-z][a-z0-9_-]{0,31}$")


class Secret:
    """A key that does not show itself: printing it gives a mask."""

    __slots__ = ("_value",)

    def __init__(self, value: str) -> None:
        self._value = value

    def reveal(self) -> str:
        """The key itself. Call this only where it is sent to the provider."""
        return self._value

    def masked(self) -> str:
        return mask(self._value)

    def scrub(self, text: str) -> str:
        """The text with this key, if it is in there, hidden."""
        return text.replace(self._value, "[key]") if self._value else text

    def __repr__(self) -> str:
        return f"Secret({self.masked()})"

    __str__ = __repr__

    def __format__(self, spec: str) -> str:
        return repr(self)

    def __reduce__(self) -> Any:
        raise SecretError(
            "a Secret is not copied or saved",
            hint="Read the value with reveal() where it is needed, do not copy or pickle the Secret.",
        )


def mask(key: str) -> str:
    """The end of a key, enough to tell two keys apart and nothing more."""
    return "..." + key[-4:] if len(key) >= 16 else "..."


def scrub_text(text: str, *secrets: Secret) -> str:
    """Hide the given keys, and anything shaped like a provider key."""
    for secret in secrets:
        text = secret.scrub(text)
    return LOOKS_LIKE_A_KEY.sub("[key]", text)


def check_key_id(key_id: str) -> str:
    """A provider name: lowercase letters, digits, - and _."""
    if not KEY_ID.match(key_id):
        raise ProviderKeyError(
            "a provider name is lowercase letters, digits, - and _, "
            "starting with a letter, at most 32 characters",
            hint="Use a name such as anthropic or my-proxy.",
        )
    return key_id


def clean_key(text: str) -> str:
    """A provider key as typed: no spaces around it, plausible, one line."""
    key = text.strip()
    if not MIN_KEY <= len(key) <= MAX_KEY:
        raise ProviderKeyError(
            f"a key has from {MIN_KEY} to {MAX_KEY} characters, not {len(key)}",
            hint="Copy the whole key from your provider and type it again.",
        )
    if any(c.isspace() or ord(c) < 32 for c in key):
        raise ProviderKeyError(
            "a key has no spaces or line breaks inside",
            hint="Copy the key again without spaces or line breaks.",
        )
    return key


class KeySource(StrEnum):
    """Where the key of a provider that will be used comes from."""

    SESSION = "session"
    ENV = "env"


@dataclass(frozen=True, slots=True)
class KeyRow:
    """What the panel may say about one provider: sources and masked tails."""

    provider: str
    env_name: str | None
    env_masked: str | None
    session_masked: str | None
    active: KeySource | None  # the source that will be used
    unreadable: bool = False  # a typed key that no secret of the panel opens


Who = tuple[str | None, str]  # the person (None in local mode) and the session


class ProviderKeys:
    def __init__(
        self,
        vault: KeyVault,
        *,
        env: Mapping[str, str] | None = None,
        providers: Mapping[str, tuple[str, ...]] | None = None,
    ) -> None:
        self._vault = vault
        self._env = env
        self._providers = dict(providers or PROVIDERS)

    def _environ(self) -> Mapping[str, str]:
        return self._env if self._env is not None else os.environ

    async def end_session(self, who: Who) -> None:
        """Forget the keys of a session that has ended."""
        await self._vault.end(who)

    # ---------------------------------------------------------------- the keys

    async def save(self, who: Who, provider: str, key: str) -> None:
        """Keep a key for this session only."""
        await self._vault.put(who, check_key_id(provider), clean_key(key))

    async def delete(self, who: Who, provider: str) -> None:
        await self._vault.remove(who, check_key_id(provider))

    def _env_for(self, provider: str) -> tuple[str, str] | None:
        for name in self._providers.get(provider, ()):
            value = self._environ().get(name)
            if value:
                return name, value
        return None

    async def resolve(self, who: Who, provider: str) -> Secret | None:
        """
        The key to use for a provider: typed for this session, else in the
        environment. None if there is none.
        """
        return self._pick(await self._vault.load(who), provider)

    def _pick(self, held: Held, provider: str) -> Secret | None:
        typed = held.keys.get(provider)
        if typed is not None:
            return typed
        found = self._env_for(provider)
        return Secret(found[1]) if found else None

    async def available(self, who: Who, providers: Iterable[str]) -> list[str]:
        """Those of the providers that have a key to use, in the given order.
        The keys of the person are read once, not once for each provider."""
        held = await self._vault.load(who)
        return [p for p in providers if self._pick(held, p) is not None]

    async def rows(self, who: Who) -> list[KeyRow]:
        """One row per provider that is known or has a key, with masked tails."""
        held = await self._vault.load(who)
        names = sorted(set(self._providers) | set(held.keys) | held.unreadable)
        rows = []
        for provider in names:
            env = self._env_for(provider)
            session = held.keys.get(provider)
            rows.append(
                KeyRow(
                    provider=provider,
                    env_name=env[0] if env else None,
                    env_masked=mask(env[1]) if env else None,
                    session_masked=session.masked() if session else None,
                    active=(
                        KeySource.SESSION
                        if session
                        else KeySource.ENV
                        if env
                        else None
                    ),
                    unreadable=provider in held.unreadable,
                )
            )
        return rows
