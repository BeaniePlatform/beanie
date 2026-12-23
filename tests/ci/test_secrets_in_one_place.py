"""Single-owner contract for secret length and key derivation.

`MIN_SECRET = 32` and `Secrets.derive(...)` belong in `beanie/auth/_secrets.py`
alone; `beanie/platform/admin/_sessions.py` and `beanie/platform/admin/embedded.py` reuse them
rather than keeping their own copy, length literal, or HMAC derivation.
"""

from __future__ import annotations

import ast
from pathlib import Path

from tests.support.process import REPOSITORY

ROOT = REPOSITORY


def _beanie_files() -> list[tuple[str, Path]]:
    return [
        (path.relative_to(ROOT).as_posix(), path)
        for path in sorted((ROOT / "beanie").rglob("*.py"))
    ]


def min_secret_definitions(source: str) -> list[int]:
    """Line numbers where `MIN_SECRET` is assigned in `source`."""
    lines: list[int] = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Assign):
            if any(
                isinstance(target, ast.Name) and target.id == "MIN_SECRET"
                for target in node.targets
            ):
                lines.append(node.lineno)
        elif (
            isinstance(node, ast.AnnAssign)
            and isinstance(node.target, ast.Name)
            and node.target.id == "MIN_SECRET"
        ):
            lines.append(node.lineno)
    return sorted(lines)


def derive_definitions(source: str) -> list[int]:
    """Line numbers where a function whose name contains `derive` is defined."""
    return sorted(
        node.lineno
        for node in ast.walk(ast.parse(source))
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        and "derive" in node.name.lower()
    )


def string_constants_matching(source: str, needle: str) -> list[int]:
    """Line numbers where any string or bytes literal contains `needle`."""
    lines: list[int] = []
    for node in ast.walk(ast.parse(source)):
        if not isinstance(node, ast.Constant):
            continue
        if (isinstance(node.value, str) and needle in node.value) or (
            isinstance(node.value, bytes)
            and needle in node.value.decode("utf-8", "ignore")
        ):
            lines.append(node.lineno)
    return sorted(lines)


def hardcoded_secret_comparisons(source: str) -> list[int]:
    """Line numbers where integer literal `32` appears in a comparison."""
    lines: list[int] = []
    for node in ast.walk(ast.parse(source)):
        if not isinstance(node, ast.Compare):
            continue
        operands = [node.left, *node.comparators]
        if any(
            isinstance(op, ast.Constant)
            and type(op.value) is int
            and op.value == 32
            for op in operands
        ):
            lines.append(node.lineno)
    return sorted(lines)


def hmac_key_from_secret_calls(source: str) -> list[int]:
    """Line numbers where `hmac.new(...)` takes `secret` (or `secret.encode(...)`)."""
    lines: list[int] = []
    for node in ast.walk(ast.parse(source)):
        if not (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "new"
            and isinstance(node.func.value, ast.Name)
            and node.func.value.id == "hmac"
            and node.args
        ):
            continue
        first = node.args[0]
        if any(
            isinstance(inner, ast.Name) and inner.id == "secret"
            for inner in ast.walk(first)
        ):
            lines.append(node.lineno)
    return sorted(lines)


def secret_length_or_settings_error(source: str) -> list[int]:
    """Line numbers of `len(secret...)` or `AdminSettingsError(...)` calls."""
    lines: list[int] = []
    for node in ast.walk(ast.parse(source)):
        if not isinstance(node, ast.Call):
            continue
        if (
            isinstance(node.func, ast.Name)
            and node.func.id == "AdminSettingsError"
        ) or (
            isinstance(node.func, ast.Name)
            and node.func.id == "len"
            and node.args
            and any(
                isinstance(inner, ast.Name) and "secret" in inner.id.lower()
                for inner in ast.walk(node.args[0])
            )
        ):
            lines.append(node.lineno)
    return sorted(lines)


def imported_modules(source: str) -> list[tuple[str, int]]:
    """`(module, line)` for every import in `source`."""
    found: list[tuple[str, int]] = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            found.extend((alias.name, node.lineno) for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            base = node.module or ""
            if node.level:
                base = "." * node.level + base
            found.append((base, node.lineno))
    return sorted(found, key=lambda item: (item[1], item[0]))


def imported_names_from(source: str, module: str) -> set[str]:
    """Names imported from `module` (via `from <module> import ...`)."""
    names: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.ImportFrom) and node.module == module:
            names.update(alias.name for alias in node.names)
    return names


def method_calls(source: str, attr: str) -> list[int]:
    """Line numbers where `.attr(...)` is called."""
    return sorted(
        node.lineno
        for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == attr
    )


def test_min_secret_is_defined_only_in_auth_secrets() -> None:
    found = [
        name
        for name, path in _beanie_files()
        if min_secret_definitions(path.read_text(encoding="utf-8"))
    ]
    assert found == ["beanie/auth/_secrets.py"]


def test_secrets_domain_prefix_lives_only_in_auth_secrets() -> None:
    found = [
        f"{name}:{line}"
        for name, path in _beanie_files()
        for line in string_constants_matching(
            path.read_text(encoding="utf-8"), "beanie.auth.secrets:"
        )
    ]
    assert [entry.partition(":")[0] for entry in found] == [
        "beanie/auth/_secrets.py"
    ]


def test_admin_reuses_auth_secrets_and_min_secret() -> None:
    sessions_src = (
        ROOT / "beanie" / "platform" / "admin" / "_sessions.py"
    ).read_text(encoding="utf-8")
    embedded_src = (
        ROOT / "beanie" / "platform" / "admin" / "embedded.py"
    ).read_text(encoding="utf-8")
    assert "MIN_SECRET" in imported_names_from(
        sessions_src, "beanie.auth._secrets"
    )
    auth_imports = imported_names_from(
        sessions_src, "beanie.auth"
    ) | imported_names_from(sessions_src, "beanie.auth._secrets")
    assert "Secrets" in auth_imports
    assert method_calls(sessions_src, "derive") != []

    for rel, src in (
        ("beanie/platform/admin/_sessions.py", sessions_src),
        ("beanie/platform/admin/embedded.py", embedded_src),
    ):
        assert derive_definitions(src) == [], rel
        assert hardcoded_secret_comparisons(src) == [], rel
        assert hmac_key_from_secret_calls(src) == [], rel


def test_admin_uses_no_legacy_beanie_admin_prefix() -> None:
    found = [
        f"{name}:{line}"
        for name, path in _beanie_files()
        if name.startswith("beanie/platform/admin/")
        for line in string_constants_matching(
            path.read_text(encoding="utf-8"), "beanie-admin:"
        )
    ]
    assert found == []


def test_embedded_does_not_duplicate_short_secret_validation() -> None:
    embedded_src = (
        ROOT / "beanie" / "platform" / "admin" / "embedded.py"
    ).read_text(encoding="utf-8")
    assert secret_length_or_settings_error(embedded_src) == []


def test_auth_secrets_does_not_import_admin_or_upper_layers() -> None:
    forbidden = (
        "beanie.platform.admin",
        "beanie.platform.access",
        "beanie.platform.mcp",
        "beanie.web",
        "beanie.fastapi",
        "pymongo",
        "starlette",
        "fastapi",
    )
    source = (ROOT / "beanie" / "auth" / "_secrets.py").read_text(
        encoding="utf-8"
    )
    bad = [
        f"{line}:{module}"
        for module, line in imported_modules(source)
        if any(
            module == name or module.startswith(name + ".")
            for name in forbidden
        )
    ]
    assert bad == []


def test_secret_scanner_detects_every_duplicate_form() -> None:
    assert min_secret_definitions("MIN_SECRET = 32\n") == [1]
    assert min_secret_definitions("MIN_SECRET: int = 32\n") == [1]
    assert min_secret_definitions("OTHER = MIN_SECRET\n") == []

    assert derive_definitions("def derive(secret, label): return b''\n") == [1]
    assert derive_definitions("def _derive_key(secret): return b''\n") == [1]
    assert derive_definitions("def other(secret): return secret\n") == []

    assert string_constants_matching(
        'x = f"beanie-admin:{label}"\n', "beanie-admin:"
    ) == [1]
    assert string_constants_matching(
        'x = b"beanie.auth.secrets:" + label\n', "beanie.auth.secrets:"
    ) == [1]

    assert hardcoded_secret_comparisons(
        "if len(secret) < 32:\n    pass\n"
    ) == [1]
    assert (
        hardcoded_secret_comparisons(
            "if len(secret) < MIN_SECRET:\n    pass\n"
        )
        == []
    )

    assert hmac_key_from_secret_calls(
        "hmac.new(secret.encode(), b'x', hashlib.sha256)\n"
    ) == [1]
    assert (
        hmac_key_from_secret_calls("hmac.new(key, b'x', hashlib.sha256)\n")
        == []
    )

    assert secret_length_or_settings_error(
        'msg = "secret needs at least 32"\nraise AdminSettingsError(msg)\n'
    ) == [2]
    assert secret_length_or_settings_error(
        "if len(secret.encode()) < MIN_SECRET:\n    pass\n"
    ) == [1]
    assert secret_length_or_settings_error("x = len(headers)\n") == []

    assert imported_modules("from beanie.platform.admin import x\n") == [
        ("beanie.platform.admin", 1)
    ]
    assert imported_modules("import pymongo\n") == [("pymongo", 1)]
    assert imported_names_from(
        "from beanie.auth._secrets import MIN_SECRET, Secrets\n",
        "beanie.auth._secrets",
    ) == {"MIN_SECRET", "Secrets"}
    assert method_calls("secret.derive('admin.csrf')\n", "derive") == [1]
