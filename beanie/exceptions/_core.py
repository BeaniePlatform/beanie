"""The errors of the core of Beanie.

Every error Beanie raises on purpose derives from `BeanieError`, and through
one of five middle bases by kind of mistake:

    BeanieError
      UsageError      (ValueError, TypeError)  a wrong argument, setup or declaration
      NotFoundError   (LookupError)            the thing asked for is not there
      StateError      (RuntimeError)           the object or the database is in the wrong state
      ExternalError                            the server, the driver or a service refused or failed
      AccessError                              refused by policy, mode or privileges (beanie.platform.access)

A middle base is also the built-in that fits it, so an old `except ValueError`
or `except LookupError` keeps catching what it caught. The layers (access,
admin, auth, ...) add their own classes below these bases.

Names end with `Error`. Ten names of Beanie 2.2.0 (`DocumentNotFound`, ...)
are served by the table of old names and warn; see `beanie.exceptions`.
"""

from typing import Any


class BeanieError(Exception):
    """
    The base of every error Beanie raises on purpose, so that
    `except BeanieError` catches any of them.

    Errors caused by the user's input or setup derive from it, and also from
    the builtin they used to be (for example `QueryError` is a `ValueError`
    and a `TypeError`), so code that caught the builtin keeps working. Plain
    `ValueError`, `RuntimeError` and `TypeError` are for bugs in the code.

    Three fields of the text, and four optional of the place (`database`,
    `collection`, `document_id`, `field`, all `None` unless said):

    - `message`: what happened (the text the error is made with).
    - `beanie_hint`: what to do about it, or `None`.
    - `beanie_code`: a stable machine name such as
      `collection_not_initialized`, or `None`.

    The two fields have the prefix because the error of a driver is mixed
    into our classes (`except OperationFailure` keeps working), and the
    driver has a `code` of its own: our names never meet the names of others.
    The constructor takes them as `hint=` and `code=`.

    The core knows nothing about HTTP or about kinds of errors. A surface
    that needs more (a status, a path of a field) reads the classes it knows
    with `isinstance`.
    """

    beanie_hint: str | None = None
    beanie_code: str | None = None

    # Where it happened, when Beanie knows: the driver wrapper of document
    # reads and writes, the errors about the state of a document and
    # `StoredDataError` fill them; everywhere else they stay None. Never a
    # value of a field. The names are flat, and a test checks that no error of
    # `pymongo.errors` or `bson.errors` has one of them.
    database: str | None = None
    collection: str | None = None
    document_id: Any = None
    field: str | None = None

    def __init__(
        self,
        message: str = "",
        *,
        hint: str | None = None,
        code: str | None = None,
        database: str | None = None,
        collection: str | None = None,
        document_id: Any = None,
        field: str | None = None,
    ) -> None:
        super().__init__(message)
        if database is not None:
            self.database = database
        if collection is not None:
            self.collection = collection
        if document_id is not None:
            self.document_id = document_id
        if field is not None:
            self.field = field
        # A field that was not given leaves the class value as it is (a
        # wrapper of a driver error has its own).
        if hint is not None:
            self.beanie_hint = hint
        if code is not None:
            self.beanie_code = code

    @property
    def message(self) -> str:
        """The first argument the error was made with, as text."""
        return str(self.args[0]) if self.args else ""

    def __reduce__(self) -> tuple[Any, ...]:
        """Pickling keeps the fields. The constructor of a subclass may take
        other arguments than `args`, so it is not called."""
        return _restore, (type(self), self.args, dict(self.__dict__))


def _restore(
    cls: type[BeanieError], args: tuple[Any, ...], state: dict[str, Any]
) -> BeanieError:
    error = cls.__new__(cls)
    error.args = args
    error.__dict__.update(state)
    return error


class UsageError(BeanieError, ValueError, TypeError):
    """A wrong argument, a wrong setup or a wrong declaration."""

    beanie_code = "usage"


class NotFoundError(BeanieError, LookupError):
    """The thing asked for (a document, an index, a file) is not there."""

    beanie_code = "not_found"


class StateError(BeanieError, RuntimeError):
    """The object, the class or the database is in the wrong state for the
    call (not initialised, not saved, changed behind our back)."""

    beanie_code = "state"


class ExternalError(BeanieError):
    """The server, the driver or a service outside Beanie refused or failed."""

    beanie_code = "external"


# A wrong argument, setup or declaration


class QueryError(UsageError):
    """A query, a find argument or a bulk operation that cannot be used."""

    beanie_code = "query"


class OperatorValueError(QueryError):
    """
    A dict with a key that starts with `$` was given where a value is
    expected (`Account.token == {"$ne": "x"}`). MongoDB reads such a dict as
    an operator, so it would select rows by the operator, not compare a value.
    """

    beanie_code = "operator_value"


class UnknownFieldError(QueryError, AttributeError):
    """A reference to a field that the model does not declare, for example
    `Order.customer.countri`. It is also an `AttributeError`, so `hasattr`
    and `getattr(x, "name", None)` keep working on a reference. `code` says
    which rule refused it (`unknown_name`, `underscore`, `attr_on_dict`,
    `key_on_field`, `key_needs_dict`, `no_fields`, `pos_needs_list`)."""

    beanie_code = "unknown_field"

    def __init__(
        self,
        message: str,
        code: str = "unknown_name",
        *,
        hint: str | None = None,
        field: str | None = None,
    ) -> None:
        super().__init__(message, hint=hint, field=field)
        self.code = code


class SoftDeleteNotEnabledError(QueryError):
    """`restore()` (or a query that restores) on a class that does not use
    soft delete: set `Settings.use_soft_delete = True` on the class."""

    beanie_code = "soft_delete_not_enabled"


class UpdateError(UsageError):
    """An update expression or merge strategy that cannot be used."""

    beanie_code = "update"


class ModelError(UsageError):
    """A model, its Settings, an index or a field declared wrongly."""

    beanie_code = "model"


class NestingTooDeepError(ModelError, RecursionError):
    """A value is nested too deep to encode, usually because it contains
    itself. It is also a `RecursionError`, so code that catches that keeps
    working."""

    beanie_code = "nesting_too_deep"


class InitError(UsageError):
    """`init_beanie` was called with missing or unusable arguments."""

    beanie_code = "init"


NO_KEYS_HINT = "Call init_beanie(..., keys=Keys(root=secret_bytes))."


class NoKeysError(InitError):
    """A model has encrypted fields and `init_beanie` was given no keys. The
    commands `beanie admin`, `beanie mcp` and `beanie migrations run` add the
    forms of the command line to the hint."""

    beanie_code = "no_keys"


class LinkTargetNotListedError(InitError, ModelError):
    """A link, by class or by string, points to a class that init_beanie was
    not given. It is an `InitError` (add the class to `document_models`) and
    also a `ModelError` (the model declares a link that nothing can follow)."""

    beanie_code = "link_target_not_listed"


class SearchDefinitionError(UsageError):
    """A vector, search, embedding or rank fusion definition is wrong."""

    beanie_code = "search_definition"


class CursorError(UsageError):
    """A pagination cursor that is damaged, or made for another sort order."""

    beanie_code = "cursor"


class MissingIdError(UsageError):
    """A write that needs an id was called on a document that has none."""

    beanie_code = "missing_id"


class DatabaseMismatchError(UsageError):
    """
    A document was saved in a block of another database than the one it was
    loaded from.
    """

    beanie_code = "database_mismatch"


class VectorFilterNotAllowedError(UsageError):
    """A filter was given to a vector search that cannot take one."""

    beanie_code = "vector_filter_not_allowed"


class EmbeddingDimensionError(UsageError):
    """A vector has another length than the index or the model declares."""

    beanie_code = "embedding_dimension"


class ObjectIdError(UsageError):
    """A value that cannot be read as an ObjectId."""

    beanie_code = "object_id"


class CacheError(UsageError):
    """A cache backend was configured with an argument it cannot use."""

    beanie_code = "cache"


class MigrationDefinitionError(UsageError):
    """A migration function is written in a way Beanie cannot run."""

    beanie_code = "migration_definition"


class MissingDependencyError(UsageError, ImportError):
    """An optional library is not installed, the message names the extra."""

    beanie_code = "missing_dependency"


class RemovedNameError(BeanieError, ImportError):
    """A name that Beanie 3 removed is read from `beanie` or one of its
    modules: the message says what to use instead. It is an `ImportError`, so
    an `except ImportError` around the import catches it."""

    beanie_code = "removed_name"


# Not found


class DocumentNotFoundError(NotFoundError):
    """A document that had to be there was not found."""

    beanie_code = "document_not_found"


class VectorIndexNotFoundError(NotFoundError):
    """The vector index a query names does not exist."""

    beanie_code = "vector_index_not_found"


class SearchIndexNotFoundError(NotFoundError):
    """The search index a query names does not exist."""

    beanie_code = "search_index_not_found"


class AnchorNotFoundError(NotFoundError):
    """
    `paginate(after=...)` found no document with that id, so it cannot tell
    where the next page starts (it was deleted, or the id is wrong).
    """

    beanie_code = "anchor_not_found"


# A link that is not loaded


class LinkNotLoadedError(BeanieError, AttributeError):
    """A field or a method of the target was read from a `Link` or a
    `BackLink` that is not loaded. It is also an `AttributeError`, so
    `hasattr` and `getattr(link, "name", None)` keep answering."""

    beanie_code = "link_not_loaded"


# Wrong state


class CollectionNotInitializedError(StateError):
    """A model was used before `init_beanie` prepared its collection."""

    beanie_code = "collection_not_initialized"


class ViewNotInitializedError(StateError):
    """A view was used before `init_beanie` prepared it."""

    beanie_code = "view_not_initialized"


class UnknownClassValueError(StateError):
    """A stored row names a class value that no class of the family has.
    The data and the code disagree: restore the class or migrate the
    rows."""

    beanie_code = "unknown_class_value"


class StoredDataError(StateError):
    """A stored row does not fit the model: a field has the wrong type or is
    missing. The text names the collection, the _id, the model, the field
    paths and the kinds of the errors, never a value. The error of pydantic is
    the `__cause__`. The constructor of a model of the user keeps raising
    `pydantic.ValidationError`."""

    beanie_code = "stored_data_invalid"


class DocumentNotSavedError(StateError):
    """The call needs a document that was saved before."""

    beanie_code = "document_not_saved"


class DocumentGoneError(StateError):
    """The state was copied or unpickled alone and has no document."""

    beanie_code = "document_gone"


class StateManagementOffError(StateError):
    """The call needs `use_state_management`, and it is turned off."""

    beanie_code = "state_management_off"


class StatePreviousOffError(StateManagementOffError):
    """The call needs the previous snapshot, and `state_management_save_previous`
    is turned off while state management is on."""

    beanie_code = "state_previous_off"


class SnapshotAssignmentError(UsageError, AttributeError):
    """`beanie_state.saved_state` or `previous_saved_state` was assigned:
    Beanie keeps the snapshot (also an `AttributeError`, as the plain
    error was)."""

    beanie_code = "snapshot_assignment"


class SnapshotChangeError(UsageError):
    """A copy of the snapshot (`beanie_state.saved_state` or
    `previous_saved_state`, or a dict or a list inside it) was changed:
    the copies are read-only."""

    beanie_code = "snapshot_change"


class StateNotSavedError(StateError):
    """The call needs the saved state of a document, and there is none."""

    beanie_code = "state_not_saved"


class RevisionConflictError(StateError):
    """The revision id of the document does not match the one in the database."""

    beanie_code = "revision_conflict"


class HookError(ExternalError):
    """
    A hook or a validator of the model stopped a write by object (the data
    service of the admin panel and the MCP server). The text says only the
    kind of the error the application raised, because the message of a hook
    may hold a secret; the original error is the `__cause__` and is in the
    server log, never in an answer, the audit or the journal.
    """

    beanie_code = "hook_failed"


class RevisionChangedError(StateError):
    """
    A document changed between the moment a write by object read it and the
    moment it wrote it (its revision is not the one that was read), so
    nothing was written for it.
    """

    beanie_code = "revision_changed"


class StoredValueError(StateError):
    """
    A write by object reached the database, and the value now stored does not
    fit the model (the model does not validate on save). The row holds the
    value; the error of the model is the `__cause__`.
    """

    beanie_code = "stored_value_invalid"


class ViewChangedError(StateError):
    """The view stored in the database is not the one the class declares,
    or a plain collection has the name of a view (`on_view_change`)."""

    beanie_code = "view_changed"


class SearchIndexConflictError(StateError):
    """The search index in the database differs from the declared one."""

    beanie_code = "search_index_conflict"


class EmbeddingResumeLostError(StateError):
    """The embedding worker lost the position it had saved."""

    beanie_code = "embedding_resume_lost"


class EmbeddingWorkerRunningError(StateError):
    """Another embedding worker already runs on this collection."""

    beanie_code = "embedding_worker_running"


class ApplyChangesError(StateError):
    """A change could not be applied: the target is neither a dict nor a model."""

    beanie_code = "change_not_applied"


class MigrationError(StateError):
    """A migration cannot run or does not match the state of the database."""

    beanie_code = "migration"


class ReplaceError(StateError):
    """`replace_many` did not find all the documents it had to replace."""

    beanie_code = "replace"


class QueueStartedError(StateError):
    """`Queue.start()` was called on a queue that is already running."""

    beanie_code = "queue_started"


class SyncBridgeError(StateError):
    """`beanie.sync.run()` was called where it would block its own loop."""

    beanie_code = "sync_bridge"


class SyncTimeoutError(SyncBridgeError, TimeoutError):
    """A call of `beanie.sync` took longer than its `timeout`. It is also a
    `TimeoutError`, so code that catches that keeps working."""

    beanie_code = "sync_timeout"


# The server, the driver or a service outside Beanie


class NotSupportedError(ExternalError):
    """Beanie, the server or the driver does not support what was asked, or the
    combination of arguments (for example passing both `session` and
    `bulk_writer` to a write)."""

    beanie_code = "not_supported"


class CacheBackendError(ExternalError):
    """A cache backend failed while the cache of a model was cleared."""

    beanie_code = "cache_backend"


class SearchNotSupportedError(ExternalError):
    """The server has no Atlas Search or vector search."""

    beanie_code = "search_not_supported"


class SearchIndexTimeoutError(ExternalError):
    """A search index did not become ready in time."""

    beanie_code = "search_index_timeout"


class MongoDBVersionError(ExternalError):
    """The server is older than Beanie supports."""

    beanie_code = "mongodb_version"


# Warnings


class StaleEmbeddingWarning(UserWarning):
    pass


class ChangeTrackingWarning(UserWarning):
    pass


# The names used before the rename. They are the same classes, for good.


# Errors of the ODM that used to live next to their code.


class FileNotAttachedError(StateError):
    """The file has no document field behind it, or the field has no file."""

    beanie_code = "file_not_attached"


class FileTooLargeError(UsageError):
    """A file is bigger than the `max_size` of its field."""

    beanie_code = "file_too_large"


class FileMissingError(NotFoundError):
    """The document names a file that GridFS does not have."""

    beanie_code = "file_missing"


class MergeConflictError(UpdateError):
    """No longer raised: the changes of an Update action are not merged
    into an update any more. The class stays so that an old `except` line
    still imports."""

    beanie_code = "merge_conflict"

    def __init__(self, conflicting_fields: set[str]) -> None:
        self.conflicting_fields = conflicting_fields
        fields_str = ", ".join(sorted(conflicting_fields))
        super().__init__(
            f"before_event and update expression both modify: {fields_str}."
        )
