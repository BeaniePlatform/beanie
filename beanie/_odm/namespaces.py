"""The name groups of a Document and a View: `beanie_model` (how the class is
set up), `beanie_links` (the links between collections) and `beanie_family`
(the place of the class in a class family). Each group answers one question
and has the same name on the class and on an instance.

The groups read the registry of `binding` and are not written on a class of
the user: one `NameGroup` descriptor on the base class serves every subclass.
It is the only descriptor in the package (checked by
tests/ci/test_descriptors.py). The prefix `beanie_` is reserved: a field of a
model must not start with it (`check_reserved_prefix` in
utils/init/model_checks.py).
"""

from collections.abc import Callable, Mapping
from typing import TYPE_CHECKING, Any, Generic, overload

from pymongo.asynchronous.client_session import AsyncClientSession
from pymongo.asynchronous.collection import AsyncCollection
from pymongo.asynchronous.database import AsyncDatabase
from typing_extensions import TypeVar

from beanie._odm import binding
from beanie._odm.database_context import (
    Database,
    collection_of,
    named_database_of,
    named_databases_of,
    resolve_database,
)
from beanie._odm.enums import ModelType
from beanie._odm.fields.reference import FieldRef, raw_ref
from beanie._odm.models import inspect_collection
from beanie._odm.settings.base import ItemSettings
from beanie._odm.settings.document import DocumentSettings
from beanie._odm.settings.view import ViewSettings
from beanie._odm.stored_keys import StoredKey
from beanie.exceptions import (
    CollectionNotInitializedError,
    UsageError,
    ViewNotInitializedError,
)

if TYPE_CHECKING:
    from bson import DBRef

    from beanie._odm.fields import Link, LinkInfo
    from beanie._odm.models import InspectionResult
    from beanie.documents import Document

PREFIX = "beanie_"

G = TypeVar("G", covariant=True)
K = TypeVar("K", covariant=True, default=G)
S = TypeVar("S", bound=ItemSettings)


class _Group:
    """What the three groups share: the class they are about and, when read
    from an instance, the instance."""

    __slots__ = ("_instance", "_owner")

    def __init__(self, owner: Any, instance: Any = None) -> None:
        self._owner: Any = owner
        self._instance: Any = instance

    def __repr__(self) -> str:
        return f"<{type(self).__name__} of {self._owner.__name__}>"


class ModelGroup(_Group, Generic[S]):
    """`beanie_model`: how the class is set up. The group of a document and
    the group of a view (below) hold the work; the flat names of 2.x
    (`get_settings()` and others) call them and warn."""

    __slots__ = ()

    def _not_set_up(self) -> Exception:
        raise NotImplementedError

    @property
    def settings(self) -> S:
        """The settings that init_beanie stored for the class (they cannot
        be changed). A class that was not set up refuses with a hint."""
        found = binding.settings_of(self._owner)
        if found is None:
            raise self._not_set_up()
        return found

    @property
    def collection_name(self) -> str | None:
        """The name of the collection (None only in the narrow window of
        init before a root class has its name)."""
        return self.settings.name

    @property
    def bson_encoders(self) -> Any:
        return self.settings.bson_encoders

    @property
    def model_type(self) -> Any:
        raise NotImplementedError

    def database(self, name: str | None = None) -> Database:
        """The Beanie `Database` handle of the class: when `name` is None,
        the database of the active `Database` block if one is open, else the
        default database from `init_beanie`; when `name` is given, the named
        database registered for this class."""
        _ = self.settings
        if name is None:
            return Database(resolve_database(self._owner))
        return named_database_of(self._owner, name)

    @property
    def databases(self) -> Mapping[str, Database]:
        """Read-only mapping of all named `Database` handles prepared for
        this class."""
        _ = self.settings
        return named_databases_of(self._owner)

    def pymongo_database(
        self, database: AsyncDatabase | None = None
    ) -> AsyncDatabase:
        """The database of the class: `database` if given, else the one of
        the active `Database` block, else the one of init_beanie."""
        return resolve_database(self._owner, database)

    def pymongo_collection(
        self, database: AsyncDatabase | None = None
    ) -> AsyncCollection:
        """The collection of the class, by the same rule."""
        return collection_of(self._owner, database)


class DocumentModelGroup(ModelGroup[DocumentSettings]):
    """`beanie_model` of a Document."""

    __slots__ = ()

    def _not_set_up(self) -> Exception:
        name = self._owner.__name__
        return CollectionNotInitializedError(
            f"{name} is not set up.",
            hint=f"Call init_beanie with {name} in document_models first. "
            "A subclass is set up on its own, not with its parent.",
        )

    @property
    def model_type(self) -> ModelType:
        return ModelType.Document

    @property
    def use_state_management(self) -> bool:
        return bool(self.settings.use_state_management)

    async def inspect_collection(
        self,
        session: AsyncClientSession | None = None,
        limit: int | None = None,
    ) -> "InspectionResult":
        """Check that the stored documents fit the class."""
        return await inspect_collection(
            self._owner, session=session, limit=limit
        )


class ViewModelGroup(ModelGroup[ViewSettings]):
    """`beanie_model` of a View."""

    __slots__ = ()

    def _not_set_up(self) -> Exception:
        return ViewNotInitializedError(
            f"{self._owner.__name__} is not initialized: pass it to "
            "init_beanie()",
            hint="Pass the view class to init_beanie(document_models=[...]) "
            "first.",
        )

    @property
    def model_type(self) -> ModelType:
        return ModelType.View


class LinksGroup(_Group):
    """`beanie_links`: the links between collections."""

    __slots__ = ()

    @property
    def fields(self) -> "dict[str, LinkInfo] | None":
        """The link fields of the class by name; None until init_beanie
        has set the class up. A class takes none from its parent."""
        return binding.link_fields_of(self._owner)

    def to_ref(self) -> "DBRef":
        """The `DBRef` of the document (an instance only)."""
        if self._instance is None:
            raise UsageError(
                f"{self._owner.__name__}.beanie_links.to_ref() needs a "
                "document: read beanie_links from an instance, not the class",
                hint="Read it from an instance: document.beanie_links.to_ref().",
            )
        return self._instance.to_ref()

    def link_from_id(self, id: Any) -> "Link[Any]":
        """A link to the document of this class with the given id."""
        return self._owner.link_from_id(id)


class FamilyGroup(_Group):
    """`beanie_family`: the place of the class in a class family. A class
    that init_beanie did not set up is in no family."""

    __slots__ = ()

    @property
    def class_id(self) -> str | None:
        """The value the class stores as its class id (None: not set up)."""
        return binding.family_of(self._owner).class_id

    @property
    def class_key(self) -> FieldRef[Any]:
        """A reference to the key the class id is stored under (the name of
        the setting `class_key`); `class_id` is the value of one class."""
        return raw_ref(binding.key_of(self._owner, StoredKey.CLASS))

    @property
    def parent(self) -> "type[Document] | None":
        return binding.family_of(self._owner).parent

    @property
    def root(self) -> type:
        """The class at the top of the family (the class itself if it has no
        parent)."""
        top = self._owner
        while (parent := binding.family_of(top).parent) is not None:
            top = parent
        return top

    @property
    def children(self) -> "Mapping[str, type[Document]]":
        """The classes below this one by class id (a read-only mapping)."""
        return binding.family_of(self._owner).children


class StateKeysGroup(_Group):
    """`beanie_state` read from the class: references to the keys the class
    stores its revision and its deletion mark under (the name of a setting,
    else the one of `v2_compatibility`, else the default). The same names on
    an instance are the values (`DocumentState`)."""

    __slots__ = ()

    @property
    def deleted_at(self) -> FieldRef[Any]:
        return raw_ref(binding.key_of(self._owner, StoredKey.DELETED))

    @property
    def revision_id(self) -> FieldRef[Any]:
        return raw_ref(binding.key_of(self._owner, StoredKey.REVISION))


class NameGroup(Generic[G, K]):
    """The one descriptor of the package: `Note.beanie_model` on the class and
    `note.beanie_model` on an instance give the group of that class. A group
    can give another object on the class than on an instance (`class_side`):
    `beanie_state` is the references to the keys on the class and the state
    of the document on an instance."""

    def __init__(
        self,
        group: Callable[[Any, Any], G],
        class_side: Callable[[Any], K] | None = None,
    ) -> None:
        self._group = group
        self._class_side = class_side

    @overload
    def __get__(self, instance: None, owner: type | None = None) -> K: ...

    @overload
    def __get__(self, instance: Any, owner: type | None = None) -> G: ...

    def __get__(self, instance: Any, owner: type | None = None) -> G | K:
        if instance is None and self._class_side is not None:
            return self._class_side(owner)
        cls = owner if owner is not None else type(instance)
        return self._group(cls, instance)
