"""Typing regression tests for update operators (BT-329) and public API
type-checker ergonomics under mypy --strict and pyright (BT-328)."""

from __future__ import annotations

import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

from tests.support.process import REPOSITORY

pytestmark = pytest.mark.feature

PYRIGHT = Path(sys.executable).with_name("pyright")


def _run_mypy_strict(tmp_path: Path, body: str) -> tuple[int, str]:
    probe = tmp_path / "probe.py"
    probe.write_text(textwrap.dedent(body))
    done = subprocess.run(
        [
            sys.executable,
            "-m",
            "mypy",
            "--strict",
            "--follow-imports=silent",
            "--no-incremental",
            "--cache-dir",
            str(tmp_path / ".mypy_cache"),
            str(probe),
        ],
        capture_output=True,
        text=True,
        cwd=REPOSITORY,
        check=False,
    )
    return done.returncode, done.stdout + done.stderr


def _run_pyright(tmp_path: Path, body: str) -> tuple[int, str]:
    probe = tmp_path / "probe.py"
    probe.write_text(textwrap.dedent(body))
    done = subprocess.run(
        [
            str(PYRIGHT),
            "--pythonpath",
            sys.executable,
            str(probe),
        ],
        capture_output=True,
        text=True,
        cwd=REPOSITORY,
        check=False,
    )
    return done.returncode, done.stdout + done.stderr


def test_update_operators_pass_mypy_strict_and_pyright(
    tmp_path: Path,
) -> None:
    code = """
    from collections.abc import Mapping
    from typing import Any

    from beanie import Document
    from beanie.fields import ref
    from beanie.odm.operators.update.array import (
        AddToSet,
        Pop,
        Pull,
        PullAll,
        Push,
    )
    from beanie.odm.operators.update.bitwise import Bit
    from beanie.odm.operators.update.general import (
        CurrentDate,
        Inc,
        Max,
        Min,
        Mul,
        Rename,
        Set,
        SetOnInsert,
        Unset,
    )


    class Item(Document):
        name: str
        qty: int = 0
        tags: list[str] = []


    def build_updates() -> list[Mapping[str, Any]]:
        ops = [
            Set({Item.name: "widget"}),
            CurrentDate({"updated_at": True}),
            Inc({Item.qty: 1}),
            Min({Item.qty: 0}),
            Max({Item.qty: 10}),
            Mul({Item.qty: 2}),
            Rename({"old": "new"}),
            SetOnInsert({Item.name: "default"}),
            Unset({"legacy": ""}),
            AddToSet({ref(Item.tags): "a"}),
            Pop({ref(Item.tags): -1}),
            Pull({ref(Item.tags): "a"}),
            Push({ref(Item.tags): "b"}),
            PullAll({ref(Item.tags): ["a", "b"]}),
            Bit({Item.qty: {"and": 10}}),
        ]
        out: list[Mapping[str, Any]] = []
        for op in ops:
            copied = op.copy()
            q: Mapping[str, Any] = copied.query
            out.append(q)
        return out
    """
    code_mypy, out_mypy = _run_mypy_strict(tmp_path, code)
    assert code_mypy == 0, out_mypy
    code_pyright, out_pyright = _run_pyright(tmp_path, code)
    assert code_pyright == 0, out_pyright


def test_task_pop_returns_self_under_mypy_and_pyright(tmp_path: Path) -> None:
    code = """
    from beanie.queue import ScheduledTask, Task


    class EmailTask(Task):
        recipient: str


    class DigestTask(ScheduledTask):
        topic: str


    async def worker() -> tuple[str | None, str | None]:
        t = await EmailTask.pop()
        r = t.recipient if t is not None else None
        st = await DigestTask.pop()
        top = st.topic if st is not None else None
        return r, top
    """
    code_mypy, out_mypy = _run_mypy_strict(tmp_path, code)
    assert code_mypy == 0, out_mypy
    code_pyright, out_pyright = _run_pyright(tmp_path, code)
    assert code_pyright == 0, out_pyright


def test_vector_search_accepts_model_field_under_mypy_and_pyright(
    tmp_path: Path,
) -> None:
    code = """
    from beanie import Document


    class Product(Document):
        name: str
        embedding: list[float]


    async def search(product: Product) -> None:
        _q1 = Product.vector_search([0.1, 0.2], path=Product.embedding, limit=5)
        _q2 = Product.vector_search([0.1, 0.2], path="embedding", limit=5)
        _q3 = Product.find().vector_search(
            [0.1, 0.2], path=Product.embedding, limit=5
        )
        _q4 = product.find_similar(path=Product.embedding, limit=5)
        _q5 = product.find_similar(path="embedding", limit=5)
    """
    code_mypy, out_mypy = _run_mypy_strict(tmp_path, code)
    assert code_mypy == 0, out_mypy
    code_pyright, out_pyright = _run_pyright(tmp_path, code)
    assert code_pyright == 0, out_pyright


def test_social_settings_authenticators_pass_mypy_and_pyright(
    tmp_path: Path,
) -> None:
    code = """
    from typing import Any

    from beanie.auth import Authenticator, ProviderIdentity, SocialSettings
    from beanie.auth.oauth import (
        OIDC,
        Auth0,
        Entra,
        GitHub,
        Google,
        GoogleWorkspace,
        Keycloak,
        Okta,
    )


    class InstanceAuthenticator:
        def __init__(self, name: str) -> None:
            self.name = name
            self.redirect = True
            self.logout = False

        async def start(self, redirect_uri: str) -> str:
            return redirect_uri

        async def identify(self, proof: Any) -> ProviderIdentity | None:
            return None


    def accept(provider: Authenticator) -> bool:
        return provider.redirect or provider.logout


    def build_settings() -> SocialSettings:
        providers: list[Authenticator] = [
            Google(client_id="c", client_secret="s"),
            GoogleWorkspace(
                client_id="c",
                client_secret="s",
                domain="example.com",
            ),
            GitHub(client_id="c", client_secret="s"),
            Entra(tenant="t", client_id="c", client_secret="s"),
            Okta(domain="example.okta.com", client_id="c", client_secret="s"),
            Auth0(domain="example.auth0.com", client_id="c", client_secret="s"),
            Keycloak(
                url="https://sso.example.com",
                realm="app",
                client_id="c",
                client_secret="s",
            ),
            OIDC(
                "idp",
                discovery_url="https://idp.example.com/.well-known/openid-configuration",
                client_id="c",
                client_secret="s",
            ),
            InstanceAuthenticator("custom"),
        ]
        for p in providers:
            accept(p)
        return SocialSettings(
            authenticators=[
                Google(client_id="c", client_secret="s"),
                GitHub(client_id="c", client_secret="s"),
                InstanceAuthenticator("custom"),
            ]
        )
    """
    code_mypy, out_mypy = _run_mypy_strict(tmp_path, code)
    assert code_mypy == 0, out_mypy
    code_pyright, out_pyright = _run_pyright(tmp_path, code)
    assert code_pyright == 0, out_pyright
