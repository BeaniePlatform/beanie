"""BEANI-1908, decisions 48 A and 63: init_beanie writes only the expressions
of the fields on a class of the user. Every other setting lives in the
registry; no private attribute is put on the class.

The scan reads the code of the whole package `beanie/` with `ast` and finds
the writes on a variable that holds a class: one of the usual names (`cls`,
`model`, ...) or a parameter or a variable annotated `type` or `type[...]`
(`cls.x = ...`, `setattr(cls, ...)`, `delattr(cls, ...)`). The list of the
allowed places only gets shorter."""

import ast

import pytest

from tests.support.process import REPOSITORY

ROOT = REPOSITORY / "beanie"
CLASS_NAMES = frozenset(
    {"cls", "model", "document_cls", "document_model", "klass"}
)

# (file under beanie/, function, attribute): why it may still write on a
# class of the user. Decision 48 A: init_beanie writes only the expression of
# each field; every other setting lives off the class. The list only gets
# shorter, a group of BEANI-1908 (step 3) at a time.
ALLOWED = {
    (
        "platform/introspection/_builder.py",
        "build_documents",
        "Settings",
    ): "a class the description builds itself, not a class of the user",
    (
        "_odm/utils/init/link_detector.py",
        "init_fields",
        "*",
    ): "the FieldRef of each field, for Model.field in queries",
}


def _is_type_annotation(annotation: ast.expr | None) -> bool:
    """`type`, `type[X]`, `"type[X]"` or a union that has one of them."""
    if isinstance(annotation, ast.Name):
        return annotation.id == "type"
    if isinstance(annotation, ast.Subscript):
        return _is_type_annotation(annotation.value)
    if isinstance(annotation, ast.Constant) and isinstance(
        annotation.value, str
    ):
        return annotation.value.replace(" ", "").startswith("type[")
    if isinstance(annotation, ast.BinOp):
        return _is_type_annotation(annotation.left) or _is_type_annotation(
            annotation.right
        )
    return False


def _class_names(function: ast.FunctionDef | ast.AsyncFunctionDef) -> set[str]:
    """The variables of a function that hold a class: the usual names and
    each parameter or variable annotated as a class."""
    names = set(CLASS_NAMES)
    arguments = function.args
    for argument in (
        *arguments.posonlyargs,
        *arguments.args,
        *arguments.kwonlyargs,
    ):
        if _is_type_annotation(argument.annotation):
            names.add(argument.arg)
    for node in ast.walk(function):
        if (
            isinstance(node, ast.AnnAssign)
            and isinstance(node.target, ast.Name)
            and _is_type_annotation(node.annotation)
        ):
            names.add(node.target.id)
    return names


def class_writes(source: str) -> list[tuple[str, int, str]]:
    """(function, line, attribute) of each write on a class variable. The
    attribute is the name written (`*` for `setattr` with a name that is not a
    constant)."""
    found: list[tuple[str, int, str]] = []
    for function in ast.walk(ast.parse(source)):
        if not isinstance(function, ast.FunctionDef | ast.AsyncFunctionDef):
            continue
        names = _class_names(function)
        for node in ast.walk(function):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Name)
                and node.func.id in ("setattr", "delattr")
                and node.args
                and isinstance(node.args[0], ast.Name)
                and node.args[0].id in names
            ):
                name = node.args[1] if len(node.args) > 1 else None
                found.append(
                    (
                        function.name,
                        node.lineno,
                        name.value
                        if isinstance(name, ast.Constant)
                        and isinstance(name.value, str)
                        else "*",
                    )
                )
            targets: list[ast.expr] = []
            if isinstance(node, ast.Assign):
                targets = list(node.targets)
            elif isinstance(node, ast.AugAssign | ast.AnnAssign):
                targets = [node.target]
            for target in targets:
                if (
                    isinstance(target, ast.Attribute)
                    and isinstance(target.value, ast.Name)
                    and target.value.id in names
                ):
                    found.append(
                        (
                            function.name,
                            target.lineno,
                            target.attr,
                        )
                    )
    return sorted(found, key=lambda item: item[1])


def test_the_scan_finds_each_kind_of_write_on_a_class():
    source = (
        "def one(cls):\n"
        "    cls._private = 1\n"
        "    setattr(cls, 'x', 2)\n"
        "    delattr(cls, 'y')\n"
        "    cls._count += 1\n"
        "    setattr(cls, name, 3)\n"
        "def two(document):\n"
        "    document.beanie_revision_id = 3\n"
    )
    assert [what for _, _, what in class_writes(source)] == [
        "_private",
        "x",
        "y",
        "_count",
        "*",
    ]


def test_the_scan_does_not_see_a_write_on_an_instance():
    source = (
        "def one(self, value):\n"
        "    self.x = value\n"
        "    setattr(self, 'y', 1)\n"
    )
    assert class_writes(source) == []


def test_a_class_of_the_user_gets_only_what_is_allowed():
    found = []
    for path in sorted(ROOT.rglob("*.py")):
        relative = path.relative_to(ROOT).as_posix()
        for function, line, attribute in class_writes(
            path.read_text(encoding="utf8")
        ):
            if (relative, function, attribute) not in ALLOWED:
                found.append(f"{relative}:{line} {function}: {attribute}")
    assert found == []


@pytest.mark.parametrize("place", sorted(ALLOWED))
def test_every_allowed_place_still_writes(place):
    """A place that no longer writes comes off the list."""
    relative, function, attribute = place
    source = (ROOT / relative).read_text(encoding="utf8")
    assert any(
        name == function and what == attribute
        for name, _, what in class_writes(source)
    )


@pytest.mark.parametrize(
    "annotation",
    ["type", "type[Document]", "'type[Document]'", "type[Document] | None"],
)
def test_the_scan_sees_a_write_on_a_parameter_that_is_a_class(annotation):
    source = (
        f"def one(target: {annotation}):\n"
        "    target._x = 1\n"
        "    setattr(target, 'y', 2)\n"
    )
    assert [what for _, _, what in class_writes(source)] == ["_x", "y"]


def test_the_scan_does_not_see_a_write_on_a_parameter_that_is_not_a_class():
    source = (
        "def one(target: dict, other: 'Query'):\n"
        "    target.x = 1\n"
        "    other.y = 2\n"
    )
    assert class_writes(source) == []
