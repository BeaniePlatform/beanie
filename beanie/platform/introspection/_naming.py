"""
Turning collection names and document keys into valid Python identifiers.

Everything here is deterministic and independent of input order, so the
same database always yields the same generated names.
"""

from __future__ import annotations

import keyword
import re
import unicodedata
from collections.abc import Collection, Iterable
from dataclasses import dataclass
from enum import Enum
from functools import cache

_CAMEL_1 = re.compile(r"(.)([A-Z][a-z]+)")
_CAMEL_2 = re.compile(r"([a-z0-9])([A-Z])")
_FALLBACK_CLASS = "Collection"
_FALLBACK_FIELD = "field"
# enum.Enum refuses `mro` as a member name, and the others would hide an
# attribute of Enum or str (a member called `name` or `title`)
ENUM_RESERVED = frozenset({"mro", "name", "value", *dir(Enum), *dir(str)})


def _clean(text: str) -> str:
    """
    Text with every run of characters a name cannot hold turned into "_".

    A character is kept when Python accepts it inside an identifier, so
    letters of any alphabet stay but "x²" (a superscript, which a word
    character pattern matches and identifiers do not allow) does not.
    """
    out: list[str] = []
    # Python reads an identifier in NFKC, so two names equal after it are one
    for char in unicodedata.normalize("NFKC", text):
        if ("a" + char).isidentifier():
            out.append(char)
        elif not out or out[-1] != "_":
            out.append("_")
    return "".join(out)


@dataclass(frozen=True, slots=True)
class FieldName:
    """A Python attribute name and, when it differs from the key, the alias."""

    name: str
    alias: str | None = None


def class_name(collection: str) -> str:
    """PascalCase class name for a collection name."""
    chunks = [chunk for chunk in _clean(collection).split("_") if chunk]
    name = "".join(chunk[0].upper() + chunk[1:] for chunk in chunks)
    if not name:
        return _FALLBACK_CLASS
    if name[0].isdigit():
        name = _FALLBACK_CLASS + name
    if not name.isidentifier():
        return _FALLBACK_CLASS
    if keyword.iskeyword(name):
        name += "_"
    return name


def assign_class_names(
    collections: Iterable[str], reserved: Collection[str] = ()
) -> dict[str, str]:
    """Map every collection to a unique class name, deterministically."""
    taken = set(reserved)
    result: dict[str, str] = {}
    for collection in sorted(set(collections)):
        base = class_name(collection)
        candidate = base
        counter = 2
        while candidate in taken:
            candidate = f"{base}{counter}"
            counter += 1
        taken.add(candidate)
        result[collection] = candidate
    return result


@cache
def reserved_field_names() -> frozenset[str]:
    """Names a generated field must not use: keywords and Document attributes."""
    from beanie.documents import Document

    names = set(keyword.kwlist)
    names.update(dir(Document))
    names.update(Document.model_fields)
    return frozenset(names)


def _snake(key: str) -> str:
    return _CAMEL_2.sub(r"\1_\2", _CAMEL_1.sub(r"\1_\2", key)).lower()


def _field_base(key: str, snake_case: bool, reserved: Collection[str]) -> str:
    text = unicodedata.normalize("NFKC", _snake(key) if snake_case else key)
    if text.isidentifier() and not text.startswith("_"):
        name = text
    else:
        name = _clean(text).lstrip("_")
        if not name:
            return _FALLBACK_FIELD
        if name[0].isdigit():
            name = "f_" + name
    if name.startswith("model_"):
        name = "f_" + name
    if name in reserved or keyword.iskeyword(name):
        name += "_"
    return name


def assign_field_names(
    keys: Iterable[str],
    *,
    reserved: Collection[str] = (),
    snake_case: bool = False,
) -> dict[str, FieldName]:
    """
    Map every document key to a unique, valid Python attribute name.

    A key that is already a valid, non-reserved identifier keeps its name
    (unless `snake_case` renames it). Anything else gets a sanitised name and
    the original key as alias. Collisions get numeric suffixes in sorted key
    order, so the result does not depend on the order keys were seen in.
    """
    forbidden = set(reserved_field_names()) | set(reserved)
    bases = {key: _field_base(key, snake_case, forbidden) for key in set(keys)}
    # Keys that keep their own name claim it first, so a key like "a_b" is
    # never pushed to "a_b_2" just because "a-b" sorts before it.
    ordered = sorted(bases, key=lambda key: (bases[key] != key, key))
    taken: set[str] = set()
    result: dict[str, FieldName] = {}
    for key in ordered:
        base = bases[key]
        candidate = base
        counter = 2
        while candidate in taken or candidate in forbidden:
            candidate = f"{base}_{counter}"
            counter += 1
        taken.add(candidate)
        result[key] = FieldName(candidate, None if candidate == key else key)
    return dict(sorted(result.items()))


def enum_member_names(values: Iterable[str]) -> dict[str, str]:
    """
    Map every enum value to a valid, unique member name.

    Used by the builder and by code generation so both name members alike.
    """
    used: set[str] = set()
    result: dict[str, str] = {}
    for value in sorted(set(values)):
        name = _clean(value)
        if not name or name[0].isdigit() or name.startswith("_"):
            name = "v_" + name.lstrip("_")
        if keyword.iskeyword(name) or name in ENUM_RESERVED:
            name += "_"
        candidate, counter = name, 2
        while candidate in used:
            candidate = f"{name}_{counter}"
            counter += 1
        used.add(candidate)
        result[value] = candidate
    return result
