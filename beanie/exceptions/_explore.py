"""The errors of the area `explore`."""

from beanie.exceptions._core import ExternalError, QueryError, UsageError


class MalformedQueryError(QueryError):
    """
    A query that is malformed, as the access layer, the MCP server and the
    admin panel report it. It is a `QueryError`, so one `except QueryError`
    catches a bad query in any interface. It is not an `AccessError`: nothing
    was refused, the query is wrong.

    `path` says where the problem is (`pipeline[2]`), so a person or a model
    can fix exactly that part.
    """

    beanie_code = "malformed_query"

    def __init__(
        self,
        message: str,
        *,
        hint: str | None = None,
        path: str | None = None,
    ) -> None:
        super().__init__(f"{path}: {message}" if path else message, hint=hint)
        self.path = path


class RecipeError(UsageError):
    """A recipe is declared wrongly (a parameter of an unknown kind)."""

    beanie_code = "recipe"


class CodeError(MalformedQueryError):
    """Code that the reader does not accept."""

    beanie_code = "code_refused"


class QueryStoreUnavailableError(ExternalError):
    """
    The database that keeps the saved queries cannot be read or written
    (unreachable, a timeout, or the user may not write the service
    collection). The query is not at fault; try again when the database is
    back. An error in the code of a backing is not turned into this one.
    """

    beanie_code = "query_store_unavailable"
