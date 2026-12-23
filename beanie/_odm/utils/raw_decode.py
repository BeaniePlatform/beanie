"""Reading documents as raw BSON and building the final types natively.

Normal reading is `bson.decode` (pymongo) followed by validation, which then
converts a `bson.Decimal128` to a `Decimal` and copies a `bson.ObjectId`
into a `BeanieObjectId` value by value. Here the cursor hands over the raw
bytes of each document and `beanie_core.Decoder` builds those two types
directly, in the places a plan names, so the intermediate objects and the
conversions in validation are not needed.

The plan is built from Pydantic's core schema by the shared walker in
`beanie._odm.utils.stored_walk` (`native_plan`), so `Decimal`,
`DecimalAnnotation`, `BeanieObjectId`, aliases, forward references, nested
models, `TypedDict`s, dataclasses, and validator guards all follow one source
of truth.

The decoder builds the common BSON types itself, exactly as `bson.decode`
does in its default mode: a binary of subtype 0 is `bytes`, any other binary
(the UUID subtypes too, the default UUID representation is unspecified) is a
`bson.Binary`, a timestamp is a `bson.Timestamp`, a regular expression a
`bson.Regex` and JavaScript code a `bson.Code`, besides the types it had
before (double, string, document, array, ObjectId, boolean, datetime, null,
int32, int64, Decimal128).

Whatever the decoder does not handle falls back to `bson.decode` for that
document (producing the same result as the normal path). These are the cases
left:

- the rare types MinKey, MaxKey, Undefined, Symbol, DBPointer and JavaScript
  code with a scope;
- a datetime outside the range of Python (years below 1 or above 9999);
- a Decimal128 that is NaN, infinite or not canonical, where a `Decimal` is
  asked for;
- a DBRef with more keys than `$ref` and `$id`, a DBRef whose `$ref` is not a
  string, and a lone `$ref` or `$id`;
- bytes that are not well formed (truncated, a wrong length, bad UTF-8, a
  wrong inner length of the old binary subtype 2), which `bson.decode` then
  reports with its own error;
- nesting deeper than 100 levels.

A collection whose codec options are not the pymongo defaults does not use
this path at all.
"""

import datetime
import decimal
import weakref
from collections.abc import Callable
from typing import Any, cast

import bson
from bson.codec_options import CodecOptions
from bson.raw_bson import RawBSONDocument
from pydantic import BaseModel

from beanie._odm import binding
from beanie._odm.fields.object_id import BeanieObjectId
from beanie._odm.utils.class_cache import ClassCache
from beanie._odm.utils.core_loader import load_core
from beanie._odm.utils.stored_walk import native_plan

RAW_OPTIONS: CodecOptions[RawBSONDocument] = CodecOptions(
    document_class=RawBSONDocument
)

_NONE = object()  # "this class has no plan", cached as a value

_raw_collections: dict[int, tuple["weakref.ref[Any]", Any]] = {}


def plan_for(model: type[BaseModel]) -> Any:
    """The decoder plan of `model` (None when no place gains from one)."""
    return native_plan(model)


def _dbref_or_fallback(
    fallback: type[Exception],
) -> Callable[[Any, Any], bson.DBRef]:
    """Construct `bson.DBRef` only when `$ref` is a string; otherwise raise
    `fallback` so `RawDecoder` delegates to `bson.decode`, which keeps the
    subdocument as a plain `dict`."""

    def build(collection: Any, id: Any) -> bson.DBRef:
        if not isinstance(collection, str):
            raise fallback()
        return bson.DBRef(collection, id)

    return build


def _classes(fallback: type[Exception]) -> dict[str, Any]:
    return {
        "object_id": bson.ObjectId,
        "typed_object_id": BeanieObjectId,
        "decimal": decimal.Decimal,
        "decimal128_from_bid": bson.Decimal128.from_bid,
        "datetime": datetime.datetime,
        "dbref": _dbref_or_fallback(fallback),
        "int64": bson.Int64,
        # the common types the decoder builds itself
        "binary": bson.Binary,
        "timestamp": bson.Timestamp,
        "regex": bson.Regex,
        "code": bson.Code,
    }


class RawDecoder:
    """The native decoder of one model, with the fallback to `bson.decode`."""

    __slots__ = ("_decode", "_fallback")

    def __init__(self, plan: Any) -> None:
        core = load_core()
        self._fallback = core.DecodeFallback
        self._decode = core.Decoder(plan, _classes(self._fallback)).decode

    def __call__(self, document: Any) -> dict[str, Any]:
        data = bytes(document.raw)
        try:
            return cast(dict[str, Any], self._decode(data))
        except self._fallback:
            return cast(dict[str, Any], bson.decode(data))


# The decoder (or `_NONE`) of each class
_decoders: ClassCache[object] = ClassCache()


def _family_agrees(model: type[BaseModel], plan: Any) -> bool:
    """Whether every class below `model` would be read by a plan that holds
    the places of this one. A read of a root with its children decodes the
    rows of the children by the plan of the root, so a child with a validator
    that sees the converted value, or with another type for a field the plan
    names, would be given something else than a read of the child itself
    gives it. A child that plans more places is fine: those are
    converted by validation, to the same value."""
    for child in binding.family_of(model).children.values():
        theirs = plan_for(child)
        if theirs is None:
            return False
        for key, place in plan[1].items():
            if theirs[1].get(key) != place:
                return False
    return True


def decoder_for(model: Any) -> RawDecoder | None:
    """The raw decoder for `model`, or None when the model has no place a
    plan could help or is not a plain pydantic model."""
    cached = _decoders.get(model)
    if cached is not None:
        return None if cached is _NONE else cast(RawDecoder, cached)
    decoder: RawDecoder | None = None
    if isinstance(model, type) and issubclass(model, BaseModel):
        plan = plan_for(model)
        if plan is not None and _family_agrees(model, plan):
            decoder = RawDecoder(plan)
    _decoders.put(model, _NONE if decoder is None else decoder)
    return decoder


def reset_raw_decoder(model: Any) -> None:
    """Forget the stored decoder of `model` (its fields or settings changed)."""
    _decoders.forget(model)


def codec_options_allow_raw(collection: Any) -> bool:
    """Only the pymongo default codec options are reproduced natively."""
    return bool(collection.codec_options == bson.DEFAULT_CODEC_OPTIONS)


def raw_decoder_for_read(
    model: Any, collection: Any, cache_usable: bool
) -> RawDecoder | None:
    """The decoder a read of `model` from `collection` may use, or None for
    the normal path. A read that may go through the cache stays on the normal
    path: the cache stores what bson.decode gives."""
    if cache_usable or model is None:
        return None
    decoder = decoder_for(model)
    if decoder is None or not codec_options_allow_raw(collection):
        return None
    return decoder


def raw_collection(collection: Any) -> Any:
    """The same collection, returning `RawBSONDocument` objects.

    Kept per collection object, not per name: pymongo calls two collection
    objects equal when database and name are equal, also when they belong to
    different clients, and the raw one must stay on the client of its own.
    """
    key = id(collection)
    entry = _raw_collections.get(key)
    if entry is not None and entry[0]() is collection:
        return entry[1]
    raw = collection.with_options(codec_options=RAW_OPTIONS)

    def forget(reference: "weakref.ref[Any]") -> None:
        current = _raw_collections.get(key)
        if current is not None and current[0] is reference:
            del _raw_collections[key]

    _raw_collections[key] = (weakref.ref(collection, forget), raw)
    return raw


__all__ = [
    "RAW_OPTIONS",
    "RawDecoder",
    "codec_options_allow_raw",
    "decoder_for",
    "plan_for",
    "raw_decoder_for_read",
    "raw_collection",
    "reset_raw_decoder",
]
