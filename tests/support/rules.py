"""The rules of the tests rework, checked by reading the source with `ast`
(Tests-rules.md section 7, Tests-guard-spec.md). No database, no import of
the checked file. The guard test is tests/ci/test_new_tests_rules.py; there is
no allow-list: every file under tests/ passes.

    python -m tests.support.rules        # print every broken rule
"""

import ast
import re
import sys
import tomllib
import weakref
from collections.abc import Iterable
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path, PurePosixPath

from pymongo import AsyncMongoClient

from tests.support.layers import LAYER_NAMES, folder_markers

MODEL_BASES = frozenset(
    {
        "Document",
        "View",
        "UnionDoc",
        "BaseModel",
        "Link",
        "BackLink",
        "DocumentWithSoftDelete",
        "DocumentWithTimeseries",
    }
)
MOCK_MODULES = frozenset({"unittest.mock", "mock", "pytest_mock"})
MOCK_FIXTURE = "mocker"
# calls that take a module or a fixture by its name
STRING_MOCK_CALLS = frozenset(
    {
        "import_module",
        "__import__",
        "usefixtures",
        "getfixturevalue",
        "importorskip",
    }
)
MONKEYPATCH = "monkeypatch"
MONKEYPATCH_CLASS = "MonkeyPatch"
ALLOWED_MONKEYPATCH = frozenset({"setenv", "delenv"})
BUILTIN_MARKERS = frozenset(
    {"parametrize", "skip", "skipif", "xfail", "usefixtures", "filterwarnings"}
)
PLUGIN_MARKERS = frozenset({"asyncio", "xdist_group"})
INIT_CALLS = frozenset({"init_beanie", "init_test_db"})
INIT_HELPER = "init"
MODEL_FILE_NAMES = frozenset({"models.py", "_shapes.py"})
SKIPPED_FOLDERS = frozenset({"__pycache__", "node_modules"})
SUPPORT_MODULE = "tests.support"
TESTS_PACKAGE = "tests"

# Folders (under tests/) whose subject is init, settings or the registry: they
# call `init_beanie` directly. Everything else binds models with
# `tests.support.database.init`.
INIT_SUBJECT_FOLDERS: tuple[str, ...] = (
    "odm/init",
    "odm/registry",
    "odm/process_state",
    "testing",
)
# The helpers themselves wrap `init_beanie`.
HELPER_FOLDER = "support"

FIXED_ADDRESS = re.compile(
    r"(?:mongodb(?:\+srv)?|redis|rediss|valkey|memcached)://"
    r"|\b(?:localhost|0\.0\.0\.0|host\.docker\.internal):\d{1,5}\b"
    r"|\b\d{1,3}(?:\.\d{1,3}){3}:\d{1,5}\b"
    r"|\[::1\]:\d{1,5}"
    r"|:2701[7]\b"
    r"|\bbeanie_db\b"
    # a fixed host with the port left out: f"http://localhost:{p}", "...:%d"
    r"|\b(?:localhost|127\.0\.0\.1|0\.0\.0\.0):(?:$|[%{])"
    # a port or host written into text: `--port=8000`, `port=9000`
    r"|--port[= ][1-9]\d*"
    r"|\bport\s*=\s*[1-9]\d*\b"
    r"|\bhost\s*=\s*[\"']?(?:localhost|127\.0\.0\.1|0\.0\.0\.0)\b"
)
FIXED_HOSTS = frozenset({"localhost", "127.0.0.1", "0.0.0.0", "::1"})
# databases that every server has, named by the server, not by the test
SERVER_DATABASES = frozenset({"admin", "local", "config"})
DATABASE_GETTERS = frozenset(
    {"get_database", "get_default_database", "drop_database"}
)
PORT_WORD = "port"
PORT_FLAGS = frozenset({"--port", "-p"})
# call name -> (index of the host, or of the (host, port) address; index of
# the port, or None when the address is a tuple)
SOCKET_ARGUMENTS: dict[str, tuple[int, int | None]] = {
    "bind": (0, None),
    "connect": (0, None),
    "connect_ex": (0, None),
    "create_connection": (0, None),
    "open_connection": (0, 1),
    "start_server": (1, 2),  # start_server(callback, host, port)
    "create_server": (1, 2),  # create_server(protocol_factory, host, port)
}
ADDRESS_KEYWORD = "address"
# A task number or work package in a name: `1874`, `c8`, `wp1`, `write1125`,
# `wp`, `wp-1881` (names are split at `_` and `-`).
TASK_TOKEN = re.compile(
    r"[a-z]{0,2}\d+|[a-z]*\d{3,}|wp[a-z]?|wave\d*|(?:stage|cluster|batch)\d+"
)
NAME_SEPARATORS = re.compile(r"[_-]")
# Names with digits that are not a task number: the name of a standard, an
# algorithm or a version of the thing under test. Everything else with a
# digit is a task number.
DOMAIN_TOKENS: frozenset[str] = frozenset(
    {
        "hs256",  # the JWT signing algorithm HMAC with SHA-256
        "sha256",  # the hash function
        "md5",  # the hash function
        "s3",  # the object store of the files battery
        "v2",  # the second major version of beanie, named by the migration
        "v3",  # the third major version
        "utf8",  # the encoding
        "oauth2",  # the protocol of the auth battery
        "http2",  # the protocol
        "ipv6",  # the address family
    }
)
EXISTENCE_CHECKS = frozenset(
    {"exists", "is_file", "is_dir", "isfile", "isdir", "islink"}
)
LISTING_CALLS = frozenset(
    {"glob", "iglob", "rglob", "iterdir", "listdir", "walk", "scandir"}
)
NUMBERED_NAME = re.compile(r"\d$")
MANY_DIGITS = 3


class Rule(StrEnum):
    CROSS_FILE_IMPORT = "cross-file-import"
    MODELS_FILE = "models-file"
    SHARED_MODEL = "model-in-helper"
    MONKEYPATCH = "monkeypatch"
    MOCK = "mock"
    CLASS_MUTATION = "class-mutation"
    MODEL_NAME = "model-name"
    FIXED_ADDRESS = "fixed-address"
    DIRECT_INIT = "direct-init"
    AUTOUSE_INIT = "autouse-init"
    NO_LAYER = "no-layer"
    UNKNOWN_MARKER = "unknown-marker"
    TASK_NUMBER_FOLDER = "task-number-folder"
    TASK_NUMBER_FILE = "task-number-file"
    MISSING_FILE_SKIP = "missing-file-skip"
    GLOBAL_STATE = "global-state"
    REPO_ROOT_PATH = "repo-root-path"


@dataclass(frozen=True)
class Violation:
    rule: Rule
    line: int
    text: str


def registered_markers(pyproject: Path) -> frozenset[str]:
    """The names in `[tool.pytest] markers` of pyproject.toml."""
    data = tomllib.loads(pyproject.read_text(encoding="utf-8"))
    lines: Iterable[str] = data["tool"]["pytest"]["markers"]
    names = (re.match(r"\w+", line) for line in lines)
    return frozenset(match.group(0) for match in names if match)


def _base_name(node: ast.expr) -> str | None:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    if isinstance(node, ast.Subscript):
        return _base_name(node.value)
    return None


def _aliases(tree: ast.AST) -> dict[str, str]:
    """`from m import Document as Doc` -> {"Doc": "Document"}; a name bound
    to an alias (`D2 = Doc`) is an alias of the same thing."""
    found = {
        alias.asname: alias.name.rpartition(".")[2]
        for node in _walk(tree)
        if isinstance(node, ast.Import | ast.ImportFrom)
        for alias in node.names
        if alias.asname
    }
    changed = True
    while changed:  # `D2 = D1` where D1 is an alias: D2 is the same thing
        changed = False
        for node in _walk(tree):
            if (
                isinstance(node, ast.Assign)
                and isinstance(node.value, ast.Name)
                and node.value.id in found
            ):
                for target in node.targets:
                    if isinstance(target, ast.Name) and target.id not in found:
                        found[target.id] = found[node.value.id]
                        changed = True
    return found


def model_classes(tree: ast.AST) -> dict[str, ast.ClassDef]:
    """The classes of the file that are models: a base is one of MODEL_BASES
    (also under another name: `from beanie import Document as Doc`), or a
    class of the same file that is a model (repeated until nothing new)."""
    aliases = _aliases(tree)
    classes = [
        node for node in _walk(tree) if isinstance(node, ast.ClassDef)
    ]
    found: dict[str, ast.ClassDef] = {}
    changed = True
    while changed:
        changed = False
        for node in classes:
            if node.name in found:
                continue
            bases = {
                aliases.get(name, name)
                for name in (_base_name(base) for base in node.bases)
                if name
            }
            if bases & MODEL_BASES or bases & found.keys():
                found[node.name] = node
                changed = True
    return found


_WALK_CACHE: weakref.WeakKeyDictionary[ast.AST, tuple[ast.AST, ...]] = (
    weakref.WeakKeyDictionary()
)


def _walk(tree: ast.AST) -> tuple[ast.AST, ...]:
    nodes = _WALK_CACHE.get(tree)
    if nodes is None:
        nodes = tuple(ast.walk(tree))
        _WALK_CACHE[tree] = nodes
    return nodes


def _docstrings(tree: ast.AST) -> set[int]:
    ids: set[int] = set()
    for node in _walk(tree):
        if isinstance(
            node,
            ast.Module | ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef,
        ):
            first = node.body[0] if node.body else None
            if (
                isinstance(first, ast.Expr)
                and isinstance(first.value, ast.Constant)
                and isinstance(first.value.value, str)
            ):
                ids.add(id(first.value))
    return ids


def _parents(tree: ast.AST) -> dict[int, ast.AST]:
    return {
        id(child): parent
        for parent in _walk(tree)
        for child in ast.iter_child_nodes(parent)
    }


def _is_mock_module(name: str) -> bool:
    return name in MOCK_MODULES or name.startswith("unittest.mock")


def _string_arguments(node: ast.Call) -> list[str]:
    return [
        arg.value
        for arg in node.args
        if isinstance(arg, ast.Constant) and isinstance(arg.value, str)
    ]


def _module_names(tree: ast.AST, module: str) -> set[str]:
    """The names `import <module> [as x]` binds in the file."""
    return {
        alias.asname or alias.name
        for node in _walk(tree)
        if isinstance(node, ast.Import)
        for alias in node.names
        if alias.name == module
    }


def mock_violations(tree: ast.AST) -> list[Violation]:
    found: list[Violation] = []
    unittest_names = _module_names(tree, "unittest")
    aliases = _aliases(tree)
    for node in _walk(tree):
        line = getattr(node, "lineno", 0)
        if isinstance(node, ast.Import):
            found.extend(
                Violation(Rule.MOCK, line, f"imports {alias.name}")
                for alias in node.names
                if _is_mock_module(alias.name)
            )
        elif isinstance(node, ast.ImportFrom):
            module = node.module or ""
            if _is_mock_module(module):
                found.append(
                    Violation(Rule.MOCK, line, f"imports from {module}")
                )
            elif module == "unittest" and any(
                a.name == "mock" for a in node.names
            ):
                found.append(
                    Violation(Rule.MOCK, line, "imports unittest.mock")
                )
        elif isinstance(node, ast.arg) and node.arg == MOCK_FIXTURE:
            found.append(Violation(Rule.MOCK, line, "uses the mocker fixture"))
        elif (
            isinstance(node, ast.Attribute)
            and node.attr == "mock"
            and isinstance(node.value, ast.Name)
            and node.value.id in unittest_names
        ):
            found.append(Violation(Rule.MOCK, line, "uses unittest.mock"))
        elif isinstance(node, ast.Call):
            # importlib.import_module("unittest.mock"), usefixtures("mocker")
            called = _call_name(node)
            if aliases.get(called or "", called) in STRING_MOCK_CALLS:
                found.extend(
                    Violation(Rule.MOCK, line, f"names {text!r} as a string")
                    for text in _string_arguments(node)
                    if _is_mock_module(text) or text == MOCK_FIXTURE
                )
    return found


def monkeypatch_violations(tree: ast.AST) -> list[Violation]:
    found: list[Violation] = []
    parents = _parents(tree)
    for node in _walk(tree):
        line = getattr(node, "lineno", 0)
        if isinstance(node, ast.ImportFrom) and (
            (node.module or "").startswith("_pytest.monkeypatch")
            or any(alias.name == MONKEYPATCH_CLASS for alias in node.names)
        ):
            found.append(
                Violation(
                    Rule.MONKEYPATCH, line, f"imports {MONKEYPATCH_CLASS}"
                )
            )
        elif isinstance(node, ast.Import) and any(
            alias.name.startswith("_pytest.monkeypatch")
            for alias in node.names
        ):
            found.append(
                Violation(
                    Rule.MONKEYPATCH, line, "imports _pytest.monkeypatch"
                )
            )
        elif isinstance(node, ast.Call) and MONKEYPATCH in _string_arguments(
            node
        ):
            if _call_name(node) == "getfixturevalue":
                found.append(
                    Violation(
                        Rule.MONKEYPATCH,
                        line,
                        "getfixturevalue('monkeypatch')",
                    )
                )
        if isinstance(node, ast.Attribute):
            value = node.value
            if (
                isinstance(value, ast.Name)
                and value.id == MONKEYPATCH
                and node.attr not in ALLOWED_MONKEYPATCH
            ):
                found.append(
                    Violation(
                        Rule.MONKEYPATCH, line, f"monkeypatch.{node.attr}"
                    )
                )
            if node.attr == MONKEYPATCH_CLASS:
                found.append(
                    Violation(Rule.MONKEYPATCH, line, MONKEYPATCH_CLASS)
                )
        elif (
            isinstance(node, ast.Name)
            and node.id == MONKEYPATCH
            and isinstance(node.ctx, ast.Load)
            and not isinstance(parents.get(id(node)), ast.Attribute)
        ):
            found.append(
                Violation(
                    Rule.MONKEYPATCH, line, "monkeypatch is passed around"
                )
            )
    return found


def _root_name(target: ast.expr) -> str | None:
    """The name at the root of `Note.Settings.name`, `Note.model_fields[x]`
    or `type(Note).x`."""
    node = target
    while True:
        if isinstance(node, ast.Attribute | ast.Subscript | ast.NamedExpr):
            node = node.value
        elif (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "type"
            and len(node.args) == 1
        ):
            node = node.args[0]
        else:
            break
    return node.id if isinstance(node, ast.Name) else None


def _targets(node: ast.AST) -> list[ast.expr]:
    raw: list[ast.expr]
    if isinstance(node, ast.Assign):
        raw = list(node.targets)
    elif isinstance(node, ast.AugAssign | ast.AnnAssign):
        raw = [node.target]
    elif isinstance(node, ast.Delete):
        raw = list(node.targets)
    else:
        return []
    flat: list[ast.expr] = []
    while raw:
        item = raw.pop()
        if isinstance(item, ast.Tuple | ast.List):
            raw.extend(item.elts)
        else:
            flat.append(item)
    return flat


DICT_MUTATORS = frozenset({"update", "pop", "popitem", "setdefault", "clear"})
ATTRIBUTE_WRITERS = frozenset(
    {"setattr", "delattr", "__setattr__", "__delattr__"}
)


def _bound_names(target: ast.expr) -> list[str]:
    if isinstance(target, ast.Name):
        return [target.id]
    if isinstance(target, ast.Tuple | ast.List):
        return [name for item in target.elts for name in _bound_names(item)]
    return []


def _pairs(node: ast.AST) -> list[tuple[ast.expr, ast.expr]]:
    """(target, value) of the ways a name is bound to a name: `M = Note`,
    `M: type = Note`, `M, K = Note, 1`, `for M in [Note]`, `(M := Note)`."""
    pairs: list[tuple[ast.expr, ast.expr]] = []
    if isinstance(node, ast.Assign):
        for target in node.targets:
            if isinstance(target, ast.Tuple | ast.List) and isinstance(
                node.value, ast.Tuple | ast.List
            ):
                pairs.extend(zip(target.elts, node.value.elts, strict=False))
            else:
                pairs.append((target, node.value))
    elif isinstance(node, ast.AnnAssign):
        if node.value is not None:
            pairs.append((node.target, node.value))
    elif isinstance(node, ast.NamedExpr):
        pairs.append((node.target, node.value))
    elif isinstance(node, ast.For | ast.comprehension) and isinstance(
        node.iter, ast.Tuple | ast.List | ast.Set
    ):
        pairs.extend((node.target, item) for item in node.iter.elts)
    return pairs


def _names_of_models(tree: ast.AST, models: set[str]) -> set[str]:
    """The models and every name that is bound to one (`M = Note`)."""
    names = set(models)
    changed = True
    while changed:
        changed = False
        for node in _walk(tree):
            for target, value in _pairs(node):
                if isinstance(value, ast.Name) and value.id in names:
                    for name in _bound_names(target):
                        if name not in names:
                            names.add(name)
                            changed = True
    return names


def mutation_violations(tree: ast.AST, models: set[str]) -> list[Violation]:
    found: list[Violation] = []
    names = _names_of_models(tree, models)
    for node in _walk(tree):
        line = getattr(node, "lineno", 0)
        for target in _targets(node):
            root = _root_name(target)
            if (
                isinstance(target, ast.Attribute | ast.Subscript)
                and root in names
            ):
                found.append(
                    Violation(
                        Rule.CLASS_MUTATION, line, f"changes the model {root}"
                    )
                )
        if not isinstance(node, ast.Call):
            continue
        name = _call_name(node)
        if (
            name in ATTRIBUTE_WRITERS
            and node.args
            and isinstance(node.args[0], ast.Name)
            and node.args[0].id in names
        ):
            found.append(
                Violation(
                    Rule.CLASS_MUTATION,
                    line,
                    f"{name} on the model {node.args[0].id}",
                )
            )
        elif (
            name in DICT_MUTATORS
            and isinstance(node.func, ast.Attribute)
            and isinstance(node.func.value, ast.Attribute | ast.Subscript)
            and _root_name(node.func.value) in names
        ):
            found.append(
                Violation(
                    Rule.CLASS_MUTATION,
                    line,
                    f"{name} on a member of the model "
                    f"{_root_name(node.func.value)}",
                )
            )
    return found


def name_violations(classes: dict[str, ast.ClassDef]) -> list[Violation]:
    found: list[Violation] = []
    for name, node in classes.items():
        problem = None
        if name.startswith("Test"):
            problem = "starts with Test"
        elif name.endswith("Settings"):
            problem = "ends with Settings"
        elif NUMBERED_NAME.search(name):
            problem = (
                "ends in a digit (a numbered placeholder or a task number)"
            )
        elif sum(char.isdigit() for char in name) >= MANY_DIGITS:
            problem = f"has {MANY_DIGITS} or more digits (a task number)"
        if problem:
            found.append(
                Violation(
                    Rule.MODEL_NAME, node.lineno, f"the model {name} {problem}"
                )
            )
    return found


CLIENT_NAMES = frozenset({"mongo", "mongo_client", "mongodb_client"})
# `client["name"]` names a database whatever the variable is called
CLIENT_SUBSCRIPTS = CLIENT_NAMES | {"client", "cli"}
# What a pymongo client really has; any other `client.<name>` is a database.
# Databases that every server has, named by the server, not by the test.
CLIENT_MEMBERS = frozenset(dir(AsyncMongoClient)) | SERVER_DATABASES


def address_violations(tree: ast.AST) -> list[Violation]:
    skipped = _docstrings(tree)
    found = [
        Violation(
            Rule.FIXED_ADDRESS, node.lineno, "a fixed address or database name"
        )
        for node in _walk(tree)
        if isinstance(node, ast.Constant)
        and isinstance(node.value, str)
        and id(node) not in skipped
        and FIXED_ADDRESS.search(node.value)
    ]
    for node in _walk(tree):
        text = _fixed_name_or_port(node)
        if text:
            found.append(
                Violation(Rule.FIXED_ADDRESS, getattr(node, "lineno", 0), text)
            )
    return found


def _is_port_name(name: str | None) -> bool:
    return name is not None and PORT_WORD in name.lower().split("_")


def _fixed_int(node: ast.expr | None) -> bool:
    return (
        isinstance(node, ast.Constant)
        and isinstance(node.value, int)
        and not isinstance(node.value, bool)
        and node.value != 0
    )


def _fixed_str(node: ast.expr | None) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    return None


def _fixed_address_tuple(node: ast.expr | None) -> bool:
    return (
        isinstance(node, ast.Tuple | ast.List)
        and len(node.elts) == 2
        and _fixed_int(node.elts[1])
    )


def _fixed_socket_address(node: ast.Call, called: str) -> bool:
    """`s.bind(("host", 8000))`, `create_connection(("h", 80))`,
    `open_connection("h", 8000)`, `start_server(callback, "h", 8000)`,
    `bind(address=("h", 8000))`: a literal port other than 0."""
    first, port = SOCKET_ARGUMENTS[called]
    if any(
        keyword.arg == ADDRESS_KEYWORD and _fixed_address_tuple(keyword.value)
        for keyword in node.keywords
    ):
        return True
    if port is None:
        return len(node.args) > first and _fixed_address_tuple(
            node.args[first]
        )
    return len(node.args) > port and _fixed_int(node.args[port])


def _fixed_name_or_port(node: ast.AST) -> str | None:
    """A port or a database name written into the test (port 0 and names
    that the server itself has are fine)."""
    database = "a database named in the test (use unique_database_name)"
    port = "a fixed port (use closed_port or port 0)"
    if isinstance(node, ast.Attribute):
        if (
            isinstance(node.value, ast.Name)
            and node.value.id in CLIENT_NAMES
            and node.attr not in CLIENT_MEMBERS
        ):
            return database
    elif isinstance(node, ast.Subscript):
        name = _fixed_str(node.slice)
        if (
            isinstance(node.value, ast.Name)
            and node.value.id in CLIENT_SUBSCRIPTS
            and name is not None
            and name not in SERVER_DATABASES
        ):
            return database
    elif isinstance(node, ast.Call):
        called = _call_name(node)
        first = _fixed_str(node.args[0]) if node.args else None
        if (
            called in DATABASE_GETTERS
            and first is not None
            and first not in SERVER_DATABASES
        ):
            return database
        if called in SOCKET_ARGUMENTS and _fixed_socket_address(node, called):
            return "a fixed host and port (use closed_port or port 0)"
        for keyword in node.keywords:
            if called == INIT_HELPER and keyword.arg == "name":
                if _fixed_str(keyword.value) is not None:
                    return database
            if keyword.arg == "host" and _fixed_str(keyword.value) in (
                FIXED_HOSTS
            ):
                return "a fixed host (use the address the helper gives)"
            if _is_port_name(keyword.arg) and _fixed_int(keyword.value):
                return port
    elif isinstance(node, ast.Assign | ast.AnnAssign):
        value = node.value
        if _fixed_int(value) and any(
            _is_port_name(name)
            for target in _targets(node)
            for name in [
                *_bound_names(target),
                *([target.attr] if isinstance(target, ast.Attribute) else []),
            ]
        ):
            return port
    elif isinstance(node, ast.Dict):
        if any(
            _is_port_name(_fixed_str(key)) and _fixed_int(value)
            for key, value in zip(node.keys, node.values, strict=True)
        ):
            return port
    elif isinstance(node, ast.arguments):
        defaults = [*node.defaults, *node.kw_defaults]
        names = [arg.arg for arg in [*node.args, *node.kwonlyargs]]
        pairs = zip(reversed(names), reversed(defaults), strict=False)
        if any(_is_port_name(n) and _fixed_int(d) for n, d in pairs):
            return port
    elif isinstance(node, ast.List | ast.Tuple):
        for left, right in zip(node.elts, node.elts[1:], strict=False):
            text = _fixed_str(right)
            if _fixed_str(left) in PORT_FLAGS and (
                _fixed_int(right)
                or (text is not None and text.isdigit() and text != "0")
            ):
                return port
    return None


def _call_name(node: ast.Call) -> str | None:
    if isinstance(node.func, ast.Name):
        return node.func.id
    if isinstance(node.func, ast.Attribute):
        return node.func.attr
    return None


def _is_autouse(decorator: ast.expr, aliases: dict[str, str]) -> bool:
    name = (
        _base_name(decorator.func) if isinstance(decorator, ast.Call) else None
    )
    return (
        isinstance(decorator, ast.Call)
        and aliases.get(name or "", name) == "fixture"
        and any(
            keyword.arg == "autouse"
            and isinstance(keyword.value, ast.Constant)
            and keyword.value.value is True
            for keyword in decorator.keywords
        )
    )


def _init_name(node: ast.AST, aliases: dict[str, str]) -> str | None:
    """`init_beanie` for a reference to it, under any name, as a call, an
    argument (`partial(init_beanie, ...)`) or `getattr(x, "init_beanie")`."""
    if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load):
        real = aliases.get(node.id, node.id)
    elif isinstance(node, ast.Attribute):
        real = node.attr
    elif (
        isinstance(node, ast.Call)
        and _call_name(node) == "getattr"
        and any(text in INIT_CALLS for text in _string_arguments(node))
    ):
        return next(t for t in _string_arguments(node) if t in INIT_CALLS)
    else:
        return None
    return real if real in INIT_CALLS else None


def _calls_init(
    function: ast.FunctionDef | ast.AsyncFunctionDef,
    functions: dict[str, ast.FunctionDef | ast.AsyncFunctionDef],
    aliases: dict[str, str],
    seen: set[str],
) -> bool:
    """Does the function set models up, directly or through a function of
    the same file that it calls?"""
    seen.add(function.name)
    for inner in ast.walk(function):
        if _init_name(inner, aliases):
            return True
        if isinstance(inner, ast.Call):
            called = _call_name(inner)
            if called is None:
                continue
            if aliases.get(called, called) == INIT_HELPER:
                return True
            if (
                called in functions
                and called not in seen
                and _calls_init(functions[called], functions, aliases, seen)
            ):
                return True
    return False


def _usefixtures_names(tree: ast.Module) -> set[str]:
    """Fixtures a module-level `pytestmark = ...usefixtures("x")` starts."""
    names: set[str] = set()
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(
            isinstance(t, ast.Name) and t.id == "pytestmark"
            for t in node.targets
        ):
            for inner in ast.walk(node.value):
                if isinstance(inner, ast.Call):
                    names.update(_string_arguments(inner))
    return names


def init_violations(tree: ast.Module) -> list[Violation]:
    found: list[Violation] = []
    aliases = _aliases(tree)
    functions = {
        node.name: node
        for node in _walk(tree)
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef)
    }
    for node in _walk(tree):
        name = _init_name(node, aliases)
        if name:
            found.append(
                Violation(
                    Rule.DIRECT_INIT,
                    getattr(node, "lineno", 0),
                    f"{name} is used directly; use tests.support.database.init",
                )
            )
    started = _usefixtures_names(tree)
    for function in functions.values():
        autouse = any(_is_autouse(d, aliases) for d in function.decorator_list)
        if (autouse or function.name in started) and _calls_init(
            function, functions, aliases, set()
        ):
            found.append(
                Violation(
                    Rule.AUTOUSE_INIT,
                    function.lineno,
                    f"the fixture {function.name} sets models up for every "
                    "test; each test or class inits only the models it uses",
                )
            )
    return found


def _has_call(node: ast.AST, names: frozenset[str]) -> bool:
    return any(
        isinstance(inner, ast.Call) and _call_name(inner) in names
        for inner in ast.walk(node)
    )


def _names_from_calls(tree: ast.AST, names: frozenset[str]) -> set[str]:
    """The variables that hold the result of one of the calls."""
    return {
        name
        for node in _walk(tree)
        if isinstance(node, ast.Assign | ast.AnnAssign)
        and node.value is not None
        and _has_call(node.value, names)
        for target in _targets(node)
        for name in _bound_names(target)
    }


def _mentions(node: ast.AST, names: set[str]) -> bool:
    return any(
        isinstance(inner, ast.Name) and inner.id in names
        for inner in ast.walk(node)
    )


FILE_QUESTIONS = EXISTENCE_CHECKS | LISTING_CALLS


def skip_violations(tree: ast.AST) -> list[Violation]:
    """A test that skips because a file of the repository is missing hides a
    defect: the file must exist, or the test must go. Found: `pytest.skip`
    inside an `if` that asks whether a path exists or lists a folder,
    `skipif` with such a condition, and `parametrize` over a listing of a
    folder (an empty folder gives one skipped test); also when the answer
    was first kept in a variable."""
    found: list[Violation] = []
    asked = _names_from_calls(tree, FILE_QUESTIONS)
    listed = _names_from_calls(tree, LISTING_CALLS)

    def file_question(node: ast.AST) -> bool:
        return _has_call(node, FILE_QUESTIONS) or _mentions(node, asked)

    for node in _walk(tree):
        line = getattr(node, "lineno", 0)
        if (
            isinstance(node, ast.If)
            and file_question(node.test)
            and any(
                isinstance(inner, ast.Call)
                and _call_name(inner) in {"skip", "importorskip"}
                for stmt in node.body
                for inner in ast.walk(stmt)
            )
        ):
            found.append(
                Violation(
                    Rule.MISSING_FILE_SKIP,
                    line,
                    "skips when a path is missing",
                )
            )
        elif isinstance(node, ast.Call):
            name = _call_name(node)
            if name == "skipif" and node.args and file_question(node.args[0]):
                found.append(
                    Violation(
                        Rule.MISSING_FILE_SKIP,
                        line,
                        "skipif on a path that does not exist",
                    )
                )
            elif (
                name == "parametrize"
                and any(
                    _has_call(arg, LISTING_CALLS) or _mentions(arg, listed)
                    for arg in node.args[1:2]
                )
            ) or (
                name == "fixture"
                and any(
                    keyword.arg == "params"
                    and (
                        _has_call(keyword.value, LISTING_CALLS)
                        or _mentions(keyword.value, listed)
                    )
                    for keyword in node.keywords
                )
            ):
                found.append(
                    Violation(
                        Rule.MISSING_FILE_SKIP,
                        line,
                        "parametrize or fixture params over a listing of a "
                        "folder: a missing folder gives one skipped test",
                    )
                )
    return found


def _marker_names(tree: ast.AST) -> list[tuple[str, int]]:
    """Every `pytest.mark.<name>` with its line."""
    names: list[tuple[str, int]] = []
    for node in _walk(tree):
        if (
            isinstance(node, ast.Attribute)
            and isinstance(node.value, ast.Attribute)
            and node.value.attr == "mark"
            and isinstance(node.value.value, ast.Name)
            and node.value.value.id == "pytest"
        ):
            names.append((node.attr, node.lineno))
    return names


def marker_violations(
    tree: ast.AST, registered: frozenset[str]
) -> list[Violation]:
    known = registered | BUILTIN_MARKERS | PLUGIN_MARKERS
    return [
        Violation(
            Rule.UNKNOWN_MARKER, line, f"pytest.mark.{name} is not registered"
        )
        for name, line in _marker_names(tree)
        if name not in known
    ]


def layer_violations(
    tree: ast.Module, folder: PurePosixPath
) -> list[Violation]:
    if LAYER_NAMES & set(folder_markers(folder)):
        return []
    for node in tree.body:
        if isinstance(node, ast.Assign | ast.AnnAssign):
            names = [t for t in _targets(node) if isinstance(t, ast.Name)]
            value = node.value
            if (
                any(name.id == "pytestmark" for name in names)
                and value is not None
                and any(
                    mark in LAYER_NAMES for mark, _ in _marker_names(value)
                )
            ):
                return []
    return [
        Violation(
            Rule.NO_LAYER,
            1,
            "no layer: add `pytestmark = pytest.mark.<unit|feature|scenario|"
            "contract|e2e|browser|visual>` or put the file in a folder with a "
            "default layer (tests/support/layers.py)",
        )
    ]


def _resolve(module: str, root: Path) -> Path | None:
    parts = module.split(".")[1:]
    base = root.joinpath(*parts)
    if base.with_suffix(".py").is_file():
        return base.with_suffix(".py")
    if (base / "__init__.py").is_file():
        return base / "__init__.py"
    return None


def _is_support(module: str) -> bool:
    return module == SUPPORT_MODULE or module.startswith(SUPPORT_MODULE + ".")


def _is_tests_module(module: str) -> bool:
    return module == TESTS_PACKAGE or module.startswith(TESTS_PACKAGE + ".")


def _is_test_module_file(path: Path) -> bool:
    return (
        path.name.startswith("test_")
        or path.name == "conftest.py"
        or path.name in MODEL_FILE_NAMES
    )


def _import_violations(
    line: int, module: str, names: list[str], root: Path
) -> list[Violation]:
    """One import of `tests.<module>` (with the imported `names`, which may
    themselves be modules): a test file or a conftest is refused. A model in
    a helper module is refused where it is declared (SHARED_MODEL)."""
    dotted_names = [module, *(f"{module}.{name}" for name in names)]
    resolved = [
        path
        for dotted in dotted_names
        if (path := _resolve(dotted, root)) is not None
    ]
    if not resolved:
        return [
            Violation(
                Rule.CROSS_FILE_IMPORT,
                line,
                f"imports {module}, which is not a module under tests/",
            )
        ]
    found: list[Violation] = []
    for path in resolved:
        if _is_test_module_file(path):
            found.append(
                Violation(
                    Rule.CROSS_FILE_IMPORT,
                    line,
                    f"imports from {path.name}, a test file or a conftest; "
                    "a test file declares its own models and takes nothing "
                    "from another test file",
                )
            )
    return found


def import_violations(tree: ast.AST, root: Path) -> list[Violation]:
    found: list[Violation] = []
    for node in _walk(tree):
        if isinstance(node, ast.ImportFrom):
            if node.level > 0:
                found.append(
                    Violation(
                        Rule.CROSS_FILE_IMPORT,
                        node.lineno,
                        "a relative import; use tests.<folder>.<helper> for a "
                        "helper, never for a test file or a model",
                    )
                )
            elif node.module and _is_tests_module(node.module):
                if not _is_support(node.module):
                    found.extend(
                        _import_violations(
                            node.lineno,
                            node.module,
                            [alias.name for alias in node.names],
                            root,
                        )
                    )
        elif isinstance(node, ast.Import):
            for alias in node.names:
                if _is_tests_module(alias.name) and not _is_support(
                    alias.name
                ):
                    found.extend(
                        _import_violations(node.lineno, alias.name, [], root)
                    )
    return found


def _imported_names(tree: ast.AST) -> tuple[set[str], set[str]]:
    """(modules, classes) that the file imports: `import socket`, and the
    capitalised names of `from decimal import Context` (not from tests)."""
    modules: set[str] = set()
    classes: set[str] = set()
    for node in _walk(tree):
        if isinstance(node, ast.Import):
            modules.update(
                (alias.asname or alias.name).partition(".")[0]
                for alias in node.names
                if not _is_tests_module(alias.name)
            )
        elif (
            isinstance(node, ast.ImportFrom)
            and node.level == 0
            and not _is_tests_module(node.module or "")
        ):
            classes.update(
                alias.asname or alias.name
                for alias in node.names
                if (alias.asname or alias.name)[:1].isupper()
            )
    return modules, classes


def _is_dunder(name: str) -> bool:
    return name.startswith("__") and name.endswith("__")


ENVIRON_CALLS = frozenset({"putenv", "unsetenv"})


def _is_environ(node: ast.AST, names: set[str]) -> bool:
    return (isinstance(node, ast.Attribute) and node.attr == "environ") or (
        isinstance(node, ast.Name) and node.id in names
    )


def _environ_names(tree: ast.AST) -> set[str]:
    """`from os import environ [as e]` and `E = os.environ`."""
    names = {
        alias.asname or alias.name
        for node in _walk(tree)
        if isinstance(node, ast.ImportFrom) and node.module == "os"
        for alias in node.names
        if alias.name == "environ"
    }
    for node in _walk(tree):
        if isinstance(node, ast.Assign) and _is_environ(node.value, names):
            names.update(
                name
                for target in node.targets
                for name in _bound_names(target)
            )
    return names


def state_violations(tree: ast.AST, models: set[str]) -> list[Violation]:
    """Changes of the test process that a child process does without them:
    `sys.modules` written, a dunder or an attribute set on a class or a
    module that the test did not write (a patch under another name). A
    model is the business of the class-mutation rule; an attribute of a class
    of the test file itself may be set, a dunder (`__init__`) may not."""
    modules, imported = _imported_names(tree)
    local = {
        node.name
        for node in _walk(tree)
        if isinstance(node, ast.ClassDef) and node.name not in models
    }
    environ = _environ_names(tree)
    found: list[Violation] = []

    def add(node: ast.AST, text: str) -> None:
        found.append(
            Violation(Rule.GLOBAL_STATE, getattr(node, "lineno", 0), text)
        )

    for node in _walk(tree):
        for target in _targets(node):
            if (
                isinstance(target, ast.Subscript)
                and isinstance(target.value, ast.Attribute)
                and target.value.attr == "modules"
            ):
                add(node, "writes sys.modules")
            elif isinstance(target, ast.Subscript) and _is_environ(
                target.value, environ
            ):
                add(node, "writes os.environ (use monkeypatch.setenv)")
            elif isinstance(target, ast.Attribute):
                owner = target.value
                if not isinstance(owner, ast.Name):
                    continue
                if _is_dunder(target.attr) and owner.id in local | imported:
                    add(node, f"sets {target.attr} on {owner.id}")
                elif owner.id in modules | imported:
                    add(node, f"sets an attribute of {owner.id}")
        if (
            isinstance(node, ast.Call)
            and _call_name(node) in DICT_MUTATORS
            and isinstance(node.func, ast.Attribute)
            and isinstance(node.func.value, ast.Attribute)
            and node.func.value.attr == "modules"
        ):
            add(node, f"{_call_name(node)} on sys.modules")
        elif (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and (
                (
                    node.func.attr in DICT_MUTATORS
                    and _is_environ(node.func.value, environ)
                )
                or node.func.attr in ENVIRON_CALLS
            )
        ):
            add(node, f"{node.func.attr} on the process environment")
    return found


PATH_PASSES = frozenset(
    {
        "resolve",
        "absolute",
        "abspath",
        "realpath",
        "Path",
        "with_name",
        "with_suffix",
        "with_stem",
    }
)
PATH_JOINS = frozenset({"join"})
PATH_SPLITS = frozenset({"rsplit", "split", "rpartition", "partition"})
PARENT_STEP = ".."
PARENT_NAMES = frozenset({"pardir"})  # os.pardir
MAX_ROUNDS = 8
OWN_FOLDER = 1  # `Path(__file__).parent`: the folder of the test, no more


def _is_up(node: ast.AST) -> bool:
    """`".."` or `os.pardir`: one folder up in a joined path."""
    return (isinstance(node, ast.Constant) and node.value == PARENT_STEP) or (
        (isinstance(node, ast.Attribute) and node.attr in PARENT_NAMES)
        or (isinstance(node, ast.Name) and node.id in PARENT_NAMES)
    )


def _is_file_name(node: ast.AST) -> bool:
    return (isinstance(node, ast.Name) and node.id == "__file__") or (
        isinstance(node, ast.Attribute) and node.attr == "__file__"
    )


def _depth(node: ast.AST, known: dict[str, int]) -> int | None:
    """How many folders above the file itself an expression is: `__file__`
    is 0, `.parent` 1, `.parents[1]` 2, `dirname(x)` one more than x,
    `join(x, "..", "..")` two more, `Path(x) / ".."` one more. None: not
    derived from `__file__`."""
    if _is_file_name(node):
        return 0
    if isinstance(node, ast.Name):
        return known.get(node.id)
    if isinstance(node, ast.Attribute):
        inner = _depth(node.value, known)
        if inner is not None and node.attr == "parent":
            return inner + 1
        return inner if node.attr in PATH_PASSES | {"parents"} else None
    if isinstance(node, ast.Subscript):
        inner = _depth(node.value, known)
        if (
            inner is not None
            and isinstance(node.value, ast.Attribute)
            and node.value.attr == "parents"
        ):
            index = node.slice
            step = index.value if isinstance(index, ast.Constant) else 99
            return inner + (step if isinstance(step, int) else 99) + 1
        if inner is not None and isinstance(node.value, ast.Call):
            return (
                inner + 99 if _call_name(node.value) in PATH_SPLITS else inner
            )
        return None
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div):
        left = _depth(node.left, known)
        if left is not None:
            return left + (1 if _is_up(node.right) else 0)
        return None
    if isinstance(node, ast.Call):
        name = _call_name(node)
        if isinstance(node.func, ast.Attribute) and name in PATH_SPLITS:
            inner = _depth(node.func.value, known)
            return None if inner is None else inner + 99
        if isinstance(node.func, ast.Attribute) and name in PATH_PASSES:
            return _depth(node.func.value, known)  # `.resolve()`
        if isinstance(node.func, ast.Attribute) and name == "joinpath":
            inner = _depth(node.func.value, known)
            if inner is None:
                return None
            return inner + sum(_is_up(arg) for arg in node.args)
        args = [_depth(arg, known) for arg in node.args]
        base = next((depth for depth in args if depth is not None), None)
        if base is None:
            return None
        if name == "dirname":
            return base + 1
        if name in PATH_JOINS:
            return base + sum(_is_up(arg) for arg in node.args)
        if name in PATH_PASSES:
            return base
        if isinstance(node.func, ast.Attribute):
            return _depth(node.func.value, known)
    return None


def _up_augment(node: ast.AST, known: dict[str, int]) -> str | None:
    """The name in `HERE /= ".."` when it holds a path from `__file__`."""
    if (
        isinstance(node, ast.AugAssign)
        and isinstance(node.op, ast.Div)
        and isinstance(node.target, ast.Name)
        and node.target.id in known
        and _is_up(node.value)
    ):
        return node.target.id
    return None


def _file_names(tree: ast.AST) -> dict[str, int]:
    """The variables that hold a path derived from `__file__`, with their
    depth (`HERE = Path(__file__).parent` is 1)."""
    known: dict[str, int] = {}
    changed = True
    rounds = 0
    while changed and rounds < MAX_ROUNDS:  # `H = H.parent` never settles
        changed = False
        rounds += 1
        for node in _walk(tree):
            up_name = _up_augment(node, known)
            if up_name:
                known[up_name] += 1
                changed = True
                continue
            if not isinstance(node, ast.Assign | ast.AnnAssign):
                continue
            if node.value is None:
                continue
            depth = _depth(node.value, known)
            if depth is None:
                continue
            for target in _targets(node):
                for name in _bound_names(target):
                    if depth > known.get(name, -1):
                        known[name] = depth
                        changed = True
    return known


def root_violations(tree: ast.AST) -> list[Violation]:
    """The root of the repository comes from `REPOSITORY`
    (tests/support/process.py), not from counting folders above `__file__`
    (also through a variable that holds the folder of the test). The folder
    of the test itself (`Path(__file__).parent`) is fine."""
    known = _file_names(tree)
    found: list[Violation] = []
    for node in _walk(tree):
        if (
            _up_augment(node, known)
            and known[_up_augment(node, known) or ""] > OWN_FOLDER
        ):
            found.append(
                Violation(
                    Rule.REPO_ROOT_PATH,
                    getattr(node, "lineno", 0),
                    "a path counted up from __file__; use "
                    "tests.support.process.REPOSITORY",
                )
            )
            continue
        if not isinstance(
            node, ast.Attribute | ast.Subscript | ast.Call | ast.BinOp
        ):
            continue
        depth = _depth(node, known)
        if depth is None or depth <= OWN_FOLDER:
            continue
        children = [
            _depth(child, known)
            for child in ast.iter_child_nodes(node)
            if isinstance(child, ast.expr)
        ]
        if any(child is not None and child >= depth for child in children):
            continue  # reported at the inner node
        found.append(
            Violation(
                Rule.REPO_ROOT_PATH,
                getattr(node, "lineno", 0),
                "a path counted up from __file__; use "
                "tests.support.process.REPOSITORY",
            )
        )
    return found


def _under(folder: PurePosixPath, names: Iterable[str]) -> bool:
    return any(
        folder == PurePosixPath(name) or PurePosixPath(name) in folder.parents
        for name in names
    )


def check_file(
    path: Path, root: Path, registered: frozenset[str]
) -> list[Violation]:
    """The broken rules of one file under `root` (the tests/ folder)."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    folder = PurePosixPath(path.relative_to(root).parent.as_posix())
    is_typing_check = (
        folder == PurePosixPath("typing") and path.name != "__init__.py"
    )
    is_test_file = path.name.startswith("test_") and path.suffix == ".py"
    classes = model_classes(tree)
    found: list[Violation] = []
    if path.name in MODEL_FILE_NAMES:
        found.append(
            Violation(Rule.MODELS_FILE, 1, f"{path.name} in a test folder")
        )
    elif classes and not is_test_file and not is_typing_check:
        found.extend(
            Violation(
                Rule.SHARED_MODEL,
                node.lineno,
                f"the model {name} is declared in {path.name}, not in a test file",
            )
            for name, node in classes.items()
        )
    found.extend(import_violations(tree, root))
    found.extend(mock_violations(tree))
    found.extend(monkeypatch_violations(tree))
    found.extend(mutation_violations(tree, set(classes)))
    found.extend(name_violations(classes))
    found.extend(address_violations(tree))
    found.extend(marker_violations(tree, registered))
    found.extend(skip_violations(tree))
    if _has_task_number(path.stem):
        found.append(
            Violation(
                Rule.TASK_NUMBER_FILE,
                0,
                "a task number in a file name; name files by behavior",
            )
        )
    if not _under(folder, (HELPER_FOLDER,)):
        found.extend(state_violations(tree, set(classes)))
        found.extend(root_violations(tree))
    if not _under(folder, (*INIT_SUBJECT_FOLDERS, HELPER_FOLDER)):
        found.extend(init_violations(tree))
    if is_test_file:
        found.extend(layer_violations(tree, folder))
    return sorted(
        found, key=lambda violation: (violation.line, violation.rule)
    )


def _has_task_number(name: str) -> bool:
    return any(
        token not in DOMAIN_TOKENS and TASK_TOKEN.fullmatch(token)
        for token in NAME_SEPARATORS.split(name)
    )


def _python_files(root: Path) -> list[Path]:
    return sorted(
        path
        for path in root.rglob("*.py")
        if not SKIPPED_FOLDERS & set(path.relative_to(root).parts)
    )


def check_tree(
    root: Path, registered: frozenset[str]
) -> dict[str, list[Violation]]:
    """Every broken rule under `root`, by the path of the file or folder."""
    broken: dict[str, list[Violation]] = {}
    folders: set[Path] = set()
    for path in _python_files(root):
        found = check_file(path, root, registered)
        if found:
            broken[path.relative_to(root).as_posix()] = found
        folders.add(path.parent)
    for folder in sorted(folders):
        relative = folder.relative_to(root)
        if any(_has_task_number(part) for part in relative.parts):
            broken[relative.as_posix() + "/"] = [
                Violation(
                    Rule.TASK_NUMBER_FOLDER,
                    0,
                    "a task number or work package in a folder name; folders are areas",
                )
            ]
    return broken


def main() -> int:
    tests = Path(__file__).resolve().parents[1]
    markers = registered_markers(tests.parent / "pyproject.toml")
    broken = check_tree(tests, markers)
    for name, violations in sorted(broken.items()):
        for violation in violations:
            print(
                f"{name}:{violation.line}: {violation.rule.value}: {violation.text}"
            )
    print(f"{len(broken)} files or folders break a rule")
    return 1 if broken else 0


if __name__ == "__main__":
    sys.exit(main())
