"""The marker `Encrypted`.

    class Person(Document):
        password: Annotated[str, Encrypted(AesGcm256())]
        card: Annotated[str, Encrypted(AesSiv())]
        token: Annotated[str, Encrypted(ChaCha20Poly1305(), key="tokens")]

`Encrypted(...)` in `Annotated` is data: the algorithm and the pinned name of
the key. The value of such a field is a plain `Sensitive` of the
inner type with the mask `[redacted]` and the real value only through
`.reveal()`. The value does not know its marker: the marker is
read from the annotation by `sensitive_fields`, and the encryption plan is
built from it (`beanie._encryption._rows`), so every surface that hides a
Sensitive field hides this one.
"""

import dataclasses
import enum
from datetime import datetime
from typing import Annotated, Any

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    GetCoreSchemaHandler,
    Strict,
)
from pydantic_core import PydanticCustomError, core_schema

from beanie._odm.fields.sensitive_value import Sensitive
from beanie.exceptions import UsageError

MAX_KEY_NAME = 128
_INT64 = 2**63
MIN_ROOT = 32


class _Algorithm:
    """What every algorithm of the own backend has: a name, and no state, so
    two objects of one class are equal."""

    __slots__ = ()

    @property
    def name(self) -> str:
        """The name of the algorithm (the name of its class)."""
        return type(self).__name__

    def __eq__(self, other: object) -> bool:
        return type(self) is type(other)

    def __hash__(self) -> int:
        return hash(type(self))

    def __repr__(self) -> str:
        return f"{type(self).__name__}()"


class AesGcm256(_Algorithm):
    """AES-256-GCM: random, authenticated, the default."""

    __slots__ = ()


class ChaCha20Poly1305(_Algorithm):
    """ChaCha20-Poly1305: for machines with no hardware AES."""

    __slots__ = ()


class AesGcmSiv(_Algorithm):
    """AES-GCM-SIV: authenticated, a repeated nonce does not break it."""

    __slots__ = ()


class AesSiv(_Algorithm):
    """AES-SIV: deterministic, the same value gives the same ciphertext, so
    a search by equality is possible (and it shows which values are equal)."""

    __slots__ = ()


class MongoExplicit(_Algorithm):
    """The driver's explicit encryption (CSFLE, random): Beanie keeps the
    keys in a key vault of the database and libmongocrypt seals the value.
    It needs the extra `beanie[encryption]` and works on Community. The value
    cannot be searched."""

    __slots__ = ()


class MongoAutomatic(_Algorithm):
    """The automatic encryption of the driver: Beanie only marks the field.
    The client must be built with `auto_encryption_opts` (and the server is
    Enterprise or Atlas); the driver encrypts and decrypts, Beanie touches no
    value, so the field is searched and updated as the driver allows."""

    __slots__ = ()


class Search(enum.Enum):
    """The kind of search of a `MongoQueryable` field that is not a range."""

    EQUALITY = "equality"


class QueryRange:
    """The bounds of a range field: `QueryRange(0, 150)` (two ints or two
    datetimes). A value outside them cannot be stored, and the bounds cannot
    change once the collection is made."""

    __slots__ = ("max", "min")

    min: int | datetime
    max: int | datetime

    def __init__(self, min: int | datetime, max: int | datetime) -> None:
        if isinstance(min, datetime) and isinstance(max, datetime):
            if (min.tzinfo is None) != (max.tzinfo is None):
                raise UsageError(
                    "the two datetime bounds of a QueryRange must both be "
                    "naive or both be timezone-aware",
                    hint="Use either two naive or two timezone-aware datetimes.",
                )
            ordered = min < max
        elif (
            isinstance(min, int)
            and isinstance(max, int)
            and not isinstance(min, bool)
            and not isinstance(max, bool)
        ):
            if not (-_INT64 <= min < _INT64) or not (-_INT64 <= max < _INT64):
                raise UsageError(
                    "the bounds of a QueryRange are 64-bit ints at most",
                    hint="Use bounds inside -2**63 and 2**63.",
                )
            ordered = min < max
        else:
            raise UsageError(
                "the two bounds of a QueryRange are two ints or two datetimes",
                hint="Write QueryRange(0, 150) (for decimals, scale to ints) or "
                "QueryRange(datetime(2000, 1, 1), datetime(2100, 1, 1)).",
            )
        if not ordered:
            raise UsageError(
                "the low bound of a QueryRange is below its high bound",
                hint="Write QueryRange(low, high) with low < high.",
            )
        self.min = min
        self.max = max

    def __eq__(self, other: object) -> bool:
        return (
            isinstance(other, QueryRange)
            and self.min == other.min
            and self.max == other.max
        )

    def __hash__(self) -> int:
        return hash((QueryRange, self.min, self.max))

    def __repr__(self) -> str:
        return f"QueryRange(min={self.min!r}, max={self.max!r})"


class MongoQueryable(_Algorithm):
    """Explicit Queryable Encryption: Beanie makes the
    collection with `encryptedFields` from the model and seals the values and
    the query payloads. The field answers one kind of search:
    `MongoQueryable(Search.EQUALITY)` (`==`) or
    `MongoQueryable(QueryRange(0, 150))` (`==`, `<`, `<=`, `>`, `>=`)."""

    __slots__ = ("kind",)

    def __init__(self, kind: Search | QueryRange) -> None:
        if not isinstance(kind, Search | QueryRange):
            raise UsageError(
                "MongoQueryable takes the kind of search of the field",
                hint="Write MongoQueryable(Search.EQUALITY) or "
                "MongoQueryable(QueryRange(0, 150)).",
            )
        self.kind = kind

    def __eq__(self, other: object) -> bool:
        return isinstance(other, MongoQueryable) and self.kind == other.kind

    def __hash__(self) -> int:
        return hash((type(self), self.kind))

    def __repr__(self) -> str:
        return f"MongoQueryable({self.kind!r})"


def _check_key_name(key: object) -> None:
    if (
        not isinstance(key, str)
        or not key.strip()
        or len(key) > MAX_KEY_NAME
        or not key.isprintable()
    ):
        raise UsageError(
            "the name of a key is a short printable text",
            hint=f"Write a text of 1 to {MAX_KEY_NAME} characters, for "
            'example key="tokens".',
        )


@dataclasses.dataclass(frozen=True)
class Encrypted:
    """The marker of an encrypted field: `Annotated[str, Encrypted()]`.

    `algorithm` is an object of the own backend (`AesGcm256()` by default) or
    `MongoExplicit()` (the driver).
    `key` pins the name of the key; without it the name is `Model.field`.
    `public_key` is reserved for the write-only mode of 3.1.
    """

    algorithm: (
        AesGcm256
        | ChaCha20Poly1305
        | AesGcmSiv
        | AesSiv
        | MongoExplicit
        | MongoAutomatic
        | MongoQueryable
    ) = dataclasses.field(default_factory=AesGcm256)
    key: str | None = None
    public_key: bytes | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.algorithm, _Algorithm):
            raise UsageError(
                "the algorithm of Encrypted is an object such as AesGcm256()",
                hint="Write Encrypted(AesGcm256()): a class with the brackets, "
                "not a text and not the class itself.",
            )
        if self.key is not None:
            _check_key_name(self.key)
        if self.public_key is not None:
            raise UsageError(
                "a public key (write without read) is not supported yet",
                hint="Use a key of the own backend: Encrypted(AesGcm256()). "
                "The write-only mode comes in 3.1.",
            )

    def __get_pydantic_core_schema__(
        self, source: Any, handler: GetCoreSchemaHandler
    ) -> core_schema.CoreSchema:
        # the value is a plain `Sensitive` of the inner type; the marker is
        # read from the annotation by `sensitive_fields`
        schema = Sensitive.__get_pydantic_core_schema__(
            Sensitive[source], handler
        )
        # the JSON schema of the field is the one of a Sensitive field
        schema["metadata"] = {
            **(schema.get("metadata") or {}),
            "pydantic_js_functions": [Sensitive.__get_pydantic_json_schema__],
        }
        return schema


def _long_enough(root: Sensitive[bytes]) -> Sensitive[bytes]:
    if len(root.reveal()) < MIN_ROOT:
        raise PydanticCustomError(
            "root_too_short",
            "the root of the keys is at least 32 bytes; make one with "
            "secrets.token_bytes(32) or take it from a key service",
        )
    return root


class Keys(BaseModel):
    """The root every key of the encrypted fields is derived from:
    `init_beanie(..., keys=Keys(root=secret_bytes))`. The root is bytes of at
    least 32, for example `secrets.token_bytes(32)`; keep it out of the code
    and the database."""

    model_config = ConfigDict(
        frozen=True, strict=True, hide_input_in_errors=True
    )

    root: Annotated[
        Sensitive[Annotated[bytes, Strict()]], AfterValidator(_long_enough)
    ]


__all__ = [
    "AesGcm256",
    "AesGcmSiv",
    "AesSiv",
    "ChaCha20Poly1305",
    "Encrypted",
    "Keys",
    "MongoAutomatic",
    "MongoExplicit",
    "MongoQueryable",
    "QueryRange",
    "Search",
]
