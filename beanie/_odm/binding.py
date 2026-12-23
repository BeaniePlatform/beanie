"""What init_beanie knows of each class it has set up: the settings of the
class, the major version of the server, the family of the class (class id,
parent, children), whether it uses soft delete and its link fields.

They are not private attributes of the class of the user. A class that was not
given to `init_beanie` has no entry here, so a subclass does not take the
settings of its parent. The table is never changed in place: `publish` makes a
new one with the entry added and puts it in place with one assignment under a
short lock, so a thread that reads the class sees the old entry or the new
one, never half of an init.
"""

import threading
import weakref
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from types import MappingProxyType
from typing import TYPE_CHECKING, Any

from beanie._odm import process_state
from beanie._odm.stored_keys import STORED_KEYS, StoredKey

if TYPE_CHECKING:
    from beanie.documents import Document

# The version a class has when init_beanie did not read one (fast_start): the
# oldest server that Beanie 3 supports.
DEFAULT_MAJOR_VERSION = 6


def _default_keys() -> Mapping[StoredKey, str]:
    return MappingProxyType({row.key: row.default for row in STORED_KEYS})


def _keys_of_settings(settings: Any) -> Mapping[StoredKey, str]:
    """The stored names the settings of a class resolved at init (a setting
    of the class, else the 2.x name with `v2_compatibility`, else the
    default): the one table that code reads the names of the keys from."""
    return MappingProxyType(
        {row.key: getattr(settings, row.setting) for row in STORED_KEYS}
    )


@dataclass(frozen=True, slots=True)
class Family:
    """The place of a class in a class family (`Settings.is_root`): its class
    id, its parent, and the members below it by class id. A member that is
    set up adds itself to the children of every class above it, but the
    mapping is never changed in place: `add_child` and `set_children` make a
    new Family under the lock and put it in place with one assignment, so a
    reader that holds the children sees what they were."""

    class_id: str | None = None
    parent: "type[Document] | None" = None
    inited: bool = False
    children: "Mapping[str, type[Document]]" = field(
        default_factory=lambda: MappingProxyType({})
    )


@dataclass(frozen=True, slots=True)
class Binding:
    """What init_beanie knows of one class: its settings, the server version
    it was set up on, whether it uses soft delete, and its family."""

    settings: Any
    database_major_version: int = DEFAULT_MAJOR_VERSION
    has_soft_delete: bool = False
    family: Family = field(default_factory=Family)
    # The `LinkInfo` of each link field, built by init after the entry is
    # published; None until then (and for a view)
    link_fields: "dict[str, Any] | None" = None
    # The stored name of each service key (`StoredKey`) of the class
    keys: "Mapping[StoredKey, str]" = field(default_factory=_default_keys)


def major_version(reported: int) -> int:
    """The major version of the server for the registry: the one the server
    reported, or the oldest supported one when none was read (`fast_start` leaves
    the sentinel -1, an unknown server 0)."""
    return reported if reported > 0 else DEFAULT_MAJOR_VERSION


_lock = threading.Lock()
_table: "weakref.WeakKeyDictionary[type, Binding]" = (
    weakref.WeakKeyDictionary()
)


def bound(cls: object) -> Binding | None:
    """The entry of `cls`, or None when init_beanie did not set it up. A thing
    that is not a class (a collection name, None) was not set up either."""
    return _table.get(cls) if isinstance(cls, type) else None


def settings_of(cls: object) -> Any | None:
    """The settings of `cls`, or None when init_beanie did not set it up."""
    entry = bound(cls)
    return None if entry is None else entry.settings


def database_major_version(cls: object) -> int:
    """The major version of the server `cls` was set up on (6 when it was not
    read, or the class is not set up)."""
    entry = bound(cls)
    return (
        DEFAULT_MAJOR_VERSION
        if entry is None
        else entry.database_major_version
    )


# By identity, not by equality: two clients of the same hosts and options are
# equal for the driver, and may still be different clients. Each entry goes
# when its client is freed.
_client_versions: "dict[int, tuple[weakref.ref[Any], int]]" = {}


def record_client_version(client: Any, reported: int) -> None:
    """Remember the major version the server of `client` reported."""
    key = id(client)

    def forget(_: object) -> None:
        # no lock: this runs whenever the client is freed, maybe while this
        # thread holds the lock; a dict read and delete are atomic
        known = _client_versions.get(key)
        if known is not None and known[0]() is None:
            _client_versions.pop(key, None)

    _client_versions[key] = (weakref.ref(client, forget), reported)


def clear_bindings() -> None:
    """Make every class not set up."""
    global _table
    with _lock:
        _table = weakref.WeakKeyDictionary()


def clear_client_versions() -> None:
    """Forget the server version of every client."""
    _client_versions.clear()


process_state.register("beanie/_odm/binding.py:_table", clear_bindings)
process_state.register(
    "beanie/_odm/binding.py:_client_versions", clear_client_versions
)


def client_major_version(client: Any, fallback: int) -> int:
    """The major version the server of `client` reported at init, or
    `fallback` when init never read it."""
    known = _client_versions.get(id(client))
    if known is None or known[0]() is not client:
        return fallback
    return known[1]


def family_of(cls: object) -> Family:
    """The family of `cls`. A class that init_beanie did not set up is in no
    family: it takes nothing of its parent."""
    entry = bound(cls)
    return Family() if entry is None else entry.family


def root_of(cls: object) -> Any:
    """The root of the class family of `cls`: the class itself when it has no
    parent (a root, a class with no family, a class init_beanie did not set
    up)."""
    root = cls
    while (parent := family_of(root).parent) is not None:
        root = parent
    return root


def shares_collection(cls: type, other: type) -> bool:
    """Whether a document of `other` is written into the collection of `cls`:
    `other` is `cls` or a member below it in the class family (`is_root`). A
    subclass without `is_root` has a collection of its own."""
    return other is cls or other in family_of(cls).children.values()


def has_soft_delete(cls: object) -> bool:
    """Whether `cls` was set up with `Settings.use_soft_delete`."""
    entry = bound(cls)
    return False if entry is None else entry.has_soft_delete


def keys_of(cls: object) -> Mapping[StoredKey, str]:
    """The stored names of the service keys of `cls`, one table. A class that
    init_beanie did not set up has the default names."""
    entry = bound(cls)
    return _default_keys() if entry is None else entry.keys


def key_of(cls: object, key: StoredKey) -> str:
    """The name `cls` stores `key` under in the root of a document."""
    return keys_of(cls)[key]


def link_fields_of(cls: object) -> "dict[str, Any] | None":
    """The link fields of `cls` by name, or None when the class is not set up
    (or has not got them yet: a view). A class takes none from its parent."""
    entry = bound(cls)
    return None if entry is None else entry.link_fields


def set_link_fields(cls: type, fields: "dict[str, Any] | None") -> None:
    """Make `fields` the link fields of `cls`, which must be set up (a class
    that is not is left alone)."""
    _put(
        cls,
        lambda entry: (
            None if entry is None else replace(entry, link_fields=fields)
        ),
    )


def publish(
    cls: type,
    settings: Any,
    database_major_version: int = DEFAULT_MAJOR_VERSION,
) -> None:
    """Make `settings` (and the version) the entry of `cls`, at once, in no
    family and without soft delete (a view; a document goes through
    `publish_class`)."""
    restore(cls, Binding(settings, database_major_version))


def _frozen(children: "Mapping[str, type[Document]]") -> Mapping[str, Any]:
    return MappingProxyType(dict(children))


def _put(cls: type, make: Callable[[Binding | None], Binding | None]) -> None:
    """Put the entry that `make` returns for the old entry of `cls` (or None:
    no entry) in place, read and written under one hold of the lock, so no
    other write to the table or to the family of `cls` is lost in between."""
    global _table
    with _lock:
        entry = make(_table.get(cls))
        new: weakref.WeakKeyDictionary[type, Binding] = (
            weakref.WeakKeyDictionary(_table)
        )
        if entry is None:
            new.pop(cls, None)
        else:
            new[cls] = entry
        _table = new


def _change_family(
    cls: type, change: Callable[[Mapping[str, Any]], Mapping[str, Any]]
) -> None:
    """Give `cls` a new Family whose children are `change` of the old ones.
    A class that is not set up is left alone."""

    def make(entry: Binding | None) -> Binding | None:
        if entry is None:
            return None
        children = _frozen(change(entry.family.children))
        return replace(entry, family=replace(entry.family, children=children))

    _put(cls, make)


def add_child(cls: type, name: str, child: type) -> None:
    """Add `child` under `name` to the children of `cls`."""
    _change_family(cls, lambda children: {**children, name: child})


def set_children(cls: type, children: "Mapping[str, type[Document]]") -> None:
    """Make `children` the children of `cls` (a snapshot put back)."""
    _change_family(cls, lambda _: children)


def publish_class(
    cls: type,
    settings: Any,
    database_major_version: int,
    *,
    has_soft_delete: bool,
    class_id: str | None,
    parent: "type[Document] | None",
    inited: bool,
) -> None:
    """The entry that init_beanie writes for `cls`. The children are the ones
    the entry holds at the moment of the write (a member that is set up at the
    same time adds itself to them), never the ones read earlier."""

    def make(entry: Binding | None) -> Binding:
        children = {} if entry is None else entry.family.children
        return Binding(
            settings,
            database_major_version,
            has_soft_delete,
            Family(class_id, parent, inited, _frozen(children)),
            keys=_keys_of_settings(settings),
        )

    _put(cls, make)


def restore(cls: type, entry: Binding | None) -> None:
    """Put `entry` back as the entry of `cls` (None: the class is not set up).
    Used by a failed init to leave the class as it was."""
    _put(cls, lambda _: entry)
