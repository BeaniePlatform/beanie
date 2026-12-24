"""Contract tests for the Beanie exception hierarchy, middle bases, constructor
arguments, pickling, and plain imports."""

import ast
import builtins
import copy
import importlib
import json
import pathlib
import pickle
import pkgutil
import subprocess
import sys
from collections.abc import Callable

import pytest
from pydantic import TypeAdapter, ValidationError

import beanie
from beanie import exceptions as core
from beanie._odm.operators.find.logical import Not, Or
from beanie._odm.rank_fusion import RankFusion
from beanie.exceptions import (
    AccessError,
    BeanieError,
    DocumentGoneError,
    ExternalError,
    InitError,
    MalformedQueryError,
    MissingIdError,
    ModelError,
    NotebookError,
    NotFoundError,
    OAuthError,
    QueryError,
    SearchDefinitionError,
    StateError,
    UpdateError,
    UsageError,
)
from beanie.fields import PydanticObjectId

pytestmark = pytest.mark.contract

ROOT = pathlib.Path(beanie.__file__).parent

# (class_name, expected_base_name) for the core exception hierarchy
CORE_TREE = [
    ("QueryError", "UsageError"),
    ("UpdateError", "UsageError"),
    ("ModelError", "UsageError"),
    ("NestingTooDeepError", "ModelError"),
    ("InitError", "UsageError"),
    ("SearchDefinitionError", "UsageError"),
    ("CursorError", "UsageError"),
    ("MissingIdError", "UsageError"),
    ("DatabaseMismatchError", "UsageError"),
    ("VectorFilterNotAllowedError", "UsageError"),
    ("EmbeddingDimensionError", "UsageError"),
    ("MissingDependencyError", "UsageError"),
    ("ObjectIdError", "UsageError"),
    ("CacheError", "UsageError"),
    ("MigrationDefinitionError", "UsageError"),
    ("DocumentNotFoundError", "NotFoundError"),
    ("VectorIndexNotFoundError", "NotFoundError"),
    ("SearchIndexNotFoundError", "NotFoundError"),
    ("AnchorNotFoundError", "NotFoundError"),
    ("CollectionNotInitializedError", "StateError"),
    ("ViewNotInitializedError", "StateError"),
    ("DocumentNotSavedError", "StateError"),
    ("DocumentGoneError", "StateError"),
    ("StateManagementOffError", "StateError"),
    ("StateNotSavedError", "StateError"),
    ("SnapshotAssignmentError", "UsageError"),
    ("SnapshotChangeError", "UsageError"),
    ("RevisionConflictError", "StateError"),
    ("ViewChangedError", "StateError"),
    ("SearchIndexConflictError", "StateError"),
    ("EmbeddingResumeLostError", "StateError"),
    ("EmbeddingWorkerRunningError", "StateError"),
    ("ApplyChangesError", "StateError"),
    ("MigrationError", "StateError"),
    ("ReplaceError", "StateError"),
    ("QueueStartedError", "StateError"),
    ("SyncBridgeError", "StateError"),
    ("NotSupportedError", "ExternalError"),
    ("SearchNotSupportedError", "ExternalError"),
    ("SearchIndexTimeoutError", "ExternalError"),
    ("MongoDBVersionError", "ExternalError"),
    ("CacheBackendError", "ExternalError"),
]

BUILTIN_BASES = {
    "UsageError": (ValueError, TypeError),
    "NotFoundError": (LookupError,),
    "StateError": (RuntimeError,),
}

# Classes that stay under their layer root on purpose, not under a middle base
LAYER_ONLY = {
    "AuthError",
    "AuthRefusedError",
    "AuthExplainedRefusalError",
    "AccountNotLinkedError",
    "BadCredentialsError",
    "BadSecondStepError",
    "CSRFError",
    "CSRFRejectedError",
    "IdentifierError",
    "IdentifierTakenError",
    "IdentityConflictError",
    "LastSignInMethodError",
    "LinkNotLoadedError",
    "LogoutTokenError",
    "MFAStateError",
    "NoSecondStepError",
    "NotAllowedError",
    "OAuthError",
    "PanelRefusalError",
    "PasskeyError",
    "ReauthenticationRequiredError",
    "RecoveryCodesConflictError",
    "RemovedNameError",
    "SecondFactorRequiredError",
    "TokenError",
    "TokenExpiredError",
    "TokenReusedError",
    "TooManyAttemptsError",
    "UnauthenticatedError",
    "UnknownPolicyError",
    "UnknownProviderError",
    "WeakPasswordError",
    "WrongCodeError",
}


def _old_path_modules() -> set[str]:
    table = json.loads((ROOT / "_renames.json").read_text("utf-8"))
    return {item["old_module"] for item in table["entries"]}


def _own_exception_classes() -> list[type[Exception]]:
    found: list[type[Exception]] = []
    old_paths = _old_path_modules()
    for module_info in pkgutil.walk_packages(beanie.__path__, "beanie."):
        if module_info.name in old_paths:
            continue
        try:
            module = importlib.import_module(module_info.name)
        except ImportError:
            continue
        for obj in vars(module).values():
            if not isinstance(type(obj), type) or not issubclass(
                type(obj), type
            ):
                continue
            at_home = obj.__module__ == module.__name__ or (
                module.__name__.startswith(obj.__module__ + "._")
            )
            if (
                at_home
                and not obj.__name__.startswith("_")
                and issubclass(obj, Exception)
                and not issubclass(obj, Warning)
                and obj not in found
            ):
                found.append(obj)
    return found


def _ast_name(node: ast.AST) -> str | None:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    if isinstance(node, ast.Call):
        return _ast_name(node.func)
    return None


def _ast_exception_classes() -> dict[str, tuple[str, list[str | None]]]:
    builtin_names = {
        name
        for name, value in vars(builtins).items()
        if isinstance(value, type) and issubclass(value, BaseException)
    }
    found: dict[str, tuple[str, list[str | None]]] = {}
    for path in ROOT.rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.ClassDef):
                found[node.name] = (
                    path.relative_to(ROOT).as_posix(),
                    [_ast_name(base) for base in node.bases],
                )
    errors = set(builtin_names)
    grew = True
    while grew:
        grew = False
        for name, (_, bases) in found.items():
            if name not in errors and any(base in errors for base in bases):
                errors.add(name)
                grew = True
    return {
        name: found[name]
        for name in errors
        if name in found and not name.endswith("Warning")
    }


def test_old_path_modules_match_renames_table():
    old = _old_path_modules()
    assert "beanie.odm.documents" in old
    assert "beanie.migrations.controllers.free_fall" in old
    assert "beanie.agg" not in old


def test_every_imported_beanie_exception_derives_from_beanie_error():
    classes = _own_exception_classes()
    assert len(classes) > 40
    outside = [
        cls.__qualname__ for cls in classes if not issubclass(cls, BeanieError)
    ]
    assert outside == []


def test_every_ast_exception_class_derives_from_beanie_error_and_ends_with_error():
    classes = _ast_exception_classes()
    reaches = {"BeanieError"}
    grew = True
    while grew:
        grew = False
        for name, (_, bases) in classes.items():
            if name not in reaches and any(base in reaches for base in bases):
                reaches.add(name)
                grew = True
    outside = sorted(set(classes) - reaches)
    assert outside == []

    wrong_names = sorted(
        name
        for name in classes
        if not name.endswith("Error") and name != "BeanieError"
    )
    assert wrong_names == []


def test_four_core_middle_bases_sit_directly_under_beanie_error():
    for base in (UsageError, NotFoundError, StateError, ExternalError):
        assert base.__bases__[0] is BeanieError
        assert BeanieError in base.__mro__[1:]


@pytest.mark.parametrize("name, expected", sorted(BUILTIN_BASES.items()))
def test_middle_bases_mix_with_matching_builtins(name, expected):
    middle = getattr(core, name)
    assert issubclass(middle, BeanieError)
    for builtin in expected:
        assert issubclass(middle, builtin)


def test_external_error_does_not_inherit_value_lookup_or_runtime_error():
    assert not issubclass(ExternalError, (ValueError, LookupError))
    assert not issubclass(ExternalError, RuntimeError)


@pytest.mark.parametrize(
    "name",
    [
        "BeanieError",
        "UsageError",
        "NotFoundError",
        "StateError",
        "ExternalError",
    ],
)
def test_base_errors_are_not_exported_at_root(name):
    assert name not in beanie.__all__
    assert not hasattr(beanie, name)


@pytest.mark.parametrize("name, base", CORE_TREE)
def test_every_core_error_class_has_expected_base(name, base):
    cls = getattr(core, name)
    assert issubclass(cls, getattr(core, base))
    assert issubclass(cls, BeanieError)
    assert cls.__name__ == name
    assert name.endswith("Error")


def test_every_exception_in_beanie_exceptions_derives_from_beanie_error():
    for name, value in vars(core).items():
        if (
            isinstance(value, type)
            and issubclass(value, Exception)
            and not issubclass(value, Warning)
            and value is not BeanieError
        ):
            assert issubclass(value, BeanieError), name


def test_every_exported_error_sits_under_a_middle_base_or_layer_only_list():
    middle = (
        core.UsageError,
        core.NotFoundError,
        core.StateError,
        core.ExternalError,
        core.AccessError,
    )
    loose = {
        name
        for name in core.__all__
        if isinstance(getattr(core, name), type)
        and issubclass(getattr(core, name), BeanieError)
        and not issubclass(getattr(core, name), middle)
        and getattr(core, name) is not BeanieError
    }
    assert loose == LAYER_ONLY


@pytest.mark.parametrize(
    "cls, expected_builtins",
    [
        (MissingIdError, (ValueError,)),
        (DocumentGoneError, (RuntimeError,)),
        (QueryError, (ValueError, TypeError)),
        (UpdateError, (ValueError, TypeError)),
        (ModelError, (ValueError, TypeError)),
        (InitError, (ValueError,)),
        (SearchDefinitionError, (ValueError,)),
    ],
)
def test_typed_errors_match_the_builtins_they_replace(cls, expected_builtins):
    assert issubclass(cls, BeanieError)
    for builtin in expected_builtins:
        assert issubclass(cls, builtin)


def test_builtin_except_clauses_keep_catching_typed_errors():
    with pytest.raises(ValueError):
        raise QueryError("bad query")
    with pytest.raises(TypeError):
        raise QueryError("bad query")
    with pytest.raises(LookupError):
        raise core.DocumentNotFoundError("missing")
    with pytest.raises(RuntimeError):
        raise core.CollectionNotInitializedError("not ready")
    with pytest.raises(ImportError):
        raise core.MissingDependencyError("missing extra")
    with pytest.raises(core.UsageError):
        raise core.MissingDependencyError("missing extra")


def test_special_subclasses_sit_under_expected_parents():
    assert issubclass(core.MergeConflictError, UpdateError)
    assert QueryError is core.QueryError
    assert issubclass(MalformedQueryError, QueryError)
    assert not issubclass(MalformedQueryError, AccessError)
    for name in ("WeakPasswordError", "TokenError", "LogoutTokenError"):
        cls = getattr(core, name)
        assert issubclass(cls, core.AuthRefusedError), name
        assert not issubclass(cls, core.UsageError), name


def test_bad_query_and_search_inputs_raise_typed_and_builtin_errors():
    with pytest.raises(QueryError) as not_err:
        _ = Not(True).query
    assert isinstance(not_err.value, TypeError)
    assert "Not() needs a query expression" in str(not_err.value)
    assert not_err.value.beanie_hint is not None
    assert "Pass a model field comparison" in not_err.value.beanie_hint

    with pytest.raises(TypeError) as or_err:
        _ = Or(True).query
    assert isinstance(or_err.value, QueryError)
    assert "Or() needs query expressions" in str(or_err.value)
    assert or_err.value.beanie_hint is not None
    assert "Compare a model field" in or_err.value.beanie_hint

    with pytest.raises(SearchDefinitionError) as rf_err:
        RankFusion({"only": object()})
    assert "at least two searches to merge" in str(rf_err.value)
    assert rf_err.value.beanie_hint == (
        "Give two or more searches, each a search() or vector_search() query."
    )


def test_bad_object_id_raises_validation_error_via_pydantic_and_object_id_error_directly():
    with pytest.raises(ValidationError):
        TypeAdapter(PydanticObjectId).validate_python("not an id")
    with pytest.raises(core.ObjectIdError) as oid_err:
        PydanticObjectId._from_python("not an id")
    assert "expected an ObjectId or exactly 24 hex digits" in str(
        oid_err.value
    )
    assert oid_err.value.beanie_hint == (
        "Pass an ObjectId or a text of 24 hex digits."
    )


def test_no_plain_value_type_or_runtime_error_is_raised_in_beanie():
    plain = {"ValueError", "TypeError", "RuntimeError"}
    found: list[str] = []
    for path in sorted(ROOT.rglob("*.py")):
        rel = path.relative_to(ROOT).as_posix()
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for function in ast.walk(tree):
            if not isinstance(
                function, ast.FunctionDef | ast.AsyncFunctionDef
            ):
                continue
            for node in ast.walk(function):
                if isinstance(node, ast.Raise) and node.exc is not None:
                    if _ast_name(node.exc) in plain:
                        found.append(f"{rel}:{function.name}:{node.lineno}")
    assert found == []


def test_admin_number_parsers_and_mcp_run_validator_raise_beanie_errors():
    from beanie._modes import RunMode
    from beanie.exceptions import McpSettingsError
    from beanie.platform.admin._editing import _finite, _plain, parse_changes
    from beanie.platform.mcp._runtime import McpConfig, _not_embedded

    with pytest.raises(UsageError, match="not a valid number") as plain_err:
        _plain("1_000")
    assert isinstance(plain_err.value, ValueError)
    assert plain_err.value.beanie_hint == (
        "Use a plain number without underscores, spaces, or special values."
    )

    with pytest.raises(UsageError, match="not a finite number") as finite_err:
        _finite("1e500")
    assert isinstance(finite_err.value, ValueError)
    assert finite_err.value.beanie_hint == (
        "Use a finite decimal number, not inf or nan."
    )

    changes = parse_changes(
        {"count": 1, "ratio": 1.0}, {"f_count": "1_000", "f_ratio": "1e500"}
    )
    assert changes.errors == [
        "count: not a valid number",
        "ratio: not a valid number",
    ]

    with pytest.raises(
        McpSettingsError, match="the MCP server has no embedded run"
    ) as mcp_err:
        _not_embedded(RunMode.EMBEDDED)
    assert isinstance(mcp_err.value, ValueError)
    assert mcp_err.value.beanie_hint == (
        "Pass run=RunMode.LOCAL or run=RunMode.SERVER."
    )

    with pytest.raises(
        ValidationError, match="the MCP server has no embedded run"
    ):
        McpConfig(run=RunMode.EMBEDDED)


def test_constructor_accepts_message_only_and_keyword_hint_and_code():
    plain = QueryError("bad query")
    assert str(plain) == "bad query"
    assert plain.args == ("bad query",)
    assert plain.message == "bad query"
    assert plain.beanie_hint is None
    assert plain.beanie_code == "query"

    detailed = BeanieError(
        "the collection is not ready",
        hint="call init_beanie first",
        code="collection_not_initialized",
    )
    assert detailed.message == "the collection is not ready"
    assert detailed.beanie_hint == "call init_beanie first"
    assert detailed.beanie_code == "collection_not_initialized"
    assert str(detailed) == "the collection is not ready"


def test_hint_and_code_cannot_be_passed_positionally():
    make: Callable[..., BeanieError] = BeanieError
    with pytest.raises(TypeError):
        make("text", "hint")


@pytest.mark.parametrize(
    "cls", [QueryError, NotFoundError, StateError, ExternalError]
)
def test_every_middle_base_accepts_hint_and_code_keywords(cls):
    error = cls("text", hint="do this", code="a_code")
    assert (error.message, error.beanie_hint, error.beanie_code) == (
        "text",
        "do this",
        "a_code",
    )
    assert isinstance(error, BeanieError)


PICKLE_CASES = [
    ("plain", lambda: BeanieError("t", hint="h", code="c")),
    ("kinded", lambda: QueryError("t", hint="h", code="c")),
    ("access with hint", lambda: AccessError("t", hint="h")),
    ("notebook with code", lambda: NotebookError("t", "busy")),
    (
        "malformed query with path",
        lambda: MalformedQueryError("t", hint="h", path="p[1]"),
    ),
    ("oauth with name", lambda: OAuthError("cancelled", "why")),
]


@pytest.mark.parametrize(
    "make",
    [case[1] for case in PICKLE_CASES],
    ids=[c[0] for c in PICKLE_CASES],
)
def test_pickle_and_copy_preserve_all_error_fields(make):
    error = make()
    for again in (
        pickle.loads(pickle.dumps(error)),
        copy.copy(error),
        copy.deepcopy(error),
    ):
        assert type(again) is type(error)
        assert again.args == error.args
        assert again.message == error.message
        assert again.beanie_hint == error.beanie_hint
        assert again.beanie_code == error.beanie_code
        assert vars(again) == vars(error)
        assert str(again) == str(error)


def test_plain_import_of_exceptions_loads_no_web_framework():
    code = (
        "import sys\n"
        "import beanie.exceptions as ex\n"
        'print("__getattr__" in vars(ex), "_LAZY" in vars(ex))\n'
        "print(ex.CSRFError.__mro__[1].__name__)\n"
        'print("starlette" in sys.modules)\n'
    )
    result = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        check=True,
        timeout=60,
    )
    hook, base, framework = result.stdout.split("\n")[:3]
    assert hook == "True False"
    assert base == "AuthExplainedRefusalError"
    assert framework == "False"


def test_docstrings_and_errors_page_count_five_middle_bases():
    from beanie.exceptions import _core

    assert "one of five middle bases" in (core.__doc__ or "")
    assert "one of five middle bases" in (_core.__doc__ or "")
    assert (
        "five bases"
        in (ROOT / ".." / "docs" / "odm" / "errors.md").resolve().read_text()
    )
