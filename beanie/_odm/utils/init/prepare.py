"""add_database(): the models of an initialised application in another
database."""

from collections.abc import Sequence
from types import EllipsisType

from pymongo.asynchronous.database import AsyncDatabase

from beanie._odm.database_context import (
    Database,
    add_known_database,
    bound_database,
    validate_database_name,
)
from beanie._odm.enums import ViewChange
from beanie._odm.utils.error_context import in_database
from beanie._odm.utils.init.document import DocumentInitializer
from beanie._odm.utils.init.options import InitOptions
from beanie._odm.utils.init.server_info import ServerInfo
from beanie._odm.utils.init.shared import check_models_given, get_model
from beanie._odm.utils.init.view import ViewInitializer, resolve_view_change
from beanie._odm.views import View
from beanie.documents import Document


def _in_prepare_order(models: list[type]) -> list[type]:
    """Documents before views, a parent before its children."""
    return sorted(
        models,
        key=lambda model: (
            issubclass(model, View),
            len(model.__mro__),
        ),
    )


async def add_database(
    database: AsyncDatabase,
    *,
    name: str | None = None,
    document_models: Sequence[type[Document] | type[View] | str],
    allow_index_dropping: bool = False,
    recreate_views: bool = False,
    skip_indexes: bool = False,
    skip_search_indexes: bool = False,
    wait_for_search_indexes: bool = False,
    search_index_poll_interval: float = 2.0,
    search_index_timeout: float = 300.0,
    on_view_change: ViewChange | str | EllipsisType = ...,
    manage_schema: bool = False,
) -> Database:
    """
    Make `database` ready for the models you name in `document_models`, as
    `init_beanie` does: time series collections, indexes, search indexes and
    views. Call it once for every extra database you use with `with db:`, for
    example when a tenant is created. `name` sets the alias under which
    `Model.beanie_model.database(name)` finds it (defaults to `database.name`).
    `manage_schema=True` writes the `$jsonSchema` validators of the models into
    the database (see `init_beanie`), the setting of a class beats it. It does
    not change the database the models use by default. The models are always
    named: there is no guessing them from earlier calls.

    ```python
    await init_beanie(database=main_db, document_models=[Product])
    tenant = await add_database(tenant_db, name="tenant", document_models=[Product])
    async with tenant:
        await Product.find().to_list()
    ```
    """
    handle = Database(database)
    alias = (
        database.name
        if name is None
        else validate_database_name(name, where="add_database")
    )
    with in_database(database.name):
        check_models_given(
            document_models, "add_database() needs the models.", "add_database"
        )
        models: list[type] = _in_prepare_order(
            [
                get_model(m) if isinstance(m, str) else m
                for m in document_models
            ]
        )
        server_info = ServerInfo()
        await server_info.load(database)
        documents = DocumentInitializer(
            database=database,
            options=InitOptions(
                allow_index_dropping=allow_index_dropping,
                skip_indexes=skip_indexes,
                skip_search_indexes=skip_search_indexes,
                wait_for_search_indexes=wait_for_search_indexes,
                search_index_poll_interval=search_index_poll_interval,
                search_index_timeout=search_index_timeout,
                manage_schema=manage_schema,
            ),
            server_info=server_info,
        )
        documents.inited_classes = list(models)
        views = ViewInitializer(
            database=database,
            fast_start=False,
            server_info=server_info,
            on_view_change=resolve_view_change(on_view_change, recreate_views),
        )
        add_known_database(models, database, name=alias)
        with bound_database(database):
            for model in models:
                if issubclass(model, Document):
                    await documents.prepare_document(model)
                elif issubclass(model, View):
                    await views.prepare_view(model)
            await documents.apply_schemas()
    return handle
