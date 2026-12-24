"""BEANI-2081 S1 (design note on the task): every module-level mutable
container of the ODM, the cache, the encryption and the wire code is either
registered with `beanie._odm.process_state` (so `reset()` clears it) or listed
in ALLOWED with the reason it needs no clearing. A new container that is in
neither fails here; an allowed entry that is gone or registered fails too.

The scan reads the Python files with `ast`. A container is the right side of a
module-level assignment that is a dict, set or list display or call, a
`defaultdict`, a `WeakKeyDictionary`, a `WeakValueDictionary` or a
`ContextVar`."""

import ast
import importlib
import pkgutil
import warnings

from beanie._odm import process_state
from tests.support.process import REPOSITORY

ROOT = REPOSITORY
SCANNED = ("beanie",)
CALLS = {
    "dict",
    "set",
    "list",
    "defaultdict",
    "OrderedDict",
    "WeakKeyDictionary",
    "WeakValueDictionary",
    "ContextVar",
    "deque",
    "Counter",
    "WeakSet",
}

# "module path:name" -> why `reset()` need not clear it
ALLOWED = {
    "beanie/_odm/fields/stored_file.py:_FIELDS": "memo by class of names read from its annotations",
    "beanie/_odm/fields/reference.py:_HANDLE_OF": "weak memo of the field handle of a class, written once with the class",
    "beanie/_odm/lifecycle.py:_SHARED": "memo of the marks of a lifecycle, a pure function of its key",
    "beanie/_wire.py:REGISTRY": "the wire enums, filled at import and never cleared",
    "beanie/sync/_bridge.py:_inherited": "keeps the loop of a parent alive, not state of a set-up",
    "beanie/_odm/database_context.py:_setting_up": "flag of the set-up in this context, reset by its own context manager",
    "beanie/_odm/database_context.py:_entered": "entries of the Database blocks that are open in this context",
    "beanie/_odm/fields/sensitive.py:_adapters": "weak memo of the adapter of a class field, a pure function of the class",
    "beanie/_odm/fields/sensitive.py:_cache": "weak memo of the markers of a resolved class",
    "beanie/_odm/settings/config.py:_WARNED_SETTINGS": "weak, by class: classes already warned about legacy Settings; a new class starts absent",
    "beanie/_odm/settings/renamed.py:_told": "weak, by class: the old names a class was told about, a new class starts empty",
    "beanie/_odm/utils/pre_init_links.py:_HAS_LINKS": "weak memo by class, a pure function of the class",
    "beanie/_odm/utils/raw_decode.py:_raw_collections": "memo of the raw view of a collection, dropped when the collection is freed",
    "beanie/_odm/process_state.py:_clears": "the registry itself",
    "beanie/_odm/process_state.py:_forgets": "the registry itself",
    "beanie/platform/introspection/_serialize.py:_MIGRATIONS": "table of the IR upgrades, filled at import (empty until the IR changes)",
    "beanie/_odm/actions.py:ActionRegistry._actions": "weak, by class: the hooks of a class, cleaned and filled again by the init of that class",
    "beanie/_odm/models.py:InspectionResult.errors": "pydantic field default, copied for each instance",
    "beanie/notebook/_guard.py:RightsProfile.sensitive": "pydantic field default, copied for each instance",
    "beanie/_odm/fields/link.py:_open_documents": "documents being opened in this context, restored by its own context manager",
}


def _in_body(body, prefix: str, where: str) -> set[str]:
    found = set()
    for node in body:
        targets, value = [], None
        if isinstance(node, ast.Assign):
            targets, value = node.targets, node.value
        elif isinstance(node, ast.AnnAssign) and node.value:
            targets, value = [node.target], node.value
        if not _is_container(value):
            continue
        for target in targets:
            if isinstance(target, ast.Name) and target.id != "__all__":
                found.add(f"{where}:{prefix}{target.id}")
    return found


def _class_containers(tree: ast.Module, where: str) -> set[str]:
    """The containers written in the body of a class (shared by all its
    instances), named "path:Class.attribute"."""
    found = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ClassDef):
            found |= _in_body(node.body, f"{node.name}.", where)
    return found


def _containers():
    found = set()
    for scanned in SCANNED:
        base = ROOT / scanned
        paths = [base] if base.suffix == ".py" else sorted(base.rglob("*.py"))
        for path in paths:
            where = path.relative_to(ROOT).as_posix()
            tree = ast.parse(path.read_text("utf-8"))
            found |= _in_body(tree.body, "", where)
            found |= _class_containers(tree, where)
    return found


def _is_constant(value) -> bool:
    """A display with entries: a table written in the source, not a state."""
    if isinstance(value, ast.Dict):
        return bool(value.keys)
    if isinstance(value, ast.Set | ast.List):
        return bool(value.elts)
    return False


def _is_container(value) -> bool:
    if _is_constant(value):
        return False
    if isinstance(value, ast.Dict | ast.Set | ast.List):
        return True
    if isinstance(value, ast.Call):
        func = value.func
        name = (
            func.attr
            if isinstance(func, ast.Attribute)
            else getattr(func, "id", "")
        )
        return name in CALLS
    return False


def _import_everything() -> None:
    """A module registers its state when it is imported, so the registry is
    complete only after every module is: the tests do not depend on what an
    earlier test imported. A module of an extra that is not installed is
    skipped (the scan reads its source anyway)."""
    import beanie

    for info in pkgutil.walk_packages(beanie.__path__, "beanie."):
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")  # the old modules warn on import
            try:
                importlib.import_module(info.name)
            except ImportError:
                continue


def test_every_container_is_registered_or_allowed():
    _import_everything()
    registered = process_state.registered()
    unknown = sorted(_containers() - registered - set(ALLOWED))
    assert unknown == [], (
        "a module state that reset() does not know: register it with "
        "beanie._odm.process_state.register, or list it in ALLOWED with the reason"
    )


def test_an_allowed_entry_is_a_container_that_is_not_registered():
    _import_everything()
    containers = _containers()
    registered = process_state.registered()
    assert sorted(set(ALLOWED) - containers) == [], (
        "stale: not a container any more"
    )
    assert sorted(set(ALLOWED) & registered) == [], (
        "registered: take it out of ALLOWED"
    )


def test_reset_clears_what_is_registered():
    from beanie.testing import reset

    cleared = []
    process_state.register("beanie/test:probe", lambda: cleared.append(1))
    try:
        reset()
    finally:
        process_state.unregister("beanie/test:probe")
    assert cleared == [1]


def test_a_registered_name_is_a_real_place():
    """A typo in a name would register a clear for nothing and hide that the
    real container is not covered by the scan: the file of each name exists
    and mentions its last part."""
    _import_everything()
    bad = []
    for name in sorted(process_state.registered()):
        path, _, place = name.partition(":")
        file = ROOT / path
        if not file.is_file() or place.split(".")[-1] not in file.read_text(
            "utf-8"
        ):
            bad.append(name)
    assert bad == []


def test_a_container_in_a_class_body_is_seen():
    tree = ast.parse("class A:\n    _x = {}\n    y = 1\n")
    assert _class_containers(tree, "m.py") == {"m.py:A._x"}


# registered name -> why `InitResult.close()` need not forget part of it
# (BEANI-2081 S4: a state kept per class gives `forget` to the registry)
NOT_PER_CLASS = {
    "beanie/_odm/binding.py:_client_versions": "by client, dropped when the client is freed; a result does not own the client of a user",
    "beanie/_odm/binding.py:_table": "the binding of a class: the put back of the class is what close() does",
    "beanie/_odm/cache.py:_backends": "emptied by the put back of the class (measured: empty after close)",
    "beanie/_odm/cache.py:_dependents": "emptied by the put back of the class (measured: empty after close)",
    "beanie/_odm/cache.py:_linked": "emptied by the put back of the class (measured: empty after close)",
    "beanie/_odm/database_context.py:_current": "the database of the open Database block, not of a class",
    "beanie/_odm/utils/init/class_setup.py:_owners": "emptied by the put back of the class (measured: empty after close)",
    "beanie/_odm/utils/init/class_setup.py:_set_up": "emptied by the put back of the class (measured: no class left)",
    "beanie/_odm/utils/init/document.py:_LOOKED_FOR_PLAIN_NAMES": "the probe runs once per process by design, not state of a result",
    "beanie/_odm/utils/init/orchestrator.py:_LATER_RELEASE": "transient: emptied by the close of the later init",
    "beanie/_odm/utils/init/schema.py:_OPEN": "transient: emptied when the schema step ends",
    "beanie/_odm/utils/sensitive_namespaces.py:_PATHS": "by (database, collection) names, the union of the classes that share a collection: names only, no class is kept",
    "beanie/platform/access/_accounts.py:_MODELS": "owned by the access layer per service and client, not by an InitResult",
}


def test_every_registered_state_forgets_per_class_or_says_why_not():
    _import_everything()
    without = sorted(process_state.registered() - process_state.forgets())
    unknown = [name for name in without if name not in NOT_PER_CLASS]
    assert unknown == [], (
        "a state that is kept per class gives `forget` to "
        "process_state.register (InitResult.close() uses it); a state that "
        "is not, goes into NOT_PER_CLASS with the reason"
    )


def test_a_not_per_class_entry_is_registered_and_has_no_forget():
    _import_everything()
    stale = [
        name
        for name in NOT_PER_CLASS
        if name not in process_state.registered()
        or name in process_state.forgets()
    ]
    assert stale == []
