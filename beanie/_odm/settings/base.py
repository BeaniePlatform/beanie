import copy
from datetime import timedelta
from typing import Annotated, Any, Self

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    PrivateAttr,
    StringConstraints,
)
from pymongo.asynchronous.collection import AsyncCollection
from pymongo.asynchronous.database import AsyncDatabase

from beanie._deprecation import warn_member
from beanie._odm.cache import CacheBackend
from beanie._odm.settings.frozen import frozen
from beanie.exceptions import UsageError

# The name of a key Beanie stores next to the fields: not empty, no dot (a dot
# makes the key a path, so the value is written where it is never read) and
# no `$` at the start (an operator).
StoredKeyName = Annotated[
    str, StringConstraints(min_length=1, pattern=r"^[^.$][^.]*$")
]

# A whole number strictly above zero (booleans, floats, strings, zero and
# negative numbers are refused).
PositiveWholeNumber = Annotated[int, Field(gt=0, strict=True)]


class ItemSettings(BaseModel):
    """
    Settings shared by every model that Beanie maps to a collection or a view.

    They are read from the inner `Settings` class of a model. Fields marked
    "filled in at init" are set by Beanie when the model is initialized.
    """

    # The collection name; the class name is used when this is None
    name: str | None = None

    # Caching of query results
    use_cache: bool = False
    cache_capacity: int = 32
    cache_expiration_time: timedelta = timedelta(minutes=10)
    # None keeps cached results in the memory of the process
    cache_backend: CacheBackend | None = None

    # Custom encoders by type, used when a value is written
    bson_encoders: dict[Any, Any] = Field(default_factory=dict)
    # The projection applied when a query does not give one
    projection: dict[str, Any] | None = None

    # How deep links are followed: overall, and for single fields
    max_nesting_depths_per_field: dict[str, int] = Field(default_factory=dict)
    max_nesting_depth: PositiveWholeNumber = 3
    # How many documents a write through a link criterion (or with sort, skip
    # or limit) may select: their ids go to MongoDB in one command of at most
    # 16 MB, and an id takes about 17 bytes
    max_linked_ids: PositiveWholeNumber = 500_000

    # Filled in at init (`bind_database`, `bind_collection`): the database and
    # the collection of the class. Read them with `Model.get_pymongo_database`
    # and `Model.get_pymongo_collection`, which follow active `Database` blocks.
    _database: AsyncDatabase | None = PrivateAttr(default=None)
    _collection: AsyncCollection | None = PrivateAttr(default=None)
    _frozen: bool = PrivateAttr(default=False)

    # The field stamped on every stored document of an inheritance family
    # and the value stored there instead of the class name
    class_key: StoredKeyName = "_class_id"
    class_value: str | None = None
    # The class is the root of an inheritance family
    is_root: bool = False

    # The pymongo objects and the cache backend are not pydantic types
    model_config = ConfigDict(arbitrary_types_allowed=True)

    def freeze(self) -> None:
        """init_beanie: the class is ready, its settings do not change any
        more: not by assignment, and not through its dicts and lists (now
        `FrozenDict` and `FrozenList`), to the full depth. The database and
        the collection (`bind_*`) are not settings and stay."""
        for name, value in list(self.__dict__.items()):
            if isinstance(value, dict | list):
                object.__setattr__(self, name, frozen(value))
        self._frozen = True

    def __deepcopy__(self, memo: dict[int, Any] | None = None) -> Self:
        """A deep copy of the settings that shares the database and the
        collection: a driver object cannot be copied."""
        clone = self.model_copy()
        for name, value in self.__dict__.items():
            object.__setattr__(clone, name, copy.deepcopy(value, memo))
        return clone

    def __getstate__(self) -> dict[Any, Any]:
        """A pickle of the settings has no database and no collection: they
        cannot be pickled, and a revived class is bound again by init."""
        state = dict(super().__getstate__())
        private = dict(state.get("__pydantic_private__") or {})
        private["_database"] = None
        private["_collection"] = None
        state["__pydantic_private__"] = private
        return state

    def __setattr__(self, name: str, value: Any) -> None:
        if self._frozen and not name.startswith("_"):
            raise UsageError(
                f"{name} cannot be changed: the settings of a class are fixed "
                "when init_beanie has set it up.",
                hint="Change the Settings class of the model and call "
                "init_beanie again.",
                code="settings_frozen",
            )
        super().__setattr__(name, value)

    def bind_database(self, database: AsyncDatabase | None) -> None:
        """init_beanie: the database the class was set up with."""
        self._database = database

    def bind_collection(self, collection: AsyncCollection | None) -> None:
        """init_beanie: the collection of the class in that database."""
        self._collection = collection

    @property
    def attached_database(self) -> AsyncDatabase | None:
        """The database of the last init, whatever block is active."""
        return self._database

    @property
    def attached_collection(self) -> AsyncCollection | None:
        """The collection in the database of the last init."""
        return self._collection

    @property
    def pymongo_db(self) -> AsyncDatabase | None:
        warn_member("pymongo_db")
        return self._database

    @property
    def pymongo_collection(self) -> AsyncCollection | None:
        warn_member("pymongo_collection")
        return self._collection
