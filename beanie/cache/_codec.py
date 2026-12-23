from enum import StrEnum
from typing import Any

import bson
from bson import CodecOptions

from beanie._wire import wire


@wire("cache")
class EntryKey(StrEnum):
    """The two keys of the BSON document that a network backend stores for
    an entry: the cached result and the version of its scope. Another
    application instance (also an older one) reads them."""

    VALUE = "v"
    VERSION = "ver"


@wire("cache")
class KeyPart(StrEnum):
    """The last part of the key that holds the version of a scope
    (`{namespace:scope}:version`)."""

    VERSION = "version"


def encode_value(
    value: Any, version: str, codec_options: CodecOptions
) -> bytes | None:
    """
    BSON-encode a cached query result together with the version of its scope
    it was stored under, or return None if the value is not one.

    Query results reach the cache as raw pymongo documents: a dict (single
    result) or a list of dicts. Anything else, such as an already-parsed
    model produced by `fetch_links`, is deliberately not serialized -
    network backends never use pickle, since a compromised cache server
    would then be able to run code in every application instance.
    """
    if not isinstance(value, (dict, list)):
        return None
    return bson.encode(
        {EntryKey.VALUE: value, EntryKey.VERSION: version},
        codec_options=codec_options,
    )


def decode_value(raw: bytes, codec_options: CodecOptions) -> tuple[Any, str]:
    """
    The stored result and the version it was stored under. The options are
    those of the collection the result came from, so it comes out as the
    driver gave it (time zones, UUID representation, document class).
    """
    entry = bson.decode(raw, codec_options=codec_options)
    return entry[EntryKey.VALUE], entry[EntryKey.VERSION]
