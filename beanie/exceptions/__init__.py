"""
The errors of the core of Beanie.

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

Names end with `Error`. The 10 names of Beanie 2.2.0 that have a successor
(`DocumentNotFound`, `NotSupported`, ...) still import and warn: the table
`_renames.json` serves them. The names that only early v3 had are gone.

The package has one private module per area (`_core`, `_access`, `_auth`, `_admin`, ...).
Every error is imported from here, `from beanie.exceptions import AuthError`;
the root `beanie` and the roots of the batteries do not export errors.
"""

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from beanie.exceptions._starlette import CSRFRejectedError

from beanie.exceptions._access import (
    AccessError,
    DatabaseRefusedError,
    ExpectedCountError,
    InvalidIdError,
    PolicyError,
    PolicySettingsError,
    RoleNotFoundError,
    TokenNotFoundError,
    UserNotFoundError,
)
from beanie.exceptions._admin import (
    AdminSettingsError,
    AnalysisError,
    AssistantError,
    AssistantKeyNotFoundError,
    AssistantProviderNotFoundError,
    AuthUnavailableError,
    CellNotFoundError,
    CollectionNotFoundError,
    ContainerError,
    FilterError,
    FormError,
    JournalError,
    MissingLibraryError,
    ModelAdminError,
    NotebookBusyError,
    NotebookError,
    OwnImageError,
    PanelRefusalError,
    PathError,
    ProtocolError,
    ProviderKeyError,
    SecretError,
    WorkerStuckError,
)
from beanie.exceptions._auth import (
    AccountNotLinkedError,
    AuthError,
    AuthExplainedRefusalError,
    AuthRefusedError,
    AuthServiceUnavailableError,
    AuthSetupError,
    BadCredentialsError,
    BadSecondStepError,
    CSRFError,
    IdentifierError,
    IdentifierTakenError,
    IdentityConflictError,
    ImportInterruptedError,
    JWKSUnavailableError,
    JWTSetupError,
    LastSignInMethodError,
    LogoutTokenError,
    MFANotConfiguredError,
    MFAStateError,
    NoSecondStepError,
    NotAllowedError,
    OAuthError,
    OAuthSetupError,
    PasskeyError,
    ReauthenticationRequiredError,
    RecoveryCodesConflictError,
    RoleConflictError,
    RoleDefinitionError,
    SecondFactorRequiredError,
    TokenError,
    TokenExpiredError,
    TokenReusedError,
    TooManyAttemptsError,
    UnauthenticatedError,
    UnknownPolicyError,
    UnknownProviderError,
    UnsupportedHashError,
    WeakPasswordError,
    WrongCodeError,
    retry_seconds,
)
from beanie.exceptions._charts import (
    ChartError,
    ChartExtraError,
)
from beanie.exceptions._core import (
    AnchorNotFoundError,
    ApplyChangesError,
    BeanieError,
    CacheBackendError,
    CacheError,
    ChangeTrackingWarning,
    CollectionNotInitializedError,
    CursorError,
    DatabaseMismatchError,
    DocumentGoneError,
    DocumentNotFoundError,
    DocumentNotSavedError,
    EmbeddingDimensionError,
    EmbeddingResumeLostError,
    EmbeddingWorkerRunningError,
    ExternalError,
    FileMissingError,
    FileNotAttachedError,
    FileTooLargeError,
    HookError,
    InitError,
    LinkNotLoadedError,
    LinkTargetNotListedError,
    MergeConflictError,
    MigrationDefinitionError,
    MigrationError,
    MissingDependencyError,
    MissingIdError,
    ModelError,
    MongoDBVersionError,
    NestingTooDeepError,
    NoKeysError,
    NotFoundError,
    NotSupportedError,
    ObjectIdError,
    OperatorValueError,
    QueryError,
    QueueStartedError,
    RemovedNameError,
    ReplaceError,
    RevisionChangedError,
    RevisionConflictError,
    SearchDefinitionError,
    SearchIndexConflictError,
    SearchIndexNotFoundError,
    SearchIndexTimeoutError,
    SearchNotSupportedError,
    SnapshotAssignmentError,
    SnapshotChangeError,
    SoftDeleteNotEnabledError,
    StaleEmbeddingWarning,
    StateError,
    StateManagementOffError,
    StateNotSavedError,
    StatePreviousOffError,
    StoredDataError,
    StoredValueError,
    SyncBridgeError,
    SyncTimeoutError,
    UnknownClassValueError,
    UnknownFieldError,
    UpdateError,
    UsageError,
    VectorFilterNotAllowedError,
    VectorIndexNotFoundError,
    ViewChangedError,
    ViewNotInitializedError,
)
from beanie.exceptions._driver import (
    BulkWriteDriverError,
    DuplicateKeyDriverError,
)
from beanie.exceptions._explore import (
    CodeError,
    MalformedQueryError,
    QueryStoreUnavailableError,
    RecipeError,
)
from beanie.exceptions._fastapi import (
    FastAPISetupError,
)
from beanie.exceptions._introspection import (
    GenerationError,
    IntrospectionError,
    IRError,
    IRVersionError,
    ModelDescriptionError,
    ModelImportError,
    SampleOptionsError,
)
from beanie.exceptions._mcp import (
    McpSettingsError,
    ToolArgumentError,
    ToolError,
)
from beanie.exceptions._migrations import (
    MigrationAnnotationError,
    MigrationFolderNotFoundError,
    MigrationSettingsError,
)

__all__ = [
    "AccessError",
    "AccountNotLinkedError",
    "AdminSettingsError",
    "AnalysisError",
    "AnchorNotFoundError",
    "ApplyChangesError",
    "AssistantError",
    "AssistantKeyNotFoundError",
    "AssistantProviderNotFoundError",
    "AuthError",
    "AuthExplainedRefusalError",
    "AuthRefusedError",
    "AuthServiceUnavailableError",
    "AuthSetupError",
    "AuthUnavailableError",
    "BadCredentialsError",
    "BadSecondStepError",
    "BeanieError",
    "BulkWriteDriverError",
    "CSRFError",
    "CSRFRejectedError",
    "CacheBackendError",
    "CacheError",
    "CellNotFoundError",
    "ChangeTrackingWarning",
    "ChartError",
    "ChartExtraError",
    "CodeError",
    "CollectionNotFoundError",
    "CollectionNotInitializedError",
    "ContainerError",
    "CursorError",
    "DatabaseMismatchError",
    "DatabaseRefusedError",
    "DocumentGoneError",
    "DocumentNotFoundError",
    "DocumentNotSavedError",
    "DuplicateKeyDriverError",
    "EmbeddingDimensionError",
    "EmbeddingResumeLostError",
    "EmbeddingWorkerRunningError",
    "ExpectedCountError",
    "ExternalError",
    "FastAPISetupError",
    "FileMissingError",
    "FileNotAttachedError",
    "FileTooLargeError",
    "FilterError",
    "FormError",
    "GenerationError",
    "HookError",
    "IRError",
    "IRVersionError",
    "IdentifierError",
    "IdentifierTakenError",
    "IdentityConflictError",
    "ImportInterruptedError",
    "InitError",
    "IntrospectionError",
    "InvalidIdError",
    "JWKSUnavailableError",
    "LastSignInMethodError",
    "LinkNotLoadedError",
    "MFAStateError",
    "JWTSetupError",
    "JournalError",
    "LinkTargetNotListedError",
    "LogoutTokenError",
    "MFANotConfiguredError",
    "MalformedQueryError",
    "McpSettingsError",
    "MergeConflictError",
    "MigrationAnnotationError",
    "MigrationDefinitionError",
    "MigrationError",
    "MigrationFolderNotFoundError",
    "MigrationSettingsError",
    "MissingDependencyError",
    "MissingIdError",
    "MissingLibraryError",
    "ModelAdminError",
    "ModelDescriptionError",
    "ModelError",
    "ModelImportError",
    "MongoDBVersionError",
    "NestingTooDeepError",
    "NoKeysError",
    "NoSecondStepError",
    "NotAllowedError",
    "NotFoundError",
    "NotSupportedError",
    "NotebookBusyError",
    "NotebookError",
    "OAuthError",
    "OAuthSetupError",
    "ObjectIdError",
    "OperatorValueError",
    "OwnImageError",
    "PanelRefusalError",
    "PasskeyError",
    "PathError",
    "PolicyError",
    "PolicySettingsError",
    "ProtocolError",
    "ProviderKeyError",
    "QueryError",
    "QueryStoreUnavailableError",
    "QueueStartedError",
    "ReauthenticationRequiredError",
    "RecoveryCodesConflictError",
    "RecipeError",
    "RemovedNameError",
    "ReplaceError",
    "RevisionChangedError",
    "RevisionConflictError",
    "RoleConflictError",
    "RoleDefinitionError",
    "RoleNotFoundError",
    "SampleOptionsError",
    "SearchDefinitionError",
    "SearchIndexConflictError",
    "SearchIndexNotFoundError",
    "SearchIndexTimeoutError",
    "SearchNotSupportedError",
    "SecondFactorRequiredError",
    "SecretError",
    "SnapshotAssignmentError",
    "SnapshotChangeError",
    "SoftDeleteNotEnabledError",
    "StaleEmbeddingWarning",
    "StateError",
    "StateManagementOffError",
    "StateNotSavedError",
    "StatePreviousOffError",
    "StoredDataError",
    "StoredValueError",
    "SyncBridgeError",
    "SyncTimeoutError",
    "TokenError",
    "TokenExpiredError",
    "TokenNotFoundError",
    "TokenReusedError",
    "TooManyAttemptsError",
    "WrongCodeError",
    "retry_seconds",
    "ToolArgumentError",
    "ToolError",
    "UnauthenticatedError",
    "UnknownClassValueError",
    "UnknownFieldError",
    "UnknownPolicyError",
    "UnknownProviderError",
    "UnsupportedHashError",
    "UpdateError",
    "UsageError",
    "UserNotFoundError",
    "VectorFilterNotAllowedError",
    "VectorIndexNotFoundError",
    "ViewChangedError",
    "ViewNotInitializedError",
    "WeakPasswordError",
    "WorkerStuckError",
]


# The removed names of Beanie 2: reading one raises the error that says it was
# removed, not a bare AttributeError.
def __getattr__(name: str) -> Any:
    if name == "CSRFRejectedError":
        from beanie.exceptions._starlette import CSRFRejectedError

        CSRFRejectedError.__module__ = __name__
        globals()[name] = CSRFRejectedError
        return CSRFRejectedError

    # imported here: the table of renames itself needs the exceptions
    from beanie._moved import old_names

    return old_names(__name__, extra_frames=1)(name)


# The names of this package are defined in its private submodules (so the files
# stay small); they count as public by the package path, so `__module__` is the
# package, as in Pydantic. A test checks that each of these names is defined in
# a file of this package.
def _publish() -> None:
    namespace = globals()
    for name in __all__:
        value = namespace.get(name)
        if value is not None and getattr(value, "__module__", "").startswith(
            __name__ + "._"
        ):
            value.__module__ = __name__


_publish()
del _publish
