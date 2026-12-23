"""BEANI-1929 (decision 109 A of Roman), the Auth modules: each module of
`beanie.auth` that needs a library of an extra says, when the library is
missing, `MissingDependencyError` that names the extra to install, not a raw
`ModuleNotFoundError` and not a text of its own."""

import json
from pathlib import Path

import pytest

from tests.ci.optional_imports import BLOCKED, ROOT
from tests.support.process import IMPORT_BLOCKER, run_python

# module -> the extra its message names
MODULES = {
    "beanie.auth._jwt_keys": "auth-jwt",
    "beanie.auth.external": "auth-jwt",
    "beanie.auth.fastapi": "auth-fastapi",
    "beanie.auth.keys": "auth-jwt",
    "beanie.auth.oauth": "auth-oauth",
}

RUN = (
    """
import importlib, importlib.abc, json, os, sys
BLOCKED = set(json.loads(os.environ["BLOCKED_LIBRARIES"]))
"""
    + IMPORT_BLOCKER
    + """
try:
    importlib.import_module(os.environ["MODULE"])
except BaseException as error:
    print(json.dumps([type(error).__name__, str(error)]))
else:
    print(json.dumps(["OK", ""]))
"""
)


@pytest.mark.parametrize("module, extra", sorted(MODULES.items()))
def test_a_module_of_auth_names_the_extra_when_its_library_is_missing(
    module: str, extra: str
):
    done = run_python(
        RUN,
        cwd=ROOT,
        env={
            "PYTHONPATH": str(ROOT),
            "PATH": "/usr/bin",
            "BLOCKED_LIBRARIES": json.dumps(BLOCKED),
            "MODULE": module,
        },
        isolated=False,
        timeout=120,
    )
    assert done.returncode == 0, done.stderr[-2000:]
    kind, text = json.loads(done.stdout.strip().splitlines()[-1])
    assert kind == "MissingDependencyError", (kind, text)
    assert f"pip install 'beanie[{extra}]'" in text


def test_mfa_imports_from_beanie_auth_without_cryptography_and_fails_on_use():
    script = (
        """
import importlib.abc, json, os, sys
BLOCKED = set(json.loads(os.environ["BLOCKED_LIBRARIES"]))
"""
        + IMPORT_BLOCKER
        + """
from beanie.auth import Auth, Factor, MFA, MFARealm, RecoveryCode, Secrets, User

class Account(User):
    pass

auth = Auth(user_model=Account, secrets=Secrets(current="k" * 32), mfa=MFARealm.required())
try:
    MFA(auth, issuer="Acme")
except BaseException as error:
    print(json.dumps([type(error).__name__, str(error)]))
else:
    print(json.dumps(["OK", ""]))
"""
    )
    done = run_python(
        script,
        cwd=ROOT,
        env={
            "PYTHONPATH": str(ROOT),
            "PATH": "/usr/bin",
            "BLOCKED_LIBRARIES": json.dumps(BLOCKED),
        },
        isolated=False,
        timeout=120,
    )
    assert done.returncode == 0, done.stderr[-2000:]
    kind, text = json.loads(done.stdout.strip().splitlines()[-1])
    assert kind == "MissingDependencyError", (kind, text)
    assert "pip install 'beanie[auth-jwt]'" in text


def test_the_list_of_exceptions_holds_nothing_of_auth():
    lists = json.loads(
        Path(__file__).with_name("optional_import_exceptions.json").read_text()
    )
    assert lists["raw"] == []
    assert lists["own_guard"] == []
