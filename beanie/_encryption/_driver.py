"""The driver explicit encryption: `MongoExplicit()`.

libmongocrypt (through pymongocrypt) seals the value with a data key of a key
vault collection in the database of the model. Beanie owns the vault: a data
key per key name ("Model.field" or the pinned name), wrapped by the local KMS
key that is derived from `Keys(root=...)`, so nothing but the root has to be
kept outside the database. The state machine of libmongocrypt is run in the
write and read paths, which are synchronous, so the data keys are loaded
once at init and served from memory (`_Memory`): no call to the server is
made while a value is sealed or opened.

The stored value is the Binary subtype 6 of the driver. The driver does not
bind a value to its field, so Beanie seals `{"c": "Model.field", "v": value}`
and checks the context after opening: a value moved to another field is a
StoredDataError.
"""

import threading
from collections.abc import Iterable, Iterator
from typing import TYPE_CHECKING, Any

import bson
from bson import Binary
from bson.binary import UuidRepresentation
from bson.codec_options import CodecOptions
from pymongo.errors import DuplicateKeyError, PyMongoError

from beanie._encryption._keys import SALT
from beanie._odm.fields.encrypted import Keys
from beanie._optional import require
from beanie.exceptions import (
    InitError,
    StateError,
    StoredDataError,
)

if TYPE_CHECKING:
    from pymongo.asynchronous.collection import AsyncCollection

VAULT = "__keyVault"
CONTENTION = 8  # the server default: the contention of every QE field
LOCAL_KEY_SIZE = 96  # the size libmongocrypt takes for the local KMS key
# the ids of the data keys stay Binary whatever uuidRepresentation the client
# has: libmongocrypt gets the documents as they are stored
_RAW_UUIDS: CodecOptions[dict[str, Any]] = CodecOptions(
    uuid_representation=UuidRepresentation.UNSPECIFIED
)
_RANDOM = "AEAD_AES_256_CBC_HMAC_SHA_512-Random"


def local_key(keys: Keys) -> bytes:
    """The local KMS key: 96 bytes of the root, derived apart from every
    key of the own backend (another context)."""
    hashes = require(
        "cryptography.hazmat.primitives.hashes", extra="encryption"
    )
    HKDF = require(
        "cryptography.hazmat.primitives.kdf.hkdf", extra="encryption"
    ).HKDF
    return HKDF(
        algorithm=hashes.SHA256(),
        length=LOCAL_KEY_SIZE,
        salt=SALT,
        info=b"mongodb-local-kms",
    ).derive(keys.root.reveal())


def _names_of(filter_doc: dict[str, Any]) -> tuple[set[Any], set[str]]:
    """The ids and the alternate names a key request of libmongocrypt asks
    for: `{"$or": [{"_id": {"$in": [...]}}, {"keyAltNames": {"$in": [...]}}]}`."""
    ids: set[Any] = set()
    names: set[str] = set()
    for part in filter_doc.get("$or", [filter_doc]):
        if "_id" in part:
            ids.update(part["_id"].get("$in", []))
        if "keyAltNames" in part:
            wanted = part["keyAltNames"]
            names.update(
                wanted.get("$in", []) if isinstance(wanted, dict) else [wanted]
            )
    return ids, names


def _callback_class() -> Any:
    MongoCryptCallback: Any = require(
        "pymongocrypt.synchronous.state_machine", extra="encryption"
    ).MongoCryptCallback

    class _Memory(MongoCryptCallback):
        """What libmongocrypt asks the client for, answered from memory:
        the key documents loaded from the vault. A local key needs no KMS
        call, and Beanie asks for no schema or marking."""

        def __init__(self) -> None:
            self.documents: list[dict[str, Any]] = []
            self.created: list[dict[str, Any]] = []

        def kms_request(self, kms_context: Any) -> None:
            raise StateError(
                "the driver encryption asked for a KMS call",
                hint="Only the local KMS provider is used.",
            )

        def collection_info(self, database: str, filter: bytes) -> None:
            return None

        def mark_command(self, database: str, cmd: bytes) -> bytes:
            raise StateError(
                "the driver encryption asked for a marking",
                hint="Only explicit encryption is used.",
            )

        def fetch_keys(self, filter: bytes) -> Iterator[bytes]:
            ids, names = _names_of(bson.decode(filter))
            for document in self.documents:
                if document["_id"] in ids or names & set(
                    document.get("keyAltNames", ())
                ):
                    yield bson.encode(document)

        def insert_data_key(self, data_key: bytes) -> Any:
            document = bson.decode(data_key)
            self.created.append(document)
            return document["_id"]

        def bson_encode(self, doc: Any) -> bytes:
            return bson.encode(doc)

        def close(self) -> None:
            return None

    return _Memory


class DriverBackend:
    """The sealing and opening of the `MongoExplicit` fields of one database
    (one vault)."""

    def __init__(self, keys: Keys) -> None:
        MongoCryptOptions = require(
            "pymongocrypt.options", extra="encryption"
        ).MongoCryptOptions
        ExplicitEncrypter = require(
            "pymongocrypt.synchronous.explicit_encrypter", extra="encryption"
        ).ExplicitEncrypter
        self._crypt_error: type[Exception] = require(
            "pymongocrypt.errors", extra="encryption"
        ).MongoCryptError
        self._memory = _callback_class()()
        self._lock = threading.Lock()
        self._encrypter = ExplicitEncrypter(
            self._memory,
            MongoCryptOptions({"local": {"key": local_key(keys)}}),
        )

    async def load(
        self, vault: "AsyncCollection[Any]", names: Iterable[str]
    ) -> None:
        """Read the data keys of `names` from the vault and make the ones
        that are not there (two starts at once make one: the unique index
        of the alternate names refuses the second, which reads the first)."""
        vault = vault.with_options(codec_options=_RAW_UUIDS)
        await vault.create_index(
            "keyAltNames",
            unique=True,
            name="keyAltNames_1",
            partialFilterExpression={"keyAltNames": {"$exists": True}},
        )
        for name in sorted(set(names)):
            document = await vault.find_one({"keyAltNames": name})
            if document is None:
                document = await self._make(vault, name)
            self._memory.documents.append(document)

    async def _make(
        self, vault: "AsyncCollection[Any]", name: str
    ) -> dict[str, Any]:
        self._memory.created.clear()
        self._encrypter.create_data_key("local", key_alt_names=[name])
        made = self._memory.created[-1]
        try:
            await vault.insert_one(made)
        except DuplicateKeyError:
            found = await vault.find_one({"keyAltNames": name})
            if found is None:
                raise
            return found
        return made

    def seal(self, key_name: str, context: str, value: Any) -> Binary:
        """The ciphertext of one value of the field `context`."""
        plain = bson.encode({"v": {"c": context, "v": value}})
        try:
            sealed = bson.decode(
                self._encrypter.encrypt(plain, _RANDOM, key_alt_name=key_name)
            )["v"]
        except self._crypt_error:
            raise StateError(
                f"{context} cannot be encrypted: the data key {key_name} "
                "cannot be opened with these keys",
                hint="Check that keys=Keys(root=...) is the root the data "
                "keys of the key vault were made with.",
            ) from None
        return Binary(bytes(sealed), 6)

    def check_key(self, name: str) -> None:
        """Open the data key of `name` with the keys of this backend: a
        StateError that says the root is wrong when it cannot be opened."""
        self.seal(name, "check", 0)

    def key_id(self, name: str) -> Any:
        """The `_id` of the data key of `name` (it goes into the
        `encryptedFields` of a Queryable Encryption collection)."""
        for document in self._memory.documents:
            if name in document.get("keyAltNames", ()):
                return document["_id"]
        raise StateError(
            f"the data key {name} was not loaded",
            hint="Call init_beanie(..., keys=Keys(root=...)) with the model.",
        )

    def queryable(
        self,
        key_name: str,
        document: dict[str, Any],
        algorithm: str,
        options: dict[str, Any],
    ) -> Any:
        """The driver's answer for one value of a Queryable Encryption
        field: the stored payload (algorithm Indexed or Range), a query
        payload (`query_type` in `options`) or an encrypted expression
        (`is_expression`). `document` is `{"v": value}`."""
        try:
            sealed = self._encrypter.encrypt(
                bson.encode(document),
                algorithm,
                key_id=bytes(self.key_id(key_name)),
                contention_factor=CONTENTION,
                **options,
            )
        except self._crypt_error:
            raise StateError(
                f"libmongocrypt refused a value of {key_name}",
                hint="The value is outside the bounds of the field or not "
                "of its type; or the keys are not the ones of the key "
                "vault.",
            ) from None
        except OverflowError:
            raise StateError(
                f"a value of {key_name} does not fit 64 bits",
                hint="Keep the value inside the bounds of the field.",
            ) from None
        return bson.decode(sealed)["v"]

    def unseal(self, where: str, field: str, context: str, stored: Any) -> Any:
        """The value of a ciphertext, or a StoredDataError that does not
        hold the value."""
        if not (isinstance(stored, Binary) and stored.subtype == 6):
            raise StoredDataError(
                f"{where} is not stored as driver ciphertext",
                hint="The value was written outside Beanie, before the "
                "field was encrypted, or with another algorithm: migrate it.",
                field=field,
            )
        try:
            opened = bson.decode(
                self._encrypter.decrypt(bson.encode({"v": stored}))
            )["v"]
        except self._crypt_error:
            raise StoredDataError(
                f"{where} cannot be decrypted with these keys",
                hint="Check that keys=Keys(root=...) is the root the data "
                "was written with.",
                field=field,
            ) from None
        return unwrap_context(where, field, context, opened)


def unwrap_context(where: str, field: str, context: str, opened: Any) -> Any:
    """Verify the field context inside a decrypted driver payload and return its value."""
    if not isinstance(opened, dict) or opened.get("c") != context:
        raise StoredDataError(
            f"{where} holds the value of another field",
            hint="A stored value was copied from one field to another.",
            field=field,
        )
    return opened["v"]


async def start(
    keys: Keys, vault: "AsyncCollection[Any]", names: Iterable[str]
) -> DriverBackend:
    """A backend whose data keys are loaded (and made) in `vault`."""
    backend = DriverBackend(keys)
    try:
        await backend.load(vault, names)
    except PyMongoError as error:
        raise InitError(
            f"the key vault {vault.full_name} could not be read or written",
            hint="Beanie keeps the data keys of MongoExplicit fields in the "
            f"collection {VAULT} of the database: it needs the right to "
            "create it, its index and to insert into it. A client with "
            "auto_encryption_opts must be built with "
            "bypass_query_analysis=True, else the driver looks for "
            "mongocryptd.",
        ) from error
    return backend
