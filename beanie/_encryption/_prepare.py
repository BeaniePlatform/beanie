"""What `init_beanie(keys=...)` does for the encrypted fields: refuse what is
not supported, register the keys, prove that the fields really are encrypted
(a probe through the production functions of the write and the read path) and
that the values already stored can be read with these keys."""

from __future__ import annotations

import secrets
from collections.abc import Iterable
from typing import TYPE_CHECKING, Any

from bson import Binary
from pymongo.encryption_options import AutoEncryptionOpts
from pymongo.errors import PyMongoError

from beanie._encryption import _rows
from beanie._encryption._client import client_encryption_options
from beanie._encryption._driver import VAULT, DriverBackend
from beanie._encryption._driver import start as start_driver
from beanie._encryption._queryable import (
    check_collection,
    check_place,
    make_collection,
    probe_of,
)
from beanie._odm.fields.encrypted import (
    Keys,
    MongoAutomatic,
    MongoExplicit,
    MongoQueryable,
)
from beanie.exceptions import (
    InitError,
    ModelError,
    NoKeysError,
    StateError,
    StoredDataError,
)
from beanie.exceptions._core import NO_KEYS_HINT

if TYPE_CHECKING:
    from pymongo.asynchronous.database import AsyncDatabase

    from beanie.documents import Document


def _models_with_fields(
    models: Iterable[type[Document]],
) -> list[type[Document]]:
    found = []
    for model in models:
        plan = _rows.plan_of(model)
        if plan.places or plan.nested:
            found.append(model)
    return found


def check_models(
    models: Iterable[type[Document]], keys: Keys | None
) -> list[type[Document]]:
    """The models that have an encrypted field, after the refusals that need
    no database."""
    found = _models_with_fields(models)
    for model in found:
        nested = _rows.plan_of(model).nested
        if nested:
            raise ModelError(
                f"{model.__name__}: the encrypted field '{nested[0]}' is "
                "below the top level of the document",
                hint="Put the encrypted field directly in the Document in "
                "this version.",
            )
    for model in found:
        for place in _rows.plan_of(model).places:
            if isinstance(place.marker.algorithm, MongoQueryable):
                check_place(place)
    needing = [m for m in found if _rows.plan_of(m).sealed]
    if needing and keys is None:
        names = ", ".join(sorted(m.__name__ for m in needing))
        raise NoKeysError(
            f"{names} has encrypted fields, but init_beanie was given no keys",
            hint=NO_KEYS_HINT,
        )
    return found


def _prove_queryable(model: type[Document], place: _rows.Place) -> None:
    """A queryable value cannot be opened here (the driver decrypts what it
    reads), so the probe is a value of the field that must come out as a
    payload of the driver and not as the plain value."""
    try:
        _rows.check_driver_key(model, place)
        sealed = _rows.seal_value(model, place, probe_of(place))
    except StateError as error:
        raise InitError(
            f"{place.owner}.{place.field} cannot be encrypted "
            f"({error.message})",
            hint=error.beanie_hint,
        ) from None
    if not (isinstance(sealed, Binary) and sealed.subtype == 6):
        raise InitError(
            f"{place.owner}.{place.field} is not encrypted: the stored form "
            "of a probe value is not a payload of the driver",
            hint="This is a fault of the encryption set-up; do not write "
            "data and report it.",
        )


def prove(model: type[Document]) -> None:
    """A probe through `encrypt_row` and `decrypt_row`: the stored form must
    not hold the plain value and must give it back."""
    plan = _rows.plan_of(model)
    for place in plan.sealed:
        if isinstance(place.marker.algorithm, MongoQueryable):
            _prove_queryable(model, place)
            continue
        probe = "beanie-probe-" + secrets.token_hex(8)
        row = {place.stored: probe}
        try:
            sealed = _rows.encrypt_row(model, dict(row))[place.stored]
        except StateError as error:
            raise InitError(
                f"{place.owner}.{place.field} cannot be encrypted "
                f"({error.message})",
                hint=error.beanie_hint,
            ) from None
        if not isinstance(sealed, Binary) or probe.encode() in bytes(sealed):
            raise InitError(
                f"{place.owner}.{place.field} is not encrypted: the stored "
                "form of a probe value holds the plain value",
                hint="This is a fault of the encryption set-up; do not "
                "write data and report it.",
            )
        try:
            back = _rows.decrypt_row(model, {place.stored: sealed})
        except StoredDataError:
            back = {}
        if back.get(place.stored) != probe:
            raise InitError(
                f"{place.owner}.{place.field}: a probe value did not come "
                "back from the encryption",
                hint="Check the keys and report this if they are right.",
            )


async def check_stored(model: type[Document]) -> None:
    """The values already in the collection: each encrypted field of one
    stored row must be an envelope that these keys open."""
    for place in _rows.plan_of(model).opened:
        row = await model.get_pymongo_collection().find_one(
            {place.stored: {"$ne": None}}, {place.stored: 1}
        )
        if row is None:
            continue
        try:
            _rows.open_value(model, place, row[place.stored])
        except StoredDataError as error:
            raise InitError(
                f"{place.owner}.{place.field}: a stored value cannot be "
                f"read with these keys ({error.message})",
                hint="Check that keys=Keys(root=...) is the root the data "
                "was written with, and that the field was encrypted when "
                "the data was written.",
            ) from None


async def is_enterprise(database: AsyncDatabase[Any]) -> bool:
    """Whether the server is Enterprise or Atlas (both report the module
    `enterprise` in buildInfo): the automatic encryption of the driver needs
    mongocryptd or the shared library, which the Community server lacks."""
    try:
        info = await database.command("buildInfo")
    except PyMongoError as error:
        raise InitError(
            "the server could not be asked whether it is Enterprise or "
            f"Atlas (buildInfo failed: {type(error).__name__})",
            hint="A MongoAutomatic field needs that answer: give the user "
            "of the client the right to run buildInfo.",
        ) from error
    return "enterprise" in info.get("modules", ())


def client_options(
    models: Iterable[type[Document] | Any],
    keys: Keys | None,
    database_name: str | None,
) -> AutoEncryptionOpts | None:
    """The options of the client that Beanie makes from a connection string
    when a model has a queryable field: the local key derived from the root,
    the key vault of the database, and no query analysis (Beanie makes the
    payloads itself). None when no model needs them."""
    if keys is None or database_name is None:
        return None
    if not any(
        isinstance(model, type) and _rows.has_queryable(model)
        for model in models
    ):
        return None
    return client_encryption_options(keys, database_name)


async def check_automatic(models: Iterable[type[Document]]) -> None:
    """The models with a `MongoAutomatic` or a `MongoQueryable` field: the
    client must be built with `auto_encryption_opts` (the driver encrypts
    the first, and decrypts what it reads of the second), and for the first
    the server must be able to use it."""
    checked: dict[tuple[int, str], bool] = {}
    for model in models:
        places = [
            place
            for place in _rows.plan_of(model).places
            if isinstance(
                place.marker.algorithm, MongoAutomatic | MongoQueryable
            )
        ]
        if not places:
            continue
        place = places[0]
        where = f"{place.owner}.{place.field}"
        kind = type(place.marker.algorithm).__name__
        database = model.get_pymongo_database()
        if database.client.options.auto_encryption_opts is None:
            hint = (
                _CLIENT_HINT.format(database=database.name)
                if isinstance(place.marker.algorithm, MongoQueryable)
                else (
                    "Build the client with "
                    "AsyncMongoClient(url, auto_encryption_opts="
                    "AutoEncryptionOpts(...)) and pass its database to "
                    "init_beanie. For a MongoAutomatic field the driver "
                    "encrypts and Beanie only marks the field."
                )
            )
            raise InitError(
                f"{where} is a {kind} field, but the client was made "
                "without auto_encryption_opts",
                hint=hint,
            )
        if not any(
            isinstance(p.marker.algorithm, MongoAutomatic) for p in places
        ):
            continue
        token = (id(database.client), database.name)
        if token not in checked:
            checked[token] = await is_enterprise(database)
        if not checked[token]:
            raise InitError(
                f"{where} is a MongoAutomatic field, but the server is not "
                "Enterprise or Atlas: the automatic encryption of the "
                "driver needs one of them",
                hint="Use Encrypted(AesGcm256()) (own backend, any server) "
                "or Encrypted(MongoExplicit()) (driver explicit, any "
                "server) instead.",
            )


def _database_of(model: type[Document]) -> str:
    return model.get_pymongo_database().name


def _driver_names(model: type[Document]) -> list[str]:
    return [
        place.key_name
        for place in _rows.plan_of(model).places
        if isinstance(place.marker.algorithm, MongoExplicit | MongoQueryable)
    ]


async def _driver_backends(
    models: Iterable[type[Document]], keys: Keys
) -> dict[str, DriverBackend]:
    """One backend for each database that holds a `MongoExplicit` field,
    with the data keys of all its models loaded from its key vault."""
    names: dict[str, set[str]] = {}
    where: dict[str, type[Document]] = {}
    for model in models:
        wanted = _driver_names(model)
        if wanted:
            database = _database_of(model)
            names.setdefault(database, set()).update(wanted)
            where.setdefault(database, model)
    return {
        database: await start_driver(
            keys, where[database].get_pymongo_database()[VAULT], wanted
        )
        for database, wanted in names.items()
    }


async def _queryable_collections(
    models: Iterable[type[Document]], backends: dict[str, DriverBackend]
) -> None:
    """The collections of the models with queryable fields: all of them are
    checked first, and only then the missing ones are made, so a refusal
    leaves nothing half made. Models of one family share a collection: it
    is made for the queryable fields of all of them."""
    groups: dict[tuple[str, str], tuple[type[Document], dict[str, Any]]] = {}
    for model in models:
        places = [
            place
            for place in _rows.plan_of(model).places
            if isinstance(place.marker.algorithm, MongoQueryable)
        ]
        if not places:
            continue
        key = (_database_of(model), model.get_pymongo_collection().name)
        _, merged = groups.setdefault(key, (model, {}))
        for place in places:
            other = merged.setdefault(place.stored, place)
            if (
                other.marker != place.marker
                or other.key_name != place.key_name
            ):
                raise InitError(
                    f"{place.owner}.{place.field}: two models of the "
                    f"collection {key[1]} declare it differently",
                    hint="Give the field the same Encrypted(...) in every "
                    "model of the family.",
                )
    todo = []
    for (database, _), (model, merged) in groups.items():
        wanted = await check_collection(
            model, list(merged.values()), backends[database]
        )
        if wanted is not None:
            todo.append((model, wanted))
    for model, wanted in todo:
        await make_collection(model, wanted)


async def _check_clients(models: Iterable[type[Document]]) -> None:
    """The collections of queryable models exist now: one probe row is
    written and read back with each client. A client that is not built for
    them (no auto_encryption_opts, another key or key vault, no
    bypass_query_analysis) cannot read it, and a search would find nothing
    without a word, so it is refused here. Pymongo gives no public view of
    the options of a client, so the proof is a round trip."""
    checked: set[tuple[int, str, str]] = set()
    for model in models:
        places = [
            place
            for place in _rows.plan_of(model).places
            if isinstance(place.marker.algorithm, MongoQueryable)
        ]
        if not places:
            continue
        collection = model.get_pymongo_collection()
        database = model.get_pymongo_database()
        token = (id(database.client), database.name, collection.name)
        if token in checked:
            continue
        checked.add(token)
        place = places[0]
        probe = probe_of(place)
        row = _rows.encrypt_row(model, {place.stored: probe})
        try:
            written = await collection.insert_one(row)
            try:
                found = await collection.find_one(
                    _rows.encrypt_filter(model, {place.stored: probe})
                )
            finally:
                await collection.delete_one({"_id": written.inserted_id})
        except PyMongoError as error:
            raise InitError(
                f"{place.owner}.{place.field}: the client cannot read the "
                f"encrypted fields of {database.name}.{collection.name} "
                f"({type(error).__name__})",
                hint=_CLIENT_HINT.format(database=database.name),
            ) from error
        if found is None or isinstance(found.get(place.stored), Binary):
            raise InitError(
                f"{place.owner}.{place.field}: the client does not decrypt "
                f"what it reads of {database.name}.{collection.name}, so a "
                "search would find nothing",
                hint=_CLIENT_HINT.format(database=database.name),
            )


_CLIENT_HINT = (
    "A suggested setup: AsyncMongoClient(url, auto_encryption_opts="
    "client_encryption_options(keys, '{database}')) with "
    "client_encryption_options from beanie.fields, or init_beanie("
    "connection_string=..., keys=...) and Beanie builds the client. With "
    "your own needs (TLS, login, pool, own KMS) build auto_encryption_opts "
    "yourself: init_beanie accepts the client when its local key is the one "
    "Beanie derives from keys=Keys(root=...), its key vault is "
    "'{database}.__keyVault', bypass_query_analysis is True and "
    "bypass_auto_encryption stays False."
)


async def prepare(
    models: Iterable[type[Document]], keys: Keys | None
) -> list[type[Document]]:
    """Everything above, in order. Returns the models that were registered."""
    found = check_models(models, keys)
    await check_automatic(found)
    if keys is None:
        return []
    try:
        backends = await _driver_backends(found, keys)
        for model in found:
            driver = backends.get(_database_of(model))
            auto_decrypt = (
                model.get_pymongo_database().client.options.auto_encryption_opts
                is not None
            )
            _rows.register(model, keys, driver, auto_decrypt=auto_decrypt)

        for model in found:
            prove(model)
            await check_stored(model)
        await _queryable_collections(found, backends)
        await _check_clients(found)
    except BaseException:
        for model in found:
            _rows.forget(model)
        raise
    return found
