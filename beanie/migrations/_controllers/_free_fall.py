import inspect
from collections.abc import Awaitable, Callable
from typing import Any

from beanie.documents import Document
from beanie.exceptions import MigrationDefinitionError
from beanie.migrations._controllers._base import (
    BaseMigrationController,
    function_name,
    validated_document_models,
)

FreeFallFunction = Callable[..., Awaitable[Any]]


class FreeFallController(BaseMigrationController):
    """
    Runs one function, handing it the session of the migration.

    The runner only scans a migration class for controllers and never
    calls them, so calling a controller does nothing.
    """

    def __init__(
        self,
        function: FreeFallFunction,
        document_models: list[type[Document]],
    ) -> None:
        super().__init__(function)
        self._models = document_models
        self._wants_self = "self" in inspect.signature(function).parameters

    def __call__(self, *args: Any, **kwargs: Any) -> None:
        return None

    @property
    def models(self) -> list[type[Document]]:
        return self._models

    async def run(self, session: Any) -> None:
        """
        Call the function once and wait for it.

        The function receives the session as a keyword argument, and a
        parameter named `self` (a method written inside a class) is set
        to None. Whatever the function returns is ignored.

        :param session: the database session of the migration
        """
        if self._wants_self:
            await self.function(self=None, session=session)
        else:
            await self.function(session=session)


def free_fall_migration(document_models: list[type[Document]]):
    """
    Mark an async function as a free fall migration.

    The migration runner calls the function once, with a database session,
    and the function does all the work itself. The models that it works
    with are listed here.

        class Forward:
            @free_fall_migration(document_models=[OldNote, Note])
            async def name_to_title(self, session):
                ...

    :param document_models: the Document classes the migration works with
    :return: a decorator that turns the decorated function into the controller
        of the migration
    """
    validated = validated_document_models(document_models)

    def decorate(function: FreeFallFunction) -> FreeFallController:
        if not inspect.iscoroutinefunction(function):
            raise MigrationDefinitionError(
                f"the migration function {function_name(function)} must "
                "be an async function",
                hint="Write the function as `async def` and decorate it with @free_fall_migration(...).",
            )
        return FreeFallController(function, validated)

    return decorate
