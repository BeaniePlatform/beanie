from typing import TYPE_CHECKING, Any, ClassVar

from pymongo.asynchronous.collection import AsyncCollection
from pymongo.asynchronous.database import AsyncDatabase

from beanie._deprecation import warn_member
from beanie._odm.database_context import collection_of, resolve_database
from beanie._odm.settings.base import ItemSettings

if TYPE_CHECKING:
    from beanie._odm.namespaces import NameGroup


class GettersModelInterface:
    # the group that holds the work of the flat names below
    beanie_model: "ClassVar[NameGroup[Any]]"

    @classmethod
    def get_settings(cls) -> ItemSettings:
        warn_member("Model.get_settings()")
        return cls.beanie_model.settings

    @classmethod
    def get_pymongo_collection(
        cls, database: AsyncDatabase | None = None
    ) -> AsyncCollection:
        """
        The collection of the model: in `database` if given, else in the
        database of the active `Database` block, else in the database
        the model was initialised with.
        """
        return collection_of(cls, database)

    @classmethod
    def get_pymongo_database(
        cls, database: AsyncDatabase | None = None
    ) -> AsyncDatabase:
        """
        The database of the model: `database` if given, else the one of the
        active `Database` block, else the one the model was initialised
        with. The same rule as `get_pymongo_collection`.
        """
        return resolve_database(cls, database)

    @classmethod
    def get_collection_name(cls) -> str | None:
        warn_member("Model.get_collection_name()")
        return cls.beanie_model.collection_name

    @classmethod
    def get_bson_encoders(cls) -> Any:
        warn_member("Model.get_bson_encoders()")
        return cls.beanie_model.bson_encoders
