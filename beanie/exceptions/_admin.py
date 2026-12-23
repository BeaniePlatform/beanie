"""The errors of the area `admin`."""

from typing import Any

from beanie.exceptions._core import (
    BeanieError,
    ExternalError,
    ModelError,
    NotFoundError,
    QueryError,
    StateError,
    UsageError,
)


class AdminSettingsError(UsageError):
    """The panel is set up wrongly: a missing or too short secret, no auth."""

    beanie_code = "admin_settings"


class FormError(UsageError):
    """A value sent from a form or a request cannot be read or may not be used."""

    beanie_code = "form"


class SecretError(UsageError):
    """A `Secret` is used in a way it does not allow (copied, saved)."""

    beanie_code = "secret"


class AnalysisError(UsageError):
    """A step that cannot be used, said in plain words."""

    beanie_code = "analysis"


class AssistantError(StateError):
    """The assistant cannot do this now; the text is safe to show."""

    beanie_code = "assistant"


class FilterError(QueryError):
    """A condition that cannot be turned into a filter."""

    beanie_code = "filter"


class PathError(QueryError):
    """A path that leads nowhere in a document."""

    beanie_code = "path"


class JournalError(ExternalError):
    """The journal cannot be written, so the change is not made."""

    beanie_code = "journal"


class ModelAdminError(ModelError):
    """A ModelAdmin or a model list that cannot be used, said in plain words."""

    beanie_code = "model_admin"


class NotebookError(StateError):
    """
    A notebook cannot do what was asked; the text is safe to show.
    `beanie_code` names the case, so a page can say it without carrying text
    in an address.
    """

    beanie_code = "notebook"

    def __init__(
        self, message: str, code: str = "error", *, hint: str | None = None
    ) -> None:
        super().__init__(message, hint=hint, code=code)


class NotebookBusyError(NotebookError):
    """A cell of this notebook is running already."""

    beanie_code = "notebook_busy"


class ProtocolError(NotebookError, ValueError):
    """A kernel protocol line broke the rules; the session is stopped."""

    beanie_code = "notebook_protocol"


class WorkerStuckError(NotebookError):
    """The notebook worker stopped reading messages from its supervisor."""

    beanie_code = "notebook_worker_stuck"


class OwnImageError(NotebookError):
    """The user notebook image cannot provide the models the panel expects."""

    beanie_code = "notebook_own_image"


class MissingLibraryError(NotebookError, ImportError):
    """A library needed for a notebook conversion is not in the image."""

    beanie_code = "notebook_missing_library"


class ProviderKeyError(UsageError):
    """A provider key cannot be used as asked; the text is safe to show (it
    has no secrets)."""

    beanie_code = "provider_key"


class ContainerError(NotebookError):
    """
    The container mode cannot do what was asked. `beanie_code` names the case
    (`exists`, `limit`, `image`, `profile`, `engine`, `runner`), `beanie_hint`
    says how to fix it. The text is safe to show and has no hint in it: a
    page shows the hint once, after the text.
    """

    beanie_code = "container"

    def __init__(
        self, message: str, code: str = "error", *, hint: str | None = None
    ) -> None:
        super().__init__(message, code, hint=hint)


class PanelRefusalError(BeanieError):
    """Raised by the guard; the application answers it with `response`."""

    beanie_code = "panel_refusal"

    def __init__(self, response: Any) -> None:
        super().__init__(
            "the panel refused the request",
            hint="The application answers with the response that is attached; nobody calls this directly.",
        )
        self.response = response


class AuthUnavailableError(ExternalError):
    """Who is asking cannot be found out right now (the store of the
    sessions is away). The request is answered 503, nobody is logged out."""

    beanie_code = "auth_unavailable"


class CellNotFoundError(NotFoundError):
    """The notebook has no cell with this id."""

    beanie_code = "cell_not_found"


class AssistantProviderNotFoundError(NotFoundError):
    """The assistant has no provider of this name."""

    beanie_code = "assistant_provider_not_found"


class AssistantKeyNotFoundError(NotFoundError):
    """No key is stored for the provider of the assistant."""

    beanie_code = "assistant_key_not_found"


class CollectionNotFoundError(NotFoundError):
    """The database has no collection of this name."""

    beanie_code = "collection_not_found"
