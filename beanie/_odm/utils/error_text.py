"""The text of an error with its hint and secret/URI scrubbing, once."""

from __future__ import annotations

import re

from pydantic_core import ErrorDetails
from pymongo.errors import BulkWriteError, DuplicateKeyError, OperationFailure

from beanie.exceptions import BeanieError

# a MongoDB address, any address with a login in front of the host
# (`scheme://user:pass@host`), and a bare `user:pass@host`.
# Possessive quantifiers and negative lookbehinds prevent backtracking so
# matching stays strictly O(N) on pathological inputs without `://` or `@`.
_URI = re.compile(
    r"mongodb(?:\+srv)?://\S++"
    r"|(?<![a-z0-9+.\-])[a-z][a-z0-9+.\-]*+://[^\s/@]*+@\S++"
    r"|(?<![\w.\-])[\w.\-]++:[^\s/@:]++@[\w.\-]++\S*+",
    re.IGNORECASE,
)
# The keys with a prefix of their provider (sk- of OpenAI, Anthropic and
# OpenRouter, gsk_ of Groq, xai- of xAI, hf_ of Hugging Face, AIza of Google).
# A key without a prefix (Mistral, Cohere) cannot be told from a word: only
# the exact `Secret` of the panel hides it.
LOOKS_LIKE_A_KEY = re.compile(
    r"\b(?:(?:sk|pk|rk|gsk|xai|hf)[-_]|AIza)[-_A-Za-z0-9]{16,}+"
)
MAX_PUBLIC_ERROR_LENGTH = 500
_BOUNDARY_LOOKAHEAD = 1024
_WHITESPACE = re.compile(r"\s")


def with_hint(error: BeanieError) -> str:
    """The message of the error, and after it the hint when there is one.

    The hint is the field `beanie_hint`, never a part of the text, so a place
    that shows `str(error)` alone shows no hint, and this is the one place
    that joins the two."""
    text = error.message or str(error)
    hint = error.beanie_hint
    if hint and text.rstrip()[-1:] not in ".!?:":
        text = f"{text.rstrip()}."
    return f"{text} {hint}" if hint else text


def scrub_uri(text: str) -> str:
    """Remove anything that looks like a MongoDB connection string or an address
    with a login in it."""
    return _URI.sub("<redacted-uri>", text)


def scrub_public_text(
    text: str, *, max_length: int = MAX_PUBLIC_ERROR_LENGTH
) -> str:
    """Hide connection strings, logins in an address and provider keys, and
    bound the length (500 characters unless `max_length` says otherwise)."""
    limit = max_length + _BOUNDARY_LOOKAHEAD
    was_trimmed = False
    if len(text) > limit:
        match = _WHITESPACE.search(text, max_length, limit)
        cut = match.start() if match is not None else limit
        text = text[:cut]
        was_trimmed = True
    cleaned = LOOKS_LIKE_A_KEY.sub("[key]", scrub_uri(text))
    if was_trimmed or len(cleaned) > max_length:
        return cleaned[: max_length - 3] + "..."
    return cleaned


def public_parts(
    error: BeanieError, *, max_length: int = MAX_PUBLIC_ERROR_LENGTH
) -> tuple[str, str | None]:
    """The message and the hint of an error for a client that reads them
    apart (a tool answer), each with URIs and provider keys redacted and the
    length bounded, as `public_text` does for the two together."""
    hint = error.beanie_hint
    return (
        scrub_public_text(error.message, max_length=max_length),
        scrub_public_text(hint, max_length=max_length) if hint else None,
    )


def log_text(text: str) -> str:
    """Text that is not the operator's (a collection name, a path) as it is
    put in a line of a log: a control character becomes its escape (`\\x1b`,
    `\\n`), so it cannot forge or hide a line."""
    return "".join(
        char
        if char.isprintable()
        else char.encode("unicode_escape").decode("ascii")
        for char in text
    )


def public_text(
    error: BaseException, *, max_length: int = MAX_PUBLIC_ERROR_LENGTH
) -> str:
    """Safe error text for a client: with hint for BeanieError, with URIs and
    provider keys redacted and length bounded."""
    raw = with_hint(error) if isinstance(error, BeanieError) else str(error)
    return scrub_public_text(raw, max_length=max_length)


def validation_line(item: ErrorDetails) -> str:
    """One problem of a validation: the place and pydantic's own message,
    never the value that was refused (a value may be a secret). The one
    wording for every place that lists the problems of a document."""
    place = ".".join(str(part) for part in item["loc"]) or "the document"
    return f"{place}: {item['msg']}"


DATABASE_FAILED = "database_failed"
"""The `beanie_code` of the error that says the database failed or refused."""


DUPLICATE_KEY_CODE = 11000
"""The code of the server for a value that a unique index already holds."""


def database_error_text(error: BaseException) -> str:
    """
    A short fixed text for a driver error, safe to show to a client.

    The driver's own message can hold server addresses, replica set members
    and, for authorization errors, the whole command with its filter. So only
    the kind and, when the server gave one, the code name are shown; the full
    text stays in the exception (its chain) and the log of the database, never
    in the audit event.
    """
    name = None
    code = None
    if isinstance(error, OperationFailure):
        code = error.code
        if isinstance(error.details, dict):
            name = error.details.get("codeName")
    if isinstance(error, DuplicateKeyError):
        name = name or "DuplicateKey"
    elif isinstance(error, BulkWriteError) and isinstance(error.details, dict):
        # a bulk write answers one code for the whole batch (65); a refused
        # document says its own; only a batch that was refused for duplicate
        # keys alone is said as one
        refused = error.details.get("writeErrors") or [{}]
        if all(item.get("code") == DUPLICATE_KEY_CODE for item in refused):
            name, code = "DuplicateKey", DUPLICATE_KEY_CODE
    kind = name or type(error).__name__
    suffix = f", code {code}" if code is not None else ""
    return f"the database refused the request ({kind}{suffix})"
