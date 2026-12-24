"""Verify 2.x compatibility shim modules export all expected 2.x symbols.

Every 2.x deep import path under `beanie.odm.*` and
`beanie.migrations.controllers.*` that has a v3 home must:
1. Resolve every 2.x public symbol to the exact same object as its canonical
   v3 home module.
2. Emit a `DeprecationWarning` naming the deprecated path when imported in a
   fresh interpreter.
3. Exclude intentionally removed 2.x APIs and new-in-3.0-only symbols.
"""

import importlib
import warnings

import pytest

from beanie import _renames
from tests.ci.optional_imports import raised
from tests.support.process import REPOSITORY

ROOT = REPOSITORY / "beanie"

# Canonical map of every 2.x shim module -> {symbol_name: canonical_v3_module}.
# Leaf modules emit DeprecationWarning on module import (warn_old_module).
LEAF_SHIM_EXPORTS: dict[str, dict[str, str]] = {
    "beanie.migrations.controllers.free_fall": {
        "free_fall_migration": "beanie.migrations",
    },
    "beanie.migrations.controllers.iterative": {
        "iterative_migration": "beanie.migrations",
    },
    "beanie.odm.actions": {
        "ActionDirections": "beanie.actions",
        "After": "beanie.actions",
        "Before": "beanie.actions",
        "Delete": "beanie.actions",
        "EventTypes": "beanie.actions",
        "Insert": "beanie.actions",
        "Replace": "beanie.actions",
        "Save": "beanie.actions",
        "SaveChanges": "beanie.actions",
        "Update": "beanie.actions",
        "ValidateOnSave": "beanie.actions",
        "after_event": "beanie.actions",
        "before_event": "beanie.actions",
        "register_action": "beanie.actions",
    },
    "beanie.odm.bulk": {
        "BulkWriter": "beanie.bulk",
    },
    "beanie.odm.custom_types.bson.binary": {
        "BsonBinary": "beanie.fields",
    },
    "beanie.odm.custom_types.decimal": {
        "DecimalAnnotation": "beanie.fields",
    },
    "beanie.odm.documents": {
        "Document": "beanie",
        "MergeStrategy": "beanie.documents",
    },
    "beanie.odm.enums": {
        "SortDirection": "beanie.queries",
    },
    "beanie.odm.fields": {
        "BackLink": "beanie.fields",
        "BeanieObjectId": "beanie.fields",
        "DeleteRules": "beanie.fields",
        "IndexModelField": "beanie.fields",
        "Indexed": "beanie.fields",
        "Link": "beanie.fields",
        "PydanticObjectId": "beanie.fields",
        "WriteRules": "beanie.fields",
    },
    "beanie.odm.operators.find.array": {
        "All": "beanie.operators",
        "ElemMatch": "beanie.operators",
        "Size": "beanie.operators",
    },
    "beanie.odm.operators.find.bitwise": {
        "BitsAllClear": "beanie.operators",
        "BitsAllSet": "beanie.operators",
        "BitsAnyClear": "beanie.operators",
        "BitsAnySet": "beanie.operators",
    },
    "beanie.odm.operators.find.comparison": {
        "Eq": "beanie.operators",
        "GT": "beanie.operators",
        "GTE": "beanie.operators",
        "In": "beanie.operators",
        "LT": "beanie.operators",
        "LTE": "beanie.operators",
        "NE": "beanie.operators",
        "NotIn": "beanie.operators",
    },
    "beanie.odm.operators.find.element": {
        "Exists": "beanie.operators",
        "Type": "beanie.operators",
    },
    "beanie.odm.operators.find.evaluation": {
        "Expr": "beanie.operators",
        "JsonSchema": "beanie.operators",
        "Mod": "beanie.operators",
        "RegEx": "beanie.operators",
        "Text": "beanie.operators",
    },
    "beanie.odm.operators.find.geospatial": {
        "Box": "beanie.operators",
        "GeoIntersects": "beanie.operators",
        "GeoWithin": "beanie.operators",
        "GeoWithinTypes": "beanie.operators",
        "Near": "beanie.operators",
        "NearSphere": "beanie.operators",
    },
    "beanie.odm.operators.find.logical": {
        "And": "beanie.operators",
        "Nor": "beanie.operators",
        "Not": "beanie.operators",
        "Or": "beanie.operators",
    },
    "beanie.odm.operators.update.array": {
        "AddToSet": "beanie.operators",
        "Pop": "beanie.operators",
        "Pull": "beanie.operators",
        "PullAll": "beanie.operators",
        "Push": "beanie.operators",
    },
    "beanie.odm.operators.update.bitwise": {
        "Bit": "beanie.operators",
    },
    "beanie.odm.operators.update.general": {
        "CurrentDate": "beanie.operators",
        "Inc": "beanie.operators",
        "Max": "beanie.operators",
        "Min": "beanie.operators",
        "Mul": "beanie.operators",
        "Rename": "beanie.operators",
        "Set": "beanie.operators",
        "SetOnInsert": "beanie.operators",
        "Unset": "beanie.operators",
    },
    "beanie.odm.queries.aggregation": {
        "AggregationQuery": "beanie.queries",
    },
    "beanie.odm.queries.delete": {
        "DeleteMany": "beanie.queries",
        "DeleteOne": "beanie.queries",
    },
    "beanie.odm.queries.find": {
        "FindMany": "beanie.queries",
        "FindOne": "beanie.queries",
    },
    "beanie.odm.queries.update": {
        "UpdateMany": "beanie.queries",
        "UpdateOne": "beanie.queries",
        "UpdateResponse": "beanie.queries",
    },
    "beanie.odm.settings.timeseries": {
        "Granularity": "beanie.settings",
        "TimeSeriesConfig": "beanie.settings",
    },
    "beanie.odm.utils.init": {
        "init_beanie": "beanie",
    },
    "beanie.odm.utils.update_merge": {
        "MergeConflictError": "beanie.exceptions",
    },
    "beanie.odm.views": {
        "View": "beanie",
    },
}

# Package shims that expose moved symbols via PEP 562 __getattr__ (old_names)
# so importing child submodules does not trigger a spurious parent warning.
PACKAGE_SHIM_EXPORTS: dict[str, dict[str, str]] = {
    "beanie.odm.custom_types": {
        "DecimalAnnotation": "beanie.fields",
    },
}


def _discover_warn_old_modules() -> set[str]:
    found: set[str] = set()
    for tree in (ROOT / "odm", ROOT / "migrations" / "controllers"):
        for path in sorted(tree.rglob("*.py")):
            if "warn_old_module(" not in path.read_text(encoding="utf-8"):
                continue
            parts = list(path.relative_to(ROOT.parent).with_suffix("").parts)
            if parts[-1] == "__init__":
                parts = parts[:-1]
            found.add(".".join(parts))
    return found


def test_every_leaf_shim_module_is_audited() -> None:
    assert _discover_warn_old_modules() == set(LEAF_SHIM_EXPORTS)


@pytest.mark.parametrize(
    "shim_module, expected",
    sorted(LEAF_SHIM_EXPORTS.items()),
)
def test_leaf_shim_exports_match_canonical_v3_symbols(
    shim_module: str, expected: dict[str, str]
) -> None:
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", DeprecationWarning)
        loaded = importlib.import_module(shim_module)

    declared = set(getattr(loaded, "__all__", []))
    assert declared == set(expected), (
        f"{shim_module}.__all__ mismatch: "
        f"missing={sorted(set(expected) - declared)}, "
        f"extra={sorted(declared - set(expected))}"
    )

    for symbol, canonical_module in sorted(expected.items()):
        canonical = importlib.import_module(canonical_module)
        assert getattr(loaded, symbol) is getattr(canonical, symbol)


def test_leaf_shims_emit_deprecation_warning_in_fresh_interpreter() -> None:
    leaf_modules = sorted(LEAF_SHIM_EXPORTS)
    found = raised(
        set(),
        f"""
        import importlib, warnings
        for mod_name in {leaf_modules!r}:
            with warnings.catch_warnings(record=True) as caught:
                warnings.simplefilter("always", DeprecationWarning)
                importlib.import_module(mod_name)
            deprecations = [
                str(w.message)
                for w in caught
                if issubclass(w.category, DeprecationWarning)
            ]
            assert len(deprecations) == 1, (
                f"{{mod_name}}: expected 1 DeprecationWarning, got {{deprecations!r}}"
            )
            assert f"{{mod_name}} is deprecated" in deprecations[0], (
                f"{{mod_name}}: unexpected warning {{deprecations[0]!r}}"
            )
        """,
    )
    assert found is None, found


@pytest.mark.parametrize(
    "submodule",
    [
        "beanie.odm.custom_types.decimal",
        "beanie.odm.custom_types.bson.binary",
    ],
)
def test_custom_types_child_import_emits_only_child_warning(
    submodule: str,
) -> None:
    found = raised(
        set(),
        f"""
        import importlib, warnings
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always", DeprecationWarning)
            importlib.import_module({submodule!r})
        deprecations = [
            str(w.message)
            for w in caught
            if issubclass(w.category, DeprecationWarning)
        ]
        assert len(deprecations) == 1, (
            f"expected 1 DeprecationWarning, got {{deprecations!r}}"
        )
        assert {f"{submodule} is deprecated"!r} in deprecations[0], (
            f"unexpected warning: {{deprecations[0]!r}}"
        )
        assert "beanie.odm.custom_types is deprecated" not in deprecations[0], (
            f"spurious parent warning: {{deprecations[0]!r}}"
        )
        """,
    )
    assert found is None, found


@pytest.mark.parametrize(
    "shim_module, expected",
    sorted(PACKAGE_SHIM_EXPORTS.items()),
)
def test_package_shim_exports_warn_and_match_canonical_v3_symbols(
    shim_module: str, expected: dict[str, str]
) -> None:
    for symbol, canonical_module in sorted(expected.items()):
        found = raised(
            set(),
            f"""
            import importlib, warnings
            warnings.simplefilter("error")
            mod = importlib.import_module({shim_module!r})
            try:
                getattr(mod, {symbol!r})
            except DeprecationWarning as warning:
                assert {f"{shim_module}.{symbol}"!r} in str(warning)
            else:
                raise AssertionError("no DeprecationWarning")
            warnings.simplefilter("ignore")
            val = getattr(mod, {symbol!r})
            canonical = getattr(importlib.import_module({canonical_module!r}), {symbol!r})
            assert val is canonical
            """,
        )
        assert found is None, found


def test_beanie_odm_actions_2x_imports_and_exclusions() -> None:
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", DeprecationWarning)
        from beanie.odm.actions import (
            ActionDirections,
            After,
            Before,
            Delete,
            EventTypes,
            Insert,
            Replace,
            Save,
            SaveChanges,
            Update,
            ValidateOnSave,
            after_event,
            before_event,
            register_action,
        )

    import beanie.actions as canonical

    for name, obj in (
        ("ActionDirections", ActionDirections),
        ("After", After),
        ("Before", Before),
        ("Delete", Delete),
        ("EventTypes", EventTypes),
        ("Insert", Insert),
        ("Replace", Replace),
        ("Save", Save),
        ("SaveChanges", SaveChanges),
        ("Update", Update),
        ("ValidateOnSave", ValidateOnSave),
        ("after_event", after_event),
        ("before_event", before_event),
        ("register_action", register_action),
    ):
        assert obj is getattr(canonical, name)

    with warnings.catch_warnings():
        warnings.simplefilter("ignore", DeprecationWarning)
        shim = importlib.import_module("beanie.odm.actions")

    # Internal 2.x helpers and new-in-3.0-only symbols must not be re-exported.
    for excluded in (
        "ActionRegistry",
        "wrap_with_actions",
        "OnConflict",
        "Restore",
        "SkipActionsOn",
        "before_field_change",
    ):
        assert not hasattr(shim, excluded)


def test_beanie_odm_custom_types_2x_imports() -> None:
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", DeprecationWarning)
        from beanie.odm.custom_types import (
            DecimalAnnotation as pkg_decimal,
        )
        from beanie.odm.custom_types.bson.binary import BsonBinary
        from beanie.odm.custom_types.decimal import (
            DecimalAnnotation as mod_decimal,
        )

    import beanie.fields as canonical

    assert pkg_decimal is canonical.DecimalAnnotation
    assert mod_decimal is canonical.DecimalAnnotation
    assert BsonBinary is canonical.BsonBinary


def test_every_deep_move_entry_in_renames_matches_canonical_object() -> None:
    for entry in _renames.load():
        if entry.kind != "move":
            continue
        if not entry.old_module.startswith(
            ("beanie.odm.", "beanie.migrations.")
        ):
            continue
        assert entry.new_module is not None
        assert entry.new_name is not None
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", DeprecationWarning)
            old_mod = importlib.import_module(entry.old_module)
            old_obj = getattr(old_mod, entry.old_name)
        new_mod = importlib.import_module(entry.new_module)
        new_obj = getattr(new_mod, entry.new_name)
        assert old_obj is new_obj, (
            f"{entry.old_module}.{entry.old_name} != "
            f"{entry.new_module}.{entry.new_name}"
        )
