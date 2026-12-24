"""All errors have one home: beanie.exceptions (#570, decisions 156 and 158).

`beanie.exceptions` is a package with one module per area (core, access,
auth, admin, ...) and re-exports every name. The root `beanie` and the roots
of the batteries do not export errors.
"""

import importlib
import inspect
import pkgutil
from pathlib import Path

import pytest

import beanie
import beanie.exceptions as exceptions

# Optional packages that may be missing; their modules are skipped.
_ERRORS = (BaseException,)


def _modules():
    for info in pkgutil.walk_packages(beanie.__path__, "beanie."):
        if any(part.startswith("_") for part in info.name.split(".")):
            continue
        try:
            yield importlib.import_module(info.name)
        except Exception:
            continue


def _defined_errors():
    found = {}
    for module in _modules():
        # type(): a lazy object (django settings) raises on __class__
        for name, value in vars(module).items():
            if (
                issubclass(type(value), type)
                and issubclass(value, _ERRORS)
                and value.__module__.startswith("beanie")
                and value.__name__ == name
                and not name.startswith("_")
            ):
                found[value] = module.__name__
    return found


def test_every_error_class_is_exported_by_beanie_exceptions():
    missing = []
    for cls in _defined_errors():
        if getattr(exceptions, cls.__name__, None) is not cls:
            missing.append(f"{cls.__module__}.{cls.__name__}")
    assert not missing, (
        "These error classes are not exported by beanie.exceptions: "
        f"{sorted(missing)}"
    )


def test_every_error_class_is_defined_in_the_exceptions_package():
    outside = [
        f"{cls.__module__}.{cls.__name__}"
        for cls in _defined_errors()
        if not cls.__module__.startswith("beanie.exceptions")
        and cls.__module__ not in _THIRD_PARTY_BASES_OK
    ]
    assert not outside, (
        "Error classes defined outside beanie.exceptions (move them to the "
        f"module of their area): {sorted(outside)}"
    )


# Classes that need a base class of an optional package are defined next to
# that package and re-exported lazily by beanie.exceptions.
_THIRD_PARTY_BASES_OK = {
    "beanie.auth.starlette._backend",
}


def _is_old_path_shim(module) -> bool:
    file = getattr(module, "__file__", None)
    if file is not None and file.endswith(".py"):
        return "warn_old_module(" in Path(file).read_text(encoding="utf-8")
    return "warn_old_module(" in inspect.getsource(module)


def test_names_are_not_exported_from_other_modules():
    names = {cls.__name__ for cls in _defined_errors()}
    exported_elsewhere = {}
    for module in _modules():
        if module.__name__.startswith("beanie.exceptions"):
            continue
        if _is_old_path_shim(module):
            # an old path of Beanie 2 that warns and gives the class of its
            # new home (for example beanie.odm.utils.update_merge)
            continue
        for name in getattr(module, "__all__", ()):
            if name in names:
                exported_elsewhere.setdefault(module.__name__, []).append(name)
    assert not exported_elsewhere, (
        f"Errors are exported only by beanie.exceptions: {exported_elsewhere}"
    )


def test_root_exports_no_error():
    assert not [n for n in beanie.__all__ if n.endswith("Error")]
    assert "BeanieError" not in beanie.__all__


def test_exceptions_is_a_package_with_areas():
    assert hasattr(exceptions, "__path__")
    areas = {m.name for m in pkgutil.iter_modules(exceptions.__path__)}
    assert {"_core", "_access", "_auth", "_admin"} <= areas


def test_all_lists_every_public_class():
    listed = set(exceptions.__all__)
    classes = {
        name
        for name, value in vars(exceptions).items()
        if inspect.isclass(value) and issubclass(value, BaseException)
    }
    assert classes <= listed, sorted(classes - listed)


@pytest.mark.parametrize(
    "name", ["BeanieError", "UsageError", "AuthError", "AccessError"]
)
def test_base_classes_import_from_the_package(name):
    assert issubclass(getattr(exceptions, name), Exception)
