"""A class of error is defined only in `beanie/exceptions/` (BEANI-1084).

`test_exceptions_home.py` looks at the public modules it can import. This one
reads the source of every file under `beanie/`, private modules included, so
an error class hidden in `_description.py` or `_import.py` is found too.

Internal by decision 555 A of Roman: the wrappers of driver errors in
`beanie/_odm/utils/driver_errors.py` (the user catches the driver class or
`ExternalError`). Internal by name: a class whose name starts with `_`.
Mutation: define `class SomethingError(Exception)` in any other file, or
remove a name from the list below, and the test turns red.
"""

import ast
from pathlib import Path

import beanie

ROOT = Path(beanie.__file__).parent
INTERNAL_FILES = {"_odm/utils/driver_errors.py"}
SUFFIXES = ("Error", "Exception", "Warning")


def _base_name(node: ast.expr) -> str:
    if isinstance(node, ast.Attribute):
        return node.attr
    if isinstance(node, ast.Name):
        return node.id
    return ""


def _error_classes() -> dict[str, list[str]]:
    """`{file: [class names]}` of the classes that are errors, by base name."""
    classes: list[tuple[str, str, list[str]]] = []
    for path in ROOT.rglob("*.py"):
        relative = path.relative_to(ROOT).as_posix()
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.ClassDef):
                bases = [_base_name(base) for base in node.bases]
                classes.append((relative, node.name, bases))
    errors = {
        name
        for _, name, bases in classes
        if any(base.endswith(SUFFIXES) for base in bases)
    }
    grew = True
    while grew:
        grew = False
        for _, name, bases in classes:
            if name not in errors and any(base in errors for base in bases):
                errors.add(name)
                grew = True
    found: dict[str, list[str]] = {}
    for relative, name, _ in classes:
        if name in errors:
            found.setdefault(relative, []).append(name)
    return found


def test_an_error_class_is_defined_only_in_the_exceptions_package():
    outside = {
        relative: sorted(name for name in names if not name.startswith("_"))
        for relative, names in _error_classes().items()
        if not relative.startswith("exceptions/")
        and relative not in INTERNAL_FILES
    }
    outside = {relative: names for relative, names in outside.items() if names}
    assert not outside, (
        "Error classes defined outside beanie/exceptions/ (move them to the "
        f"module of their area and import them there): {outside}"
    )


def test_the_scan_sees_the_exceptions_package_and_the_driver_wrappers():
    found = _error_classes()
    assert "IntrospectionError" in found["exceptions/_introspection.py"]
    assert "DriverError" in found["_odm/utils/driver_errors.py"]
