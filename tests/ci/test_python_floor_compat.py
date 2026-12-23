"""Guard Python 3.11 floor compatibility across the `beanie/` package.

`pyproject.toml` declares `requires-python = ">=3.11,<3.16"`, so every module
under `beanie/` must parse under Python 3.11 syntax (including rejecting
Python 3.12+ PEP 701 f-string syntax), avoid 3.12+/3.13+/3.14+ stdlib-only
symbols or `typing.TypeVar(..., default=..., infer_variance=...)`, and avoid
unquoted `TYPE_CHECKING`-only or forward-reference annotations that rely on
Python 3.14 PEP 649 deferred evaluation.
"""

import ast
import builtins
import importlib
import inspect
import io
import sys
import tokenize

from tests.support.process import REPOSITORY

ROOT = REPOSITORY / "beanie"

_BUILTIN_NAMES = frozenset(dir(builtins)) | frozenset(
    {"__name__", "__file__", "__doc__", "__package__", "__spec__", "__all__"}
)

_TYPEVAR_FACTORIES = frozenset({"TypeVar", "ParamSpec", "TypeVarTuple"})
_UNSUPPORTED_TYPEVAR_KWARGS = frozenset({"default", "infer_variance"})

_FORBIDDEN_STDLIB_MODULES = frozenset(
    {
        "annotationlib",
        "compression",
        "string.templatelib",
    }
)

_FORBIDDEN_STDLIB_SYMBOLS: dict[str, frozenset[str]] = {
    "asyncio": frozenset({"QueueShutDown"}),
    "collections.abc": frozenset({"Buffer"}),
    "functools": frozenset({"Placeholder"}),
    "inspect": frozenset({"markcoroutinefunction"}),
    "itertools": frozenset({"batched"}),
    "pathlib": frozenset({"UnsupportedOperation"}),
    "types": frozenset({"get_original_bases"}),
    "typing": frozenset(
        {
            "NoDefault",
            "ReadOnly",
            "TypeAliasType",
            "TypeIs",
            "evaluate_forward_ref",
            "get_protocol_members",
            "is_protocol",
            "override",
        }
    ),
    "warnings": frozenset({"deprecated"}),
}


def _quote_delimiter(token_text: str) -> str:
    stripped = token_text.lstrip("fFrRuUbB")
    for delimiter in ('"""', "'''", '"', "'"):
        if stripped.startswith(delimiter):
            return delimiter
    return ""


def pep701_fstring_issues(source: str) -> list[tuple[int, str]]:
    """Return `(line, reason)` for Python 3.12+ PEP 701 f-string syntax
    (quote reuse, backslashes, or comments inside f-string expressions) that
    is a `SyntaxError` on Python 3.11."""
    if sys.version_info < (3, 12):
        return []
    fstring_start = tokenize.FSTRING_START
    fstring_middle = tokenize.FSTRING_MIDDLE
    fstring_end = tokenize.FSTRING_END

    issues: list[tuple[int, str]] = []
    fstring_quotes: list[str] = []
    for tok in tokenize.generate_tokens(io.StringIO(source).readline):
        ttype = tok.type
        if ttype == fstring_start:
            quote = _quote_delimiter(tok.string)
            if fstring_quotes and quote in fstring_quotes:
                issues.append(
                    (tok.start[0], f"PEP 701 nested f-string reuses {quote}")
                )
            fstring_quotes.append(quote)
        elif ttype == fstring_end:
            if fstring_quotes:
                fstring_quotes.pop()
        elif fstring_quotes and ttype != fstring_middle:
            if ttype == tokenize.COMMENT:
                issues.append(
                    (
                        tok.start[0],
                        "PEP 701 comment inside f-string expression",
                    )
                )
            elif ttype == tokenize.STRING:
                quote = _quote_delimiter(tok.string)
                if quote in fstring_quotes:
                    issues.append(
                        (
                            tok.start[0],
                            f"PEP 701 quote reuse ({quote}) inside f-string",
                        )
                    )
                if "\\" in tok.string:
                    issues.append(
                        (
                            tok.start[0],
                            "PEP 701 backslash inside f-string expression",
                        )
                    )
            elif "\\" in tok.string:
                issues.append(
                    (
                        tok.start[0],
                        "PEP 701 backslash inside f-string expression",
                    )
                )
    return issues


def python_311_syntax_errors(
    source: str, filename: str = "<string>"
) -> list[tuple[int, str]]:
    """Return `(line, message)` for syntax invalid in Python 3.11, including
    PEP 695/701 constructs that Python 3.12+ `ast.parse` otherwise accepts."""
    try:
        ast.parse(source, filename=filename, feature_version=(3, 11))
    except SyntaxError as exc:
        return [(exc.lineno or 1, exc.msg)]
    return pep701_fstring_issues(source)


def _parse_311(source: str, filename: str = "<string>") -> ast.Module:
    return ast.parse(source, filename=filename, feature_version=(3, 11))


def _dotted_name(node: ast.expr) -> str | None:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        parent = _dotted_name(node.value)
        if parent is not None:
            return f"{parent}.{node.attr}"
    return None


def stdlib_typevar_unsupported_kwargs(source: str) -> list[tuple[int, str]]:
    """Return `(line, symbol)` for `typing.{TypeVar,ParamSpec,TypeVarTuple}`
    calls that pass `default=` (3.13+) or `infer_variance=` (3.12+)."""
    tree = _parse_311(source)
    typing_names: dict[str, str] = {}
    typing_aliases: set[str] = set()

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name == "typing":
                    typing_aliases.add(alias.asname or "typing")
        elif (
            isinstance(node, ast.ImportFrom)
            and node.level == 0
            and node.module == "typing"
        ):
            for alias in node.names:
                if alias.name in _TYPEVAR_FACTORIES:
                    typing_names[alias.asname or alias.name] = alias.name

    found: list[tuple[int, str]] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        bad_kwargs = [
            kw.arg
            for kw in node.keywords
            if kw.arg in _UNSUPPORTED_TYPEVAR_KWARGS
        ]
        if not bad_kwargs:
            continue
        target: str | None = None
        if isinstance(node.func, ast.Name) and node.func.id in typing_names:
            target = f"typing.{typing_names[node.func.id]}"
        elif (
            isinstance(node.func, ast.Attribute)
            and isinstance(node.func.value, ast.Name)
            and node.func.value.id in typing_aliases
            and node.func.attr in _TYPEVAR_FACTORIES
        ):
            target = f"typing.{node.func.attr}"
        if target is not None:
            for kw_name in bad_kwargs:
                found.append((node.lineno, f"{target}({kw_name}=...)"))
    return found


def _is_forbidden_module(module_name: str) -> bool:
    return any(
        module_name == banned or module_name.startswith(f"{banned}.")
        for banned in _FORBIDDEN_STDLIB_MODULES
    )


def python_312_plus_stdlib_uses(source: str) -> list[tuple[int, str]]:
    """Return `(line, symbol)` for stdlib imports or dotted attribute accesses
    that were added in Python 3.12 or newer."""
    tree = _parse_311(source)
    found: list[tuple[int, str]] = []
    module_aliases: dict[str, str] = {}

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if _is_forbidden_module(alias.name):
                    found.append((node.lineno, alias.name))
                if alias.name in _FORBIDDEN_STDLIB_SYMBOLS:
                    module_aliases[alias.asname or alias.name] = alias.name
        elif (
            isinstance(node, ast.ImportFrom)
            and node.level == 0
            and node.module is not None
        ):
            if _is_forbidden_module(node.module):
                found.append((node.lineno, node.module))
            banned = _FORBIDDEN_STDLIB_SYMBOLS.get(node.module)
            if banned is not None:
                for alias in node.names:
                    if alias.name in banned:
                        found.append(
                            (node.lineno, f"{node.module}.{alias.name}")
                        )

    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute):
            base = _dotted_name(node.value)
            if base is None:
                continue
            module = module_aliases.get(base)
            if (
                module is not None
                and node.attr in _FORBIDDEN_STDLIB_SYMBOLS[module]
            ):
                found.append((node.lineno, f"{module}.{node.attr}"))

    return sorted(found)


def _has_future_annotations(tree: ast.Module) -> bool:
    for node in tree.body:
        if isinstance(node, ast.ImportFrom) and node.module == "__future__":
            if any(alias.name == "annotations" for alias in node.names):
                return True
    return False


def _is_type_checking_guard(test: ast.expr) -> bool:
    if isinstance(test, ast.Name) and test.id == "TYPE_CHECKING":
        return True
    if isinstance(test, ast.Attribute) and test.attr == "TYPE_CHECKING":
        return True
    if isinstance(test, ast.BoolOp) and isinstance(test.op, ast.And):
        return any(_is_type_checking_guard(val) for val in test.values)
    return False


def _names_in_annotation(expr: ast.expr) -> list[str]:
    return [node.id for node in ast.walk(expr) if isinstance(node, ast.Name)]


def _signature_annotation_exprs(
    node: ast.FunctionDef | ast.AsyncFunctionDef,
) -> list[ast.expr]:
    args = node.args
    exprs: list[ast.expr] = [
        arg.annotation
        for arg in (*args.posonlyargs, *args.args, *args.kwonlyargs)
        if arg.annotation is not None
    ]
    if args.vararg is not None and args.vararg.annotation is not None:
        exprs.append(args.vararg.annotation)
    if args.kwarg is not None and args.kwarg.annotation is not None:
        exprs.append(args.kwarg.annotation)
    if node.returns is not None:
        exprs.append(node.returns)
    return exprs


def _bind_target(target: ast.expr, scope: set[str]) -> None:
    if isinstance(target, ast.Name):
        scope.add(target.id)
    elif isinstance(target, ast.Tuple | ast.List):
        for elt in target.elts:
            _bind_target(elt, scope)


def _imported_names(stmts: list[ast.stmt]) -> set[str]:
    names: set[str] = set()
    for stmt in stmts:
        for node in ast.walk(stmt):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    names.add(alias.asname or alias.name.split(".")[0])
            elif isinstance(node, ast.ImportFrom):
                for alias in node.names:
                    if alias.name != "*":
                        names.add(alias.asname or alias.name)
    return names


def unevaluatable_annotations(source: str) -> list[tuple[int, str]]:
    """Return `(line, name)` for annotations evaluated at definition time in a
    module without `from __future__ import annotations` that reference a name
    not yet bound at runtime (such as a `TYPE_CHECKING`-only import or a
    forward reference)."""
    tree = _parse_311(source)
    if _has_future_annotations(tree):
        return []

    defined: set[str] = set(_BUILTIN_NAMES)
    tc_names: set[str] = set()
    found: list[tuple[int, str]] = []

    def check_expr(expr: ast.expr, scope: set[str]) -> None:
        for name in _names_in_annotation(expr):
            if name not in scope:
                found.append((expr.lineno, name))

    def check_nested_for_tc_names(
        body: list[ast.stmt], runtime_scope: set[str]
    ) -> None:
        tc_only = tc_names - runtime_scope
        if not tc_only:
            return
        for node in ast.walk(ast.Module(body=body, type_ignores=[])):
            exprs: list[ast.expr] = []
            if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
                exprs = _signature_annotation_exprs(node)
            elif isinstance(node, ast.ClassDef):
                exprs = [
                    item.annotation
                    for item in node.body
                    if isinstance(item, ast.AnnAssign)
                    and item.annotation is not None
                ]
            for expr in exprs:
                for name in _names_in_annotation(expr):
                    if name in tc_only:
                        found.append((expr.lineno, name))

    def walk_body(stmts: list[ast.stmt], scope: set[str]) -> None:
        for stmt in stmts:
            if isinstance(stmt, ast.Import):
                for alias in stmt.names:
                    scope.add(alias.asname or alias.name.split(".")[0])
            elif isinstance(stmt, ast.ImportFrom):
                for alias in stmt.names:
                    if alias.name != "*":
                        scope.add(alias.asname or alias.name)
            elif isinstance(stmt, ast.FunctionDef | ast.AsyncFunctionDef):
                for expr in _signature_annotation_exprs(stmt):
                    check_expr(expr, scope)
                check_nested_for_tc_names(stmt.body, scope)
                scope.add(stmt.name)
            elif isinstance(stmt, ast.ClassDef):
                class_scope = set(scope)
                walk_body(stmt.body, class_scope)
                scope.add(stmt.name)
            elif isinstance(stmt, ast.AnnAssign):
                if stmt.annotation is not None:
                    check_expr(stmt.annotation, scope)
                _bind_target(stmt.target, scope)
            elif isinstance(stmt, ast.Assign):
                for target in stmt.targets:
                    _bind_target(target, scope)
            elif isinstance(stmt, ast.If):
                if _is_type_checking_guard(stmt.test):
                    tc_names.update(_imported_names(stmt.body))
                    walk_body(stmt.orelse, scope)
                    continue
                walk_body(stmt.body, scope)
                walk_body(stmt.orelse, scope)
            elif isinstance(stmt, ast.Try):
                walk_body(stmt.body, scope)
                for handler in stmt.handlers:
                    if handler.name is not None:
                        scope.add(handler.name)
                    walk_body(handler.body, scope)
                walk_body(stmt.orelse, scope)
                walk_body(stmt.finalbody, scope)
            elif isinstance(stmt, ast.For | ast.AsyncFor):
                _bind_target(stmt.target, scope)
                walk_body(stmt.body, scope)
                walk_body(stmt.orelse, scope)
            elif isinstance(stmt, ast.While):
                walk_body(stmt.body, scope)
                walk_body(stmt.orelse, scope)
            elif isinstance(stmt, ast.Match):
                for case in stmt.cases:
                    walk_body(case.body, scope)
            elif isinstance(stmt, ast.With | ast.AsyncWith):
                for item in stmt.items:
                    if item.optional_vars is not None:
                        _bind_target(item.optional_vars, scope)
                walk_body(stmt.body, scope)

    walk_body(tree.body, defined)
    return found


def test_syntax_scanner_rejects_python_312_and_pep701_syntax() -> None:
    bad_samples = (
        "type Alias = int\n",
        "def identity[T](value: T) -> T:\n    return value\n",
        'x = f"{d["a"]}"\n',
        'x = f"{"\\n".join([])}"\n',
        'x = f"""{1  # comment\n}"""\n',
        'x = f"{f"{1}"}"\n',
    )
    for bad in bad_samples:
        assert python_311_syntax_errors(bad) != [], bad

    good_samples = (
        "x = f\"{d['a']}\"\n",
        'x = f"hello\\n{1}"\n',
        'x = f"""{"a"}"""\n',
    )
    for good in good_samples:
        assert python_311_syntax_errors(good) == [], good


def test_typevar_scanner_catches_default_and_infer_variance() -> None:
    bad_default = 'from typing import TypeVar\nT = TypeVar("T", default=int)\n'
    bad_variance = (
        'from typing import TypeVar\nT = TypeVar("T", infer_variance=True)\n'
    )
    bad_attr = 'import typing as t\nP = t.ParamSpec("P", default=[int])\n'
    ok_ext = (
        "from typing_extensions import TypeVar\n"
        'T = TypeVar("T", default=int, infer_variance=True)\n'
    )
    ok_plain = 'from typing import TypeVar\nT = TypeVar("T", bound=int)\n'

    assert stdlib_typevar_unsupported_kwargs(bad_default) == [
        (2, "typing.TypeVar(default=...)")
    ]
    assert stdlib_typevar_unsupported_kwargs(bad_variance) == [
        (2, "typing.TypeVar(infer_variance=...)")
    ]
    assert stdlib_typevar_unsupported_kwargs(bad_attr) == [
        (2, "typing.ParamSpec(default=...)")
    ]
    assert stdlib_typevar_unsupported_kwargs(ok_ext) == []
    assert stdlib_typevar_unsupported_kwargs(ok_plain) == []


def test_stdlib_symbol_scanner_catches_python_312_plus_imports_and_attrs() -> (
    None
):
    bad = (
        "from typing import override, TypeIs, is_protocol\n"
        "from itertools import batched\n"
        "from asyncio import QueueShutDown\n"
        "import collections.abc\n"
        "import warnings\n"
        "import annotationlib\n"
        "x = warnings.deprecated('old')\n"
        "y = collections.abc.Buffer\n"
    )
    ok = (
        "from typing_extensions import override, TypeIs, Buffer\n"
        "from typing import TypeVar, Generic\n"
    )
    assert stdlib_typevar_unsupported_kwargs(ok) == []
    assert python_312_plus_stdlib_uses(bad) == [
        (1, "typing.TypeIs"),
        (1, "typing.is_protocol"),
        (1, "typing.override"),
        (2, "itertools.batched"),
        (3, "asyncio.QueueShutDown"),
        (6, "annotationlib"),
        (7, "warnings.deprecated"),
        (8, "collections.abc.Buffer"),
    ]
    assert python_312_plus_stdlib_uses(ok) == []


def test_annotation_scanner_catches_pep649_and_edge_cases() -> None:
    bad_tc = (
        "from typing import TYPE_CHECKING\n"
        "if TYPE_CHECKING and True:\n"
        "    from beanie.documents import Document\n"
        "else:\n"
        "    RuntimeHelper = int\n"
        "from math import *\n"
        "def f(doc: Document, ok: RuntimeHelper) -> Document:\n"
        "    class Inner:\n"
        "        item: Document\n"
        "    return doc\n"
    )
    bad_forward = (
        "def make() -> Later:\n    return Later()\nclass Later:\n    pass\n"
    )
    bad_control_flow = (
        "from typing import TYPE_CHECKING\n"
        "if TYPE_CHECKING:\n"
        "    from beanie.documents import Document\n"
        "while False:\n"
        "    def inside_while(d: Document) -> None: ...\n"
        "match 1:\n"
        "    case 1:\n"
        "        def inside_match(d: Document) -> None: ...\n"
    )
    ok_future = "from __future__ import annotations\n" + bad_tc
    ok_quoted = (
        "from typing import TYPE_CHECKING\n"
        "if TYPE_CHECKING:\n"
        "    from beanie.documents import Document\n"
        "def f(doc: 'Document') -> 'Document':\n"
        "    return doc\n"
    )
    assert unevaluatable_annotations(bad_tc) == [
        (7, "Document"),
        (7, "Document"),
        (9, "Document"),
    ]
    assert unevaluatable_annotations(bad_forward) == [(1, "Later")]
    assert unevaluatable_annotations(bad_control_flow) == [
        (5, "Document"),
        (8, "Document"),
    ]
    assert unevaluatable_annotations(ok_future) == []
    assert unevaluatable_annotations(ok_quoted) == []


def test_all_beanie_modules_parse_under_python_311_syntax() -> None:
    failures: list[str] = []
    for path in sorted(ROOT.rglob("*.py")):
        source = path.read_text(encoding="utf-8")
        rel = path.relative_to(REPOSITORY).as_posix()
        for line, message in python_311_syntax_errors(
            source, filename=str(path)
        ):
            failures.append(f"{rel}:{line}: {message}")
    assert failures == [], "Python 3.12+ syntax in beanie/: " + ", ".join(
        failures
    )


def test_no_beanie_module_uses_stdlib_typevar_312_plus_kwargs() -> None:
    failures: list[str] = []
    for path in sorted(ROOT.rglob("*.py")):
        rel = path.relative_to(REPOSITORY).as_posix()
        for line, symbol in stdlib_typevar_unsupported_kwargs(
            path.read_text(encoding="utf-8")
        ):
            failures.append(f"{rel}:{line} {symbol}")
    assert failures == [], (
        "stdlib typing.TypeVar/ParamSpec/TypeVarTuple default=/infer_variance= "
        "requires Python 3.12+/3.13+ (use typing_extensions): "
        + ", ".join(failures)
    )


def test_no_beanie_module_uses_python_312_plus_stdlib_symbols() -> None:
    failures: list[str] = []
    for path in sorted(ROOT.rglob("*.py")):
        rel = path.relative_to(REPOSITORY).as_posix()
        for line, symbol in python_312_plus_stdlib_uses(
            path.read_text(encoding="utf-8")
        ):
            failures.append(f"{rel}:{line} {symbol}")
    assert failures == [], (
        "Python 3.12+ stdlib symbols in beanie/: " + ", ".join(failures)
    )


def test_no_beanie_module_relies_on_pep649_deferred_annotations() -> None:
    failures: list[str] = []
    for path in sorted(ROOT.rglob("*.py")):
        rel = path.relative_to(REPOSITORY).as_posix()
        hits = unevaluatable_annotations(path.read_text(encoding="utf-8"))
        for line, name in hits:
            failures.append(f"{rel}:{line} {name}")
    assert failures == [], (
        "annotations evaluated at import time reference undefined / "
        "TYPE_CHECKING-only names without `from __future__ import annotations`: "
        + ", ".join(failures)
    )


def test_encryption_prepare_annotations_evaluate_without_pep649() -> None:
    module = importlib.import_module("beanie._encryption._prepare")
    members = [
        (name, obj)
        for name, obj in inspect.getmembers(
            module, lambda o: inspect.isfunction(o) or inspect.isclass(o)
        )
        if getattr(obj, "__module__", None) == module.__name__
    ]
    assert len(members) >= 14
    annotations_by_name = {
        name: inspect.get_annotations(obj) for name, obj in members
    }
    assert "Document" in str(
        annotations_by_name["_models_with_fields"]["models"]
    )
    assert "Document" in str(
        annotations_by_name["_models_with_fields"]["return"]
    )
    assert "Document" in str(annotations_by_name["prepare"]["models"])
    assert "AsyncDatabase" in str(
        annotations_by_name["is_enterprise"]["database"]
    )


def test_odm_namespaces_imports_with_default_typevar() -> None:
    module = importlib.import_module("beanie._odm.namespaces")
    assert hasattr(module, "NameGroup")
    assert module.K.__default__ is module.G
