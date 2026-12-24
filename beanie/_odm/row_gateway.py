"""The row gateway: the one place where a write reaches the driver.

A write of rows, by an object or by a query, needs the same few steps around
the driver call: the new revision for a model that has one (`revised`), the
free driver arguments of the caller checked (`wrapping_unknown_options`), the
call itself, and the reset of the cached results of the collection
(`invalidating`). They were written in each query class; they are written
here once, as plain functions of a `RowGateway` (a model and a database).

The gateway knows the storage rules of the model. It does not run hooks,
validation or state: those belong to the object (`write_call.py`) and a write
by query runs none of them. `beanie/embedding_worker.py` runs outside the ODM
document cache on its own token/vector PyMongo collections and writes directly
to the driver.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, cast

from bson import Binary
from pymongo import DeleteMany as DeleteManyPyMongo
from pymongo import DeleteOne as DeleteOnePyMongo
from pymongo import ReadPreference, ReturnDocument
from pymongo import ReplaceOne as ReplaceOnePyMongo
from pymongo import UpdateMany as UpdateManyPyMongo
from pymongo import UpdateOne as UpdateOnePyMongo
from pymongo.asynchronous.client_session import AsyncClientSession
from pymongo.errors import DuplicateKeyError

from beanie._encryption._rows import has_queryable_fields
from beanie._odm.cache import invalidating
from beanie._odm.database_context import collection_of
from beanie._odm.operators.find.comparison import id_filter
from beanie._odm.revision import (
    new_revision,
    revision_key_of,
    with_new_revision,
)
from beanie._odm.utils.driver_errors import key_pattern_of
from beanie._odm.utils.driver_options import wrapping_unknown_options
from beanie._odm.utils.encoder import Encoder
from beanie.exceptions import NotSupportedError

if TYPE_CHECKING:
    from pymongo.asynchronous.database import AsyncDatabase

    from beanie.documents import Document


def _unwritable_key(row: Mapping[str, Any]) -> str | None:
    """A top-level key of the row that an upsert cannot write: an update reads
    a dot as a path, refuses an empty name and reads `$` and `$[...]` as
    positional operators. Keys further down are values and are written as
    they are."""
    return next(
        (
            key
            for key in row
            if key in ("", "$") or "." in key or key.startswith("$[")
        ),
        None,
    )


@dataclass(frozen=True)
class RowGateway:
    """The writes of the rows of one model in one database (`None` is the
    current database)."""

    model: type["Document"]
    database: "AsyncDatabase | None" = None

    def revised(self, update: Mapping[str, Any]) -> Mapping[str, Any]:
        """`update` with the new revision for a model with `use_revision`
        (one uuid for the whole write); unchanged otherwise."""
        if not self.model.beanie_model.settings.use_revision:
            return update
        return cast(
            "Mapping[str, Any]",
            with_new_revision(
                update if isinstance(update, list) else dict(update),
                key=revision_key_of(self.model),
            ),
        )

    def with_revision(self, row: Mapping[str, Any]) -> dict[str, Any]:
        """A new row with the first revision of a model with `use_revision`
        (a row of a raw insert has none); unchanged otherwise. A row that
        has its own revision keeps it."""
        found = dict(row)
        if self.model.beanie_model.settings.use_revision:
            found.setdefault(
                revision_key_of(self.model), Binary.from_uuid(new_revision())
            )
        return found

    def _collection(self) -> Any:
        return collection_of(self.model, self.database)

    async def insert_one(
        self,
        row: Mapping[str, Any],
        *,
        session: AsyncClientSession | None,
        document_id: Any = None,
    ) -> Any:
        """insert_one, then the reset of the cache. `document_id` goes into
        the place of the error of the write."""
        return await invalidating(
            self.model,
            self._collection().insert_one(row, session=session),
            self.database,
            document_id,
        )

    async def stored_row(
        self,
        document_id: Any,
        *,
        session: AsyncClientSession | None,
        fields: Sequence[str] = (),
    ) -> Mapping[str, Any] | None:
        """The `_id` and the `fields` of the row with this `_id`, marked as
        deleted or not, or None. Read from the primary: a lagging secondary
        would not know a row that was just written."""
        encoder = Encoder(
            custom_encoders=self.model.beanie_model.settings.bson_encoders
            or {},
            model=self.model,
        )
        collection = self._collection().with_options(
            read_preference=ReadPreference.PRIMARY
        )
        return await collection.find_one(
            id_filter(self.model.__name__, encoder.encode(document_id)),
            dict.fromkeys(("_id", *fields), 1),
            session=session,
        )

    async def insert_if_absent(
        self,
        row: Mapping[str, Any],
        *,
        session: AsyncClientSession | None,
        document_id: Any,
    ) -> bool:
        """Insert `row` unless a row with its `_id` is stored: a stored row
        is not changed. Gives whether the row was inserted (an
        unacknowledged write counts as inserted, as for `insert_one`). A
        duplicate on another unique index raises.

        It is one upsert, except for a row that an upsert cannot write (a
        model with Queryable Encryption fields, a top-level key that is empty,
        has a dot or is a positional operator): that row is inserted, and a
        duplicate of its `_id` is the stored row. In a transaction such a
        duplicate raises, as the server has aborted it. `document_id` goes
        into the place of the error of the write (`row["_id"]` is the encoded
        id)."""
        if (
            has_queryable_fields(self.model)
            or _unwritable_key(row) is not None
        ):
            try:
                await self.insert_one(
                    row, session=session, document_id=document_id
                )
            except DuplicateKeyError as error:
                in_transaction = session is not None and session.in_transaction
                if in_transaction or "_id" not in key_pattern_of(error):
                    raise
                return False
            return True
        result = await invalidating(
            self.model,
            self._collection().update_one(
                id_filter(self.model.__name__, row["_id"]),
                {"$setOnInsert": row},
                upsert=True,
                session=session,
            ),
            self.database,
            document_id,
        )
        return not result.acknowledged or result.upserted_id is not None

    @staticmethod
    def insert_if_absent_operation(
        model: type["Document"], row: Mapping[str, Any]
    ) -> UpdateOnePyMongo:
        """`insert_if_absent` for a bulk writer, which can only upsert."""
        key = _unwritable_key(row)
        if key is not None:
            raise NotSupportedError(
                f"{model.__name__}: a new linked document with the key "
                f"{key!r} cannot be queued in a BulkWriter, an upsert "
                "cannot write it",
                hint="Run the insert without the bulk_writer, or insert() "
                "the linked document before the owner.",
            )
        return UpdateOnePyMongo(
            id_filter(model.__name__, row["_id"]),
            {"$setOnInsert": row},
            upsert=True,
        )

    async def insert_many(
        self,
        rows: Sequence[Mapping[str, Any]],
        *,
        session: AsyncClientSession | None,
        options: Mapping[str, Any],
    ) -> Any:
        """insert_many, then the reset of the cache (also when the write
        stopped half way: some rows may have been written)."""
        with wrapping_unknown_options("insert_many()", options):
            return await invalidating(
                self.model,
                self._collection().insert_many(
                    rows, session=session, **options
                ),
                self.database,
            )

    async def update(
        self,
        find_query: Mapping[str, Any],
        update: Any,
        *,
        many: bool,
        session: AsyncClientSession | None,
        call: str,
        options: Mapping[str, Any],
        **driver: Any,
    ) -> Any:
        """update_one / update_many, then the reset of the cache. `options`
        are the free driver arguments of the caller (named in a refusal);
        `driver` are the arguments that Beanie sets itself."""
        collection = self._collection()
        run = collection.update_many if many else collection.update_one
        with wrapping_unknown_options(call, options):
            return await invalidating(
                self.model,
                run(find_query, update, session=session, **driver),
                self.database,
            )

    async def find_and_update(
        self,
        find_query: Mapping[str, Any],
        update: Any,
        *,
        after: bool,
        session: AsyncClientSession | None,
        call: str,
        options: Mapping[str, Any],
        **driver: Any,
    ) -> Any:
        """find_one_and_update: the row as it was (`after=False`) or as it is,
        then the reset of the cache."""
        return_document = (
            ReturnDocument.AFTER if after else ReturnDocument.BEFORE
        )
        with wrapping_unknown_options(call, options):
            return await invalidating(
                self.model,
                self._collection().find_one_and_update(
                    find_query,
                    update,
                    session=session,
                    return_document=return_document,
                    **driver,
                ),
                self.database,
            )

    async def replace(
        self,
        find_query: Mapping[str, Any],
        replacement: Mapping[str, Any],
        *,
        session: AsyncClientSession | None,
        call: str,
        options: Mapping[str, Any],
    ) -> Any:
        """replace_one, then the reset of the cache."""
        with wrapping_unknown_options(call, options):
            return await invalidating(
                self.model,
                self._collection().replace_one(
                    find_query, replacement, session=session, **options
                ),
                self.database,
            )

    async def bulk(
        self,
        operations: Sequence[Any],
        *,
        session: AsyncClientSession | None,
    ) -> Any:
        """A list of operations made by `replace_operation` and the like in
        one `bulk_write` (migrations and derived vector writes in
        `_odm/embedding.py` write their batches so, without bumping the
        revision), then the reset of the cache."""
        return await invalidating(
            self.model,
            self._collection().bulk_write(list(operations), session=session),
            self.database,
        )

    async def delete(
        self,
        find_query: Mapping[str, Any],
        *,
        many: bool,
        session: AsyncClientSession | None,
        call: str,
        options: Mapping[str, Any],
        **driver: Any,
    ) -> Any:
        """delete_one / delete_many, then the reset of the cache."""
        collection = self._collection()
        run = collection.delete_many if many else collection.delete_one
        with wrapping_unknown_options(call, options):
            return await invalidating(
                self.model,
                run(find_query, session=session, **driver),
                self.database,
            )

    @staticmethod
    def update_operation(
        find_query: Mapping[str, Any],
        update: Any,
        *,
        many: bool,
        call: str,
        options: Mapping[str, Any],
        **driver: Any,
    ) -> UpdateOnePyMongo | UpdateManyPyMongo:
        """The update for a bulk writer (built now, sent at commit)."""
        operation = UpdateManyPyMongo if many else UpdateOnePyMongo
        with wrapping_unknown_options(call, options):
            return operation(find_query, update, **driver)

    @staticmethod
    def delete_operation(
        find_query: Mapping[str, Any],
        *,
        many: bool,
        call: str,
        options: Mapping[str, Any],
        **driver: Any,
    ) -> DeleteOnePyMongo | DeleteManyPyMongo:
        """The delete for a bulk writer."""
        operation = DeleteManyPyMongo if many else DeleteOnePyMongo
        with wrapping_unknown_options(call, options):
            return operation(find_query, **driver)

    @staticmethod
    def replace_operation(
        find_query: Mapping[str, Any],
        replacement: Mapping[str, Any],
        *,
        call: str,
        options: Mapping[str, Any],
    ) -> "ReplaceOnePyMongo[Mapping[Any, Any]]":
        """The replace for a bulk writer."""
        with wrapping_unknown_options(call, options):
            return ReplaceOnePyMongo(find_query, replacement, **options)
