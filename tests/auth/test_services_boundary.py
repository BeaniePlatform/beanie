"""Private _services boundary, Auth-without-access isolation, and test clock import-time guard."""

import ast
import importlib
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

import beanie
import beanie.auth
from beanie.auth import Auth, Identifier, Identifiers, MFARealm, Token, User
from beanie.exceptions import AuthSetupError
from tests.support.database import init
from tests.support.process import IMPORT_BLOCKER, REPOSITORY

pytestmark = pytest.mark.contract

SOURCE = Path(beanie.__file__).parent
CORE = SOURCE / "auth" / "_core"
AUTH_TESTS = Path(__file__).parent
AUTH_NAMES = {"auth", "_auth"}
START = datetime(2090, 1, 1, 12, 0, tzinfo=UTC)

IMPORT_WITHOUT_ACCESS = (
    "BLOCKED = {'beanie.platform.access'}\n"
    + IMPORT_BLOCKER
    + """
import beanie.auth
import beanie.auth._core._social
import beanie.auth._mfa
import beanie.auth.oauth
import beanie.auth.fastapi
import beanie.auth.starlette
assert not [m for m in sys.modules if m.startswith("beanie.platform.access")], "leaked"
print("ok")
"""
)


class Member(User):
    class Settings:
        name = "services_boundary_members"


class MemberIdentifier(Identifier):
    class Settings:
        name = "services_boundary_identifiers"
        indexes = Identifier.Settings.indexes


class MemberToken(Token):
    class Settings:
        name = "services_boundary_tokens"
        indexes = Token.Settings.indexes


def services() -> Any:
    return importlib.import_module("beanie.auth._core._services")


def make_auth(**extra: Any) -> Auth[Member]:
    extra.setdefault("mfa", MFARealm.disabled())
    return Auth(
        user_model=Member,
        identifier_model=MemberIdentifier,
        token_model=MemberToken,
        identifiers=[Identifiers.email()],
        clock=lambda: START,
        **extra,
    )


def private_reaches() -> list[tuple[str, int, str]]:
    found: list[tuple[str, int, str]] = []
    for path in sorted(SOURCE.rglob("*.py")):
        if CORE in path.parents:
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Attribute):
                continue
            name = node.attr
            if not name.startswith("_") or name.startswith("__"):
                continue
            holder = node.value
            held = (
                holder.id
                if isinstance(holder, ast.Name)
                else holder.attr
                if isinstance(holder, ast.Attribute)
                else None
            )
            if held in AUTH_NAMES:
                found.append(
                    (str(path.relative_to(SOURCE)), node.lineno, name)
                )
    return found


def wall_clock_at_module_level(path: Path) -> list[int]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    found: list[int] = []
    for node in tree.body:
        if not isinstance(node, ast.Assign | ast.AnnAssign):
            continue
        for part in ast.walk(node):
            if (
                isinstance(part, ast.Call)
                and isinstance(part.func, ast.Attribute)
                and part.func.attr in {"now", "utcnow", "today"}
            ) or (
                isinstance(part, ast.Call)
                and isinstance(part.func, ast.Attribute)
                and part.func.attr == "time"
                and isinstance(part.func.value, ast.Name)
                and part.func.value.id == "time"
            ):
                found.append(node.lineno)
    return found


def test_private_services_module_is_plain_functions_and_adds_no_public_names() -> (
    None
):
    module = services()
    assert not hasattr(beanie.auth, "_services")
    for name in ("refresh_roles", "revoke_where", "second_factor", "prepare"):
        function = getattr(module, name)
        assert callable(function), name
        assert not isinstance(function, type), name
        assert name not in beanie.auth.__all__
        assert not hasattr(beanie.auth, name)
        assert not hasattr(Auth, name)


def test_nothing_outside_auth_core_reaches_private_attributes_of_auth() -> (
    None
):
    assert private_reaches() == []


async def test_services_functions_behave_as_expected() -> None:
    async with init(Member, MemberIdentifier, MemberToken):
        auth = make_auth()
        mod = services()
        assert mod.second_factor(auth) is None
        assert mod.prepare(auth, {"email": "Ann@Example.COM"}) == [
            ("email", "ann@example.com")
        ]
        with pytest.raises(AuthSetupError) as caught:
            mod.prepare(auth, {"phone": "1"})
        assert "email" in str(caught.value)
        assert caught.value.beanie_hint

        assert await mod.refresh_roles(auth) is None
        assert await mod.revoke_where(auth, {"family": "nobody"}) == 0

        ann = await auth.register(
            identifiers={"email": "ann@example.com"},
            password="a long enough password",
        )
        first = await auth.login(ann, policy="web")
        second = await auth.login(ann, policy="web")
        row = await auth.lookup(first.token)
        assert row is not None
        assert await mod.revoke_where(auth, {"_id": row.id}) == 1
        assert await mod.revoke_where(auth, {"_id": row.id}) == 0
        assert await auth.lookup(first.token) is None
        assert await auth.lookup(second.token) is not None


def test_beanie_auth_imports_without_beanie_access_and_shares_neutral_rights() -> (
    None
):
    done = subprocess.run(
        [sys.executable, "-I", "-c", IMPORT_WITHOUT_ACCESS],
        capture_output=True,
        text=True,
        cwd=REPOSITORY,
        env={"PYTHONPATH": str(REPOSITORY)},
        check=False,
    )
    assert done.returncode == 0, done.stderr
    assert done.stdout.strip() == "ok"

    from beanie.platform.access import _accounts

    neutral = importlib.import_module("beanie._rights")
    assert neutral.Right is _accounts.Right
    assert neutral.Right.READ in neutral.every_right()

    found: list[tuple[str, int]] = []
    for path in sorted((SOURCE / "auth").rglob("*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            names: list[str] = []
            if isinstance(node, ast.ImportFrom) and node.module:
                names = [node.module]
            elif isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            if any(
                n == "beanie.platform.access"
                or n.startswith("beanie.platform.access.")
                for n in names
            ):
                found.append((str(path.relative_to(SOURCE)), node.lineno))
    assert found == []


def test_no_auth_test_file_fixes_wall_clock_at_import_time() -> None:
    files = sorted(AUTH_TESTS.rglob("*.py"))
    assert files
    wrong = {
        str(path.relative_to(AUTH_TESTS)): lines
        for path in files
        if (lines := wall_clock_at_module_level(path))
    }
    assert not wrong, f"module-level wall clock call in tests/auth: {wrong}"
