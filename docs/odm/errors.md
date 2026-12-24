# Errors

Every error that Beanie raises on purpose derives from `BeanieError`, so one `except` catches all of them:

```python
from beanie.exceptions import BeanieError

try:
    await product.replace()
except BeanieError as error:
    log.warning("Beanie refused: %s", error)
```

Every error has three fields: `message` (what happened, the same as `str(error)`), `beanie_hint` (what to do about it, or `None`) and `beanie_code` (a stable machine name such as `collection_not_initialized`, or `None`). The two fields have the prefix because the error of a driver is mixed into our classes, and the driver has a `code` of its own. You give them as the keyword arguments `hint` and `code`, and an error made with the text only works as before:

```python
from beanie.exceptions import BeanieError

error = BeanieError(
    "the collection is not ready",
    hint="Call init_beanie first.",
    code="collection_not_initialized",
)
error.message, error.beanie_hint, error.beanie_code
```

The base class has these fields and no more: it knows nothing about HTTP. A part that needs more (a status, the path of a field) adds it to its own classes.

Below `BeanieError` there are five bases, one for each kind of mistake. Catch the one you mean:

```
BeanieError
  UsageError       a wrong argument, setup or declaration (also ValueError and TypeError)
  NotFoundError    the thing you asked for is not there (also LookupError)
  StateError       the object or the database is in the wrong state (also RuntimeError)
  ExternalError    the server, the driver or a service outside refused or failed
  AccessError      refused by a policy, a mode or the privileges of the database user
```

```python
from beanie.exceptions import NotFoundError
from beanie.exceptions import QueryError

try:
    await Product.find(Product.price > "ten").to_list()
except (
    QueryError
):  # a bad query, in the ODM, in a service or in the admin panel
    ...
except NotFoundError:  # any "not found": a document, an index, a file
    ...
```

An `except ValueError`, `except TypeError`, `except LookupError` or `except RuntimeError` in your code keeps working: each base is also the built-in that fits it.

## UsageError

You gave Beanie something it cannot use.

| Error | Meaning |
|---|---|
| `QueryError` | A find argument, a filter, a pipeline, an operator or a bulk operation cannot be used. The same class is raised by the ODM, by Frame, by the access service, by the MCP server and by the admin panel. |
| `UpdateError` | An update expression or merge strategy cannot be used. |
| `ModelError` | A model, its `Settings`, an index or a field is declared wrongly. A value the encoder cannot store (an unknown type, a `Decimal` that `Decimal128` cannot hold exactly, a signaling `NaN`, two keys of one text) raises it too: its text names the model and the field (`Prices.price: ...`) and its hint says what to do. Two fields stored under one name, and a `bson_encoders` entry that is not a class with a callable, are refused by `init_beanie`. |
| `NestingTooDeepError` | A value is nested too deep to encode, usually a list or dict that contains itself. It is a `ModelError` and also a `RecursionError`; the text names the model and the field, the hint says to break the cycle. |
| `InitError` | `init_beanie` got missing or unusable arguments. |
| `NoKeysError` | A model has encrypted fields and `init_beanie` was given no keys. It is an `InitError`. `beanie admin`, `beanie mcp` and `beanie migrations run` add `--keys-file`, `--keys-env` and `BEANIE_KEYS` to its hint. |
| `SearchDefinitionError` | A vector, search, embedding or rank fusion definition is wrong. |
| `CursorError` | A paging cursor cannot be read. |
| `MissingIdError` | A write that needs an id was called on a document without one. |
| `DatabaseMismatchError` | A document was saved in a block of another database than the one it was loaded from. |
| `VectorFilterNotAllowedError` | A filter on a field that the vector index does not list. |
| `EmbeddingDimensionError` | A vector has not the dimensions of the index. |
| `MissingDependencyError` | An optional package is not installed (also `ImportError`). |
| `FileTooLargeError` | A file is bigger than the `max_size` of its field. |
| `ObjectIdError` | A value cannot be read as an `ObjectId`. |
| `CacheError` | A cache backend was configured with an argument it cannot use. |
| `MigrationDefinitionError` | A migration function is written in a way Beanie cannot run. |
| `MigrationAnnotationError` | A parameter of a migration function has no usable document class (a kind of `MigrationDefinitionError`). |
| `McpSettingsError` | The settings of the MCP server do not fit together (run mode, transport, host). |
| `PolicySettingsError` | A policy of the access layer is declared wrongly (a limit, a mode). |

## NotFoundError

| Error | Meaning |
|---|---|
| `DocumentNotFoundError` | A document that should exist was not found. |
| `VectorIndexNotFoundError`, `SearchIndexNotFoundError` | A query names a vector path or a search index that the model does not declare in `Settings.search_indexes`, or it names no index while the model declares several and none is called `default`. |
| `AnchorNotFoundError` | The anchor of a cursor page is not found. |
| `FileMissingError` | A stored file is not in the file store. |

## StateError

| Error | Meaning |
|---|---|
| `CollectionNotInitializedError`, `ViewNotInitializedError` | The model was used before `init_beanie`. |
| `StoredDataError` | A stored row does not fit the model (a field has the wrong type or is missing). The text names the collection, the `_id`, the model and the field paths with the kinds of the errors, never a value; the error of pydantic is the `__cause__`. Fix the row or migrate the data. Catch this, not `pydantic.ValidationError`, around `find()`. |
| `UnknownClassValueError` | A stored row names a class value that no class of the family has. It fails when the row is unpacked, never reads as the base class. Restore the class or migrate the rows. |
| `QueueStartedError` | `Queue.start()` was called on a queue that is already running. |
| `SyncBridgeError` | `beanie.sync.run()` was called where it would block its own loop. |
| `SyncTimeoutError` | A call of `beanie.sync` took longer than its `timeout`. It is also a `TimeoutError`. |
| `EmbeddingResumeLostError`, `EmbeddingWorkerRunningError` | The embedding worker lost its saved position, or another worker already runs on the collection. |
| `FileNotAttachedError` | The file has no document field behind it, or the field has no file. |
| `DocumentNotSavedError`, `StateNotSavedError`, `DocumentGoneError` | The document or its state was not saved, or the state was copied or unpickled alone and has no document. |
| `SnapshotAssignmentError` | `beanie_state.saved_state` or `previous_saved_state` was assigned; Beanie keeps the snapshot (also an `AttributeError`). Use `snapshot()` or `rollback()`. |
| `SnapshotChangeError` | A copy that `beanie_state.saved_state` or `previous_saved_state` gave (or a dict or list in it) was changed; the copies are read-only. Copy it with `dict()` or `copy.deepcopy()` first. |
| `StateManagementOffError`, `StatePreviousOffError` | State management is turned off for the model, or only `state_management_save_previous` is off and the previous snapshot is asked. |
| `RevisionConflictError` | The revision id changed under you. |
| `ViewChangedError` | A view in the database is not the one its class declares. See [Views](views.md#change-the-pipeline). |
| `SearchIndexConflictError` | An index of the same name exists with another definition. |
| `ReplaceError`, `ApplyChangesError`, `MigrationError` | The write or the migration could not be done in this state. |

## A link that is not loaded

| Error | Meaning |
|---|---|
| `LinkNotLoadedError` | A field or a method of the target was read from a `Link` or a `BackLink` that is not loaded. It is a `BeanieError` and an `AttributeError`. See [Relations](relations.md#reading-links). |

## ExternalError

The database or a service outside Beanie refused or failed.

| Error | Meaning |
|---|---|
| `NotSupportedError`, `SearchNotSupportedError` | The server does not support what you asked for. |
| `MongoDBVersionError` | The server is older than Beanie needs. |
| `SearchIndexTimeoutError` | An index did not become ready in time. |
| `CacheBackendError` | `clear_cache()` raises it when any cache backend (built-in Redis, Valkey, Memcached, or a custom backend) fails in `invalidate`. After a write it is only logged. |

### Errors of the driver

Every error of the MongoDB driver (`pymongo.errors`) and of bson (`bson.errors`) that happens inside Beanie comes as a class that is both an `ExternalError` and the class of the driver. The original error is the `__cause__`:

```python
from pymongo.errors import DuplicateKeyError
from beanie.exceptions import ExternalError

try:
    await user.insert()
except DuplicateKeyError:  # still works
    ...
except ExternalError:  # catches every error of the server or the driver
    ...
```

The text of a wrapped error is short and fixed: the kind of the error and the code of the server, so `str(error)` of the duplicate above is `duplicate key (code 11000)`. The text of the driver can hold the value of a key or of a filter (`E11000 duplicate key ... { email: "ann@example.com" }`), so it is never in `str(error)`, `repr(error)` or `error.args`. The full text is `str(error.__cause__)`, and a full traceback shows it. `error.code` and `error.details` are the driver's, as before, and `details` can hold the value too: do not show it to a client.

A wrapper is named after the driver class: its name without the ending `Error` or `Exception`, then `DriverError`. `DuplicateKeyError` comes as `DuplicateKeyDriverError`, `AutoReconnect` as `AutoReconnectDriverError`, and the two roots are `DriverError` (for `PyMongoError`) and `BsonDriverError` (for `BSONError`). You catch the class of the driver or `ExternalError`; the name of the wrapper is what a traceback and a log line show.

`BulkWriteDriverError` and `DuplicateKeyDriverError` are also importable directly from `beanie.exceptions` (`from beanie.exceptions import BulkWriteDriverError, DuplicateKeyDriverError`) when you want to catch those two Beanie wrapper types explicitly.

A driver class that has no class of its own is raised as the class of its group, and a class that a later driver adds comes as the wrapper of the root (`PyMongoError` or `BSONError`). So a raw driver error never leaves Beanie. This holds for `init_beanie` too: an unreachable server or a closed client during the start gives the wrapper, not the raw error. A test checks that every public class of the driver is in the table or under a group.

| The driver raises | You can catch |
|---|---|
| `DuplicateKeyError`, `WriteError`, `WriteConcernError`, `WTimeoutError`, `BulkWriteError`, `ClientBulkWriteException` | the same class, or `ExternalError` |
| `OperationFailure`, `ExecutionTimeout`, `CursorNotFound` | the same class, or `ExternalError` |
| `AutoReconnect` (`AutoReconnectDriverError`) | `AutoReconnect`, `ConnectionFailure`, or `ExternalError` |
| `NotPrimaryError` (`NotPrimaryDriverError`) | `NotPrimaryError`, `AutoReconnect`, `ConnectionFailure`, or `ExternalError` |
| `WaitQueueTimeoutError` (`WaitQueueTimeoutDriverError`) | `WaitQueueTimeoutError`, `ConnectionFailure`, or `ExternalError` |
| any other `ConnectionFailure` | `ConnectionFailure`, or `ExternalError` |
| `NetworkTimeout`, `ServerSelectionTimeoutError` | the same class, or `ExternalError` |
| `ConfigurationError` (also `InvalidURI`), `EncryptionError` (also `EncryptedCollectionError`), `InvalidOperation`, `InvalidName`, `CollectionInvalid`, `ProtocolError` | the same class, or `ExternalError` |
| `bson.errors.InvalidDocument` (also `DocumentTooLarge`), `InvalidBSON`, `InvalidId`, `InvalidStringData` | the same class, or `ExternalError` |
| the built-in `OverflowError` for an int over 64 bits in a document that is written (`OverflowDriverError`) | `OverflowError`, or `ExternalError` |
| any other `PyMongoError` or `BSONError` | the root class, or `ExternalError` |

MongoDB stores an integer in 8 bytes. A document with a bigger int makes the driver raise a plain `OverflowError` when it is written. Beanie does not repeat the rules of MongoDB or of the driver: the driver checks, and Beanie raises the error again as `OverflowDriverError`, so one `except ExternalError` catches it, `except OverflowError` still works, and the original error is the `__cause__`. The text has no value of your document. Only a write is wrapped: a read with such an int in the query (`find(Counter.big == 2**70)`) raises the plain `OverflowError`, and so does an `OverflowError` of your own code.

```python
try:
    await Counter(big=2**70).insert()
except ExternalError as error:   # `except OverflowError` works too
    print(error.beanie_code)     # integer_overflow
```

On a wrapped error the names of the driver are the driver's: `error.code` is the number the server gave (`11000`), `error.details` and `error.timeout` are the same, and `except DuplicateKeyError` and `except OperationFailure` work as before. The names of Beanie have the prefix: `error.beanie_code` is a name (`"duplicate_key"`) and `error.beanie_hint` says what to check.

In the access layer (the admin panel and the MCP server) a failure or a refusal of the database is a `DatabaseRefusedError`. It is an `ExternalError`, as the same failure is in the ODM, and an `AccessError`, as a request of the access layer that was not done, so `except ExternalError` and `except AccessError` both catch it. Its `beanie_code` is `"database_failed"`, the text is a short fixed one (the kind and the code name of the driver error, nothing of your filter or of the server address) and the driver error is the `__cause__`; read the cause, not the class, when you need the driver class (`error.__cause__` is an `OperationFailure`, a `ServerSelectionTimeoutError` and so on). It is not the class of the driver: `except OperationFailure` does not catch it.

## Refused at the call, and failed writes

These calls stop at once, with an error that says how to fix it:

| Call | Error | What to do |
|---|---|---|
| `document.delete()` on a document without an id | `DocumentNotSavedError`, raised before any hook | Insert it first, or drop the object. |
| `Product.get("not an id")` | `QueryError` (also `ValueError`), the pydantic error is the `__cause__` | Give an id of the type the `id` field declares. |
| `Product.find().limit(-5)` or `skip(-5)` | `QueryError` | Use zero or a positive number; `None` and `0` leave it unset. |
| `Product.sum(5)`, `avg`, `max`, `min` with a number | `QueryError` | Give a field or an expression. To count rows use `count()`. |
| `document.fetch_link("typo")`, or `fetch_link("name")` where `name` is not a link field | `QueryError` naming the class and the field, and listing the link fields of the class (in 2.x a plain field was silently ignored) | Use the name of a link field of the class. |
| `update(..., ignore_revision=True)` that hits a unique index | `DuplicateKeyError` that is also a `BeanieError` | Catch either one. |

A write that fails leaves the object like this:

- `insert()` and `insert_many()` give a new document its id on the client, before the hooks run, so the hooks see it. After a failed write the object keeps that id, which is not in the database.
- Every write (`insert`, `insert_many`, `replace`) puts the old revision back when the write fails.

## AccessError

Raised by the data service that the admin panel and the MCP server use, and only when the access layer refused: by a policy, a mode, the privileges of the database user or a limit. `PolicyError` is the usual one, `ExpectedCountError` says that a write would touch another number of documents than you expected.

The other failures of that layer are not refusals, so they are not `AccessError`. Each one sits where it belongs by meaning:

| Error | Base | When |
|---|---|---|
| `JournalError` | `ExternalError` | The edit log cannot be written, so the change was not made. |
| `ProviderKeyError` | `UsageError` | A provider name or key of the admin panel cannot be used as asked. The text has no secrets. |
| `ToolError` | `UsageError` | A call of an MCP tool is wrong. |
| `ToolArgumentError` | `ToolError` | One argument of the call is wrong. `error.argument` names it, `error.did_you_mean` holds the closest right name when the argument was a name that does not exist, else `None`. |
| `PanelRefusalError` | `BeanieError` | The guard of the admin panel refused a request; the application answers it with `error.response`. |
| `MalformedQueryError` | `QueryError` | A query is malformed. `error.path` says where (`pipeline[2]`). |
| `QueryStoreUnavailableError` | `ExternalError` | The database that keeps the saved queries cannot be read or written. The query is not at fault: try again when the database is back. A save or a delete reads first and raises this; a plain read keeps the queries it knows and logs a warning. |

So `except AccessError` no longer catches an edit log that cannot be written, a wrong tool call or a bad query. Catch the class that fits: `JournalError` (or `ExternalError`), `ToolError`, `QueryError`. Their text is in `error.message`; the hint is in `error.beanie_hint`, it is not part of `str(error)`.

The MCP server shows a client the text and the hint of `AccessError`, `QueryError`, `ToolArgumentError` and `ToolError`. A `JournalError` and every other `ExternalError` reach the client as one constant sentence with the name of the class; the full text goes to the log. The one exception is `DatabaseRefusedError` (an `AccessError` too, code `database_failed`), so it falls under the first sentence: the client is shown its short fixed text and hint, never the driver text.

```python
from beanie.exceptions import AccessError, JournalError


def what_happened(error: Exception) -> str:
    try:
        raise error
    except AccessError:
        return "refused by the policy, the mode or the privileges"
    except JournalError:
        return "nothing was changed: the edit log is not writable"
```

## NotFoundError of the layers

A thing that is not there raises a class with one parent, `NotFoundError`, so `except AccessError` does not catch a missing role, user or token: catch `NotFoundError`, or the class itself. The admin panel shows the text and the hint as a notice, the MCP server and the CLI show them too.

| Error | Base | When |
|---|---|---|
| `RoleNotFoundError` | `NotFoundError` | There is no role (or token preset) of that name. |
| `UserNotFoundError` | `NotFoundError` | There is no user of that name. |
| `TokenNotFoundError` | `NotFoundError` | The user has no token of that name. |
| `CellNotFoundError` | `NotFoundError` | The notebook has no cell with that id. |
| `CollectionNotFoundError` | `NotFoundError` | The query names a collection the database does not have. |
| `AssistantProviderNotFoundError` | `NotFoundError` | The assistant has no provider of that name. |
| `AssistantKeyNotFoundError` | `NotFoundError` | No key is stored for the provider of the assistant. |
| `MigrationFolderNotFoundError` | `NotFoundError` | The folder with the migration files is not there (the hint says to create it, or `beanie migrations new --create`). It is not a `MigrationError`: catch `NotFoundError`. In 2.2.0 a missing folder raised nothing and gave an empty list of migrations. |

## Where the error happened

Every `BeanieError` has four optional attributes, `database`, `collection`,
`document_id` and `field`. They are `None` unless Beanie knows the place.
Beanie fills them on the errors of the driver (reads and writes of documents),
on the errors about the state of a document (`DocumentNotFoundError`,
`RevisionConflictError`, `DocumentNotSavedError`, `StateNotSavedError` and the
like), on `StoredDataError`, and on the errors that `init_beanie()` raises
(`database` when the call names one, the database you pass or the one in the
connection string; `collection` once the class is bound to its collection). They hold names and ids only, never a value of a
field.

`field` is the dotted path of the first field of a stored row that does not fit
(`StoredDataError`: `part.code`), the path that was written on a reference
(`UnknownFieldError`: `Item.part.nope`), or the key of the class value
(`UnknownClassValueError`: `_class_id`).

```python
try:
    await item.save()
except BeanieError as e:
    log(e.database, e.collection, e.document_id)
```

The same for an error of init:

```python
try:
    await init_beanie(database=db, document_models=[Note])
except BeanieError as e:
    log(e.database, e.collection)
```

## Errors of pydantic

A document is a pydantic model, so building one checks the values with pydantic, and Beanie does not wrap what pydantic raises. A value of the wrong type raises `pydantic.ValidationError`. It is not a `BeanieError`, it is a `ValueError`, and its text is the one of pydantic:

```python
import pydantic

from beanie import Document


class Note(Document):
    text: str


try:
    Note(text=1)                      # or Note.model_validate({"text": 1})
except pydantic.ValidationError as error:
    print(error.error_count())        # 1
```

Catch `pydantic.ValidationError` for a value that you build in your own code. A stored row that does not fit the model is a different case: Beanie raises `StoredDataError` (see the table above) and keeps the pydantic error as its `__cause__`.

## Warnings

Two warnings are in `beanie.exceptions`. They are not errors: they derive from `UserWarning`, nothing is raised, and the call goes on. Python shows them once for each place. Filter them like any warning, for example `warnings.filterwarnings("error", category=ChangeTrackingWarning)` to turn one into an error in your tests.

- `ChangeTrackingWarning`: a class has a `@before_field_change` hook but `use_state_management` is off. Beanie cannot tell what changed, so the hook runs on every write. It is given when `init_beanie()` sets the class up. Turn state management on (see [State management](state-management.md)) to run the hook only when a watched field changed.
- `StaleEmbeddingWarning`: the stored vector may describe an old text, in two cases. At `init_beanie()`, a class embeds on write but `use_state_management` is off (and some index has no `fingerprint`), so a changed text cannot be noticed on `save()` or `replace()` and only a missing vector is filled in. At an update that does not load the document: an update query changes the source text of a vector index of a class that embeds on write (`auto_embed` on) but not the vector, so the stored vector is out of date. Save the whole document, write the vector in the same update, run the embedding worker, or use an `AutoEmbedIndex` (see [Vector search](vector-search.md)).

## Error codes

Every error class has a `beanie_code` of its own, written in the class. The code is a stable machine name: it does not change after a release, and no two classes share one. An error can carry a more exact code of its own (`code=` at the raise site, for example `model_path_without_dot` on an `InitError`); this table lists the code of the class, which an error made with the text only has. The codes are not derived from the class names by a rule (the codes of the driver wrappers kept the names they had before); this table is the list.

| Code | Error |
|---|---|
| `access` | `AccessError` |
| `account_not_linked` | `AccountNotLinkedError` |
| `admin_settings` | `AdminSettingsError` |
| `analysis` | `AnalysisError` |
| `anchor_not_found` | `AnchorNotFoundError` |
| `assistant` | `AssistantError` |
| `assistant_key_not_found` | `AssistantKeyNotFoundError` |
| `assistant_provider_not_found` | `AssistantProviderNotFoundError` |
| `auth` | `AuthError` |
| `auth_explained_refusal` | `AuthExplainedRefusalError` |
| `auth_refusal` | `AuthRefusedError` |
| `auth_service_unavailable` | `AuthServiceUnavailableError` |
| `auth_setup` | `AuthSetupError` |
| `auth_unavailable` | `AuthUnavailableError` |
| `bad_credentials` | `BadCredentialsError` |
| `bad_second_step` | `BadSecondStepError` |
| `bson_failed` | `BsonDriverError` |
| `bulk_write_failed` | `BulkWriteDriverError` |
| `cache` | `CacheError` |
| `cache_backend` | `CacheBackendError` |
| `cell_not_found` | `CellNotFoundError` |
| `change_not_applied` | `ApplyChangesError` |
| `chart` | `ChartError` |
| `chart_extra` | `ChartExtraError` |
| `client_bulk_write_failed` | `ClientBulkWriteDriverError` |
| `code_refused` | `CodeError` |
| `collection_invalid` | `CollectionInvalidDriverError` |
| `collection_not_found` | `CollectionNotFoundError` |
| `collection_not_initialized` | `CollectionNotInitializedError` |
| `connection_failed` | `ConnectionFailureDriverError` |
| `connection_lost` | `AutoReconnectDriverError` |
| `container` | `ContainerError` |
| `csrf` | `CSRFError` |
| `cursor` | `CursorError` |
| `cursor_not_found` | `CursorNotFoundDriverError` |
| `database_mismatch` | `DatabaseMismatchError` |
| `database_refused` | `DatabaseRefusedError` |
| `document_gone` | `DocumentGoneError` |
| `document_not_found` | `DocumentNotFoundError` |
| `document_not_saved` | `DocumentNotSavedError` |
| `driver_configuration_invalid` | `ConfigurationDriverError` |
| `driver_failed` | `DriverError` |
| `duplicate_key` | `DuplicateKeyDriverError` |
| `embedding_dimension` | `EmbeddingDimensionError` |
| `embedding_resume_lost` | `EmbeddingResumeLostError` |
| `embedding_worker_running` | `EmbeddingWorkerRunningError` |
| `encryption_failed` | `EncryptionDriverError` |
| `execution_timeout` | `ExecutionTimeoutDriverError` |
| `expected_count` | `ExpectedCountError` |
| `external` | `ExternalError` |
| `fast_api_setup` | `FastAPISetupError` |
| `file_missing` | `FileMissingError` |
| `file_not_attached` | `FileNotAttachedError` |
| `file_too_large` | `FileTooLargeError` |
| `filter` | `FilterError` |
| `form` | `FormError` |
| `generation` | `GenerationError` |
| `hook_failed` | `HookError` |
| `identifier` | `IdentifierError` |
| `identifier_taken` | `IdentifierTakenError` |
| `identity_conflict` | `IdentityConflictError` |
| `import_interrupted` | `ImportInterruptedError` |
| `init` | `InitError` |
| `integer_overflow` | `OverflowDriverError` |
| `introspection` | `IntrospectionError` |
| `invalid_bson` | `InvalidBSONDriverError` |
| `invalid_document` | `InvalidDocumentDriverError` |
| `invalid_id` | `InvalidIdDriverError` |
| `invalid_id_value` | `InvalidIdError` |
| `invalid_name` | `InvalidNameDriverError` |
| `invalid_operation` | `InvalidOperationDriverError` |
| `invalid_string_data` | `InvalidStringDataDriverError` |
| `ir` | `IRError` |
| `ir_version` | `IRVersionError` |
| `journal` | `JournalError` |
| `jwks_unavailable` | `JWKSUnavailableError` |
| `jwt_setup` | `JWTSetupError` |
| `last_sign_in_method` | `LastSignInMethodError` |
| `link_not_loaded` | `LinkNotLoadedError` |
| `link_target_not_listed` | `LinkTargetNotListedError` |
| `logout_token` | `LogoutTokenError` |
| `malformed_query` | `MalformedQueryError` |
| `mcp_settings` | `McpSettingsError` |
| `merge_conflict` | `MergeConflictError` |
| `mfa_not_configured` | `MFANotConfiguredError` |
| `mfa_state` | `MFAStateError` |
| `migration` | `MigrationError` |
| `migration_annotation` | `MigrationAnnotationError` |
| `migration_definition` | `MigrationDefinitionError` |
| `migration_folder_not_found` | `MigrationFolderNotFoundError` |
| `migration_settings` | `MigrationSettingsError` |
| `missing_dependency` | `MissingDependencyError` |
| `missing_error_code` | `MissingErrorCodeError` |
| `missing_id` | `MissingIdError` |
| `model` | `ModelError` |
| `model_admin` | `ModelAdminError` |
| `model_description` | `ModelDescriptionError` |
| `model_import` | `ModelImportError` |
| `mongodb_version` | `MongoDBVersionError` |
| `nesting_too_deep` | `NestingTooDeepError` |
| `network_timeout` | `NetworkTimeoutDriverError` |
| `no_keys` | `NoKeysError` |
| `no_second_step` | `NoSecondStepError` |
| `not_allowed` | `NotAllowedError` |
| `not_found` | `NotFoundError` |
| `not_primary` | `NotPrimaryDriverError` |
| `not_supported` | `NotSupportedError` |
| `notebook` | `NotebookError` |
| `notebook_busy` | `NotebookBusyError` |
| `notebook_missing_library` | `MissingLibraryError` |
| `notebook_own_image` | `OwnImageError` |
| `notebook_protocol` | `ProtocolError` |
| `notebook_worker_stuck` | `WorkerStuckError` |
| `o_auth` | `OAuthError` |
| `o_auth_setup` | `OAuthSetupError` |
| `object_id` | `ObjectIdError` |
| `operation_failed` | `OperationFailureDriverError` |
| `operator_value` | `OperatorValueError` |
| `panel_refusal` | `PanelRefusalError` |
| `passkey_failed` | `PasskeyError` |
| `path` | `PathError` |
| `policy` | `PolicyError` |
| `policy_settings` | `PolicySettingsError` |
| `pool_wait_timeout` | `WaitQueueTimeoutDriverError` |
| `protocol_failed` | `ProtocolDriverError` |
| `provider_key` | `ProviderKeyError` |
| `query` | `QueryError` |
| `query_store_unavailable` | `QueryStoreUnavailableError` |
| `queue_started` | `QueueStartedError` |
| `reauthentication_required` | `ReauthenticationRequiredError` |
| `recipe` | `RecipeError` |
| `recovery_codes_conflict` | `RecoveryCodesConflictError` |
| `removed_name` | `RemovedNameError` |
| `replace` | `ReplaceError` |
| `revision_changed` | `RevisionChangedError` |
| `revision_conflict` | `RevisionConflictError` |
| `role_conflict` | `RoleConflictError` |
| `role_definition` | `RoleDefinitionError` |
| `role_not_found` | `RoleNotFoundError` |
| `sample_options` | `SampleOptionsError` |
| `search_definition` | `SearchDefinitionError` |
| `search_index_conflict` | `SearchIndexConflictError` |
| `search_index_not_found` | `SearchIndexNotFoundError` |
| `search_index_timeout` | `SearchIndexTimeoutError` |
| `search_not_supported` | `SearchNotSupportedError` |
| `second_factor_required` | `SecondFactorRequiredError` |
| `secret` | `SecretError` |
| `server_selection_timeout` | `ServerSelectionTimeoutDriverError` |
| `snapshot_assignment` | `SnapshotAssignmentError` |
| `snapshot_change` | `SnapshotChangeError` |
| `soft_delete_not_enabled` | `SoftDeleteNotEnabledError` |
| `state` | `StateError` |
| `state_management_off` | `StateManagementOffError` |
| `state_not_saved` | `StateNotSavedError` |
| `state_previous_off` | `StatePreviousOffError` |
| `stored_data_invalid` | `StoredDataError` |
| `stored_value_invalid` | `StoredValueError` |
| `sync_bridge` | `SyncBridgeError` |
| `sync_timeout` | `SyncTimeoutError` |
| `token` | `TokenError` |
| `token_expired` | `TokenExpiredError` |
| `token_not_found` | `TokenNotFoundError` |
| `token_reused` | `TokenReusedError` |
| `too_many_attempts` | `TooManyAttemptsError` |
| `tool` | `ToolError` |
| `tool_argument` | `ToolArgumentError` |
| `unauthenticated` | `UnauthenticatedError` |
| `unknown_class_value` | `UnknownClassValueError` |
| `unknown_field` | `UnknownFieldError` |
| `unknown_policy` | `UnknownPolicyError` |
| `unknown_provider` | `UnknownProviderError` |
| `unsupported_hash` | `UnsupportedHashError` |
| `update` | `UpdateError` |
| `usage` | `UsageError` |
| `user_not_found` | `UserNotFoundError` |
| `vector_filter_not_allowed` | `VectorFilterNotAllowedError` |
| `vector_index_not_found` | `VectorIndexNotFoundError` |
| `view_changed` | `ViewChangedError` |
| `view_not_initialized` | `ViewNotInitializedError` |
| `weak_password` | `WeakPasswordError` |
| `write_concern_failed` | `WriteConcernDriverError` |
| `write_concern_timeout` | `WTimeoutDriverError` |
| `write_failed` | `WriteDriverError` |
| `wrong_code` | `WrongCodeError` |

## Old names

Ten names of Beanie 2.2.0 still import, and each gives a `DeprecationWarning` that names the new class. They are the same classes, so an old `except` clause keeps catching the new error. A traceback and a log line show the new name.

| Old name | New name |
|---|---|
| `ApplyChangesException` | `ApplyChangesError` |
| `CollectionWasNotInitialized` | `CollectionNotInitializedError` |
| `DocumentNotFound` | `DocumentNotFoundError` |
| `DocumentWasNotSaved` | `DocumentNotSavedError` |
| `MigrationException` | `MigrationError` |
| `NotSupported` | `NotSupportedError` |
| `RevisionIdWasChanged` | `RevisionConflictError` |
| `StateManagementIsTurnedOff` | `StateManagementOffError` |
| `StateNotSaved` | `StateNotSavedError` |
| `ViewWasNotInitialized` | `ViewNotInitializedError` |

```text
importing DocumentNotFound from beanie.exceptions gives:
DeprecationWarning: DocumentNotFound is deprecated, use DocumentNotFoundError. It will be removed in a future release.
```

Seven names are removed and have no replacement: `Deprecation`, `UnionDocNotInited`, `UnionHasNoRegisteredDocs`, `DocWasNotRegisteredInUnionClass`, `DocumentAlreadyCreated`, `ViewHasNoSettings`, `WrongDocumentUpdateStrategy`. Reading one raises `RemovedNameError`, a `BeanieError` that is also an `ImportError`, so an `except ImportError` around the import catches it; its text says it was removed.

`hasattr()` and `getattr(module, name, default)` do not turn this error into `False` or the default, because it is an `ImportError` and not an `AttributeError` (Python does not allow one exception class to have both as bases). Both raise `RemovedNameError`. To test whether a removed name is there, import it:

```python
import beanie.exceptions

hasattr(beanie.exceptions, "UnionDocNotInited")  # raises RemovedNameError

try:
    old_error = beanie.exceptions.UnionDocNotInited
except ImportError:  # RemovedNameError is an ImportError
    old_error = None
```

The same holds for a removed name of the `beanie` package, such as `DocumentWithSoftDelete`. Code that must run on Beanie 2 and 3 uses the `try`/`except ImportError` form (`from beanie.exceptions import UnionDocNotInited` raises the same error). `mock.patch` on a removed name meets the error, and so does a tool that calls `hasattr` or `getattr` on one directly; removed names are not in `dir()`, so a tool that lists the names of a module does not ask for them.

Names that only early v3 drafts had (`InvalidQuery`, `InvalidInit`, `InvalidModel` and the like) do not exist. Use the names above that end with `Error`.

## The cause of an error

When Beanie turns another error into one of its own, it keeps the first one as the cause: `raise BeanieError(...) from error`. The traceback shows both, and `error.__cause__` is the original.

One place cuts the cause on purpose, with `raise ... from None`, because the text of the original could hold a secret that would then reach the traceback and the log:

- **The connection string of the notebook login** (`parse_login` in `beanie/notebook/_container/login.py`, used by the runner of the [container notebook](../batteries/admin-notebook-container.md)). The driver may repeat a part of the string in its message, and the password is a part of the string. The error is a `ContainerError`; its text carries the words of the driver with the password replaced by `***`, and the driver error itself is not shown (it is not set as `__cause__`).

What a person sees for a connection string with a bad port:

```python
from beanie.notebook._container.login import parse_login

try:
    parse_login("mongodb://ann:s3cret@db.example.com:notaport/")
except Exception as error:
    print(error)
    # the connection string of the notebook login cannot be read: Port contains
    # non-digit characters. Hint: username and password must be escaped
    # according to RFC 3986, use urllib.parse.quote_plus
    print(error.__cause__)
    # None
```

The text does not show the string, and there is no driver error in the traceback.

To see the full text of the cause when you need it for a fix, reproduce the failure where the secret is yours to see. For the connection string, run the check of the driver on your own machine: `python -c "from pymongo.uri_parser import parse_uri; parse_uri('<your string>')"` prints the full message in your terminal only.

This is the only place that cuts the cause to keep a secret out of the traceback and the log. Other places may replace a small input error (a bad value, a bad id, a bad option) with a clear Beanie message and no cause, because the original adds nothing. Where Beanie wraps an error of the driver or of your own code, it keeps the original in `__cause__`; take it from there when you catch it.

## Other layers

The parts of Beanie that have their own errors keep them under the same bases. `AuthError` and its children (`WeakPasswordError`, `IdentifierTakenError`, `TokenError`, `OAuthError` and the others) are in [Auth](../batteries/auth.md); `StarletteBackend` also raises `CSRFRejectedError` (a `CSRFError` and `AuthenticationError`, `beanie_code = "csrf"`) when CSRF validation fails. What a person or a client sent wrong (`WeakPasswordError`, `TokenError`, `LogoutTokenError`, `IdentifierError`, `UnknownProviderError`) is a refusal (`AuthRefusedError`), not a `UsageError`: a wrong setup is `AuthSetupError`, a wrong input is a refusal with a status for the web answer. The admin panel and the introspection tools have errors of their own (`FilterError`, `AnalysisError`, `IntrospectionError` and its children `ModelDescriptionError` and `ModelImportError`) that derive from the bases above. Every error class is defined in `beanie.exceptions` and imported from there, including `BulkWriteDriverError` and `DuplicateKeyDriverError`; other wrappers of driver errors remain internal (catch the pymongo driver class or `ExternalError`). `OAuthError`, `NotebookError` and `ContainerError` name their case in `beanie_code` like every other error (for example `error.beanie_code == "cancelled"` for a login that was cancelled); they have no second field `code`.
