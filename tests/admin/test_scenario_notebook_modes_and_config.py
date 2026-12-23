"""Scenario tests for notebook run-mode defaults, image/version checks, embedded revocation, and config."""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import socket
from pathlib import Path
from typing import Any

import click
import pytest
from click.testing import CliRunner
from pydantic import ValidationError
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from beanie._modes import Mode, NotebookMode, RunMode
from beanie._rights import Right
from beanie._rights_patterns import Name
from beanie.auth import ADMINISTRATOR
from beanie.exceptions import AdminSettingsError, ContainerError
from beanie.executors._admin_server import CONFIG_SPEC, admin_command
from beanie.executors._config import config_value, read_config
from beanie.executors._notebook_runner import read_login_file
from beanie.executors.cli import cli
from beanie.notebook import NotebookLimits
from beanie.notebook._container.bridge import Bridge
from beanie.notebook._container.executor import Channel
from beanie.notebook._container.fake import FakeExecutor
from beanie.notebook._container.limits import DEFAULTS
from beanie.notebook._container.login import parse_login
from beanie.notebook._container.runner import NamedLogin, Runner
from beanie.notebook._container.sessions import RunnerConfig
from beanie.notebook._guard import RightsProfile
from beanie.notebook._kernel import protocol, worker
from beanie.platform.access import Principal
from beanie.platform.access._role import AccessRole, Collections
from beanie.platform.admin import AdminConfig, create_admin_app
from beanie.platform.admin._notebook_container import NotebookGateway
from beanie.platform.introspection._description import describe_models
from tests.support.admin import (
    EMBEDDED_SECRET,
    EMBEDDED_TOKEN,
    SERVER_SECRET,
    csrf_from_html,
    open_admin_client,
    open_embedded_client,
    write_admin_config,
)
from tests.support.database import dsn_with_database, init_on
from tests.support.notebook_runner import (
    RecordingJournal,
    fine_login,
    remove_sys_path,
    serve_runner_http,
    with_sys_path,
    write_importable_module,
)
from tests.support.servers import closed_url

pytestmark = pytest.mark.scenario

IMAGE = "registry.example/beanie-notebook@sha256:" + "a" * 64
RUNNER_TOKEN = "r" * 40
GATEWAY_TOKEN = "g" * 40


class Order(Document):
    item: str
    amount: int = 10

    class Settings:
        name = "orders"


class Payment(Document):
    reference: str
    cents: int = 100

    class Settings:
        name = "payments"


async def test_server_and_embedded_modes_default_notebook_off(
    scratch_db: AsyncDatabase[Any],
) -> None:
    """NB-65: RunMode.SERVER and RunMode.EMBEDDED with default notebook=None omit nav link and return 403."""
    await init_on(scratch_db, Order)

    # 1. RunMode.SERVER default (notebook=None)
    server_cfg = AdminConfig(
        run=RunMode.SERVER,
        secret=SERVER_SECRET,
    )
    async with open_admin_client(
        scratch_db,
        config=server_cfg,
        signed_in=False,
        base_url="https://testserver",
        models=[Order],
    ) as client:
        accounts = await client.app.state.admin.accounts()
        await accounts.create_user(
            "admin-user", roles=[ADMINISTRATOR.name], password="Passw0rd!1234"
        )
        login_page = await client.get("/login")
        csrf = csrf_from_html(login_page.text)
        signed = await client.post(
            "/login",
            data={"username": "admin-user", "password": "Passw0rd!1234"},
            headers={"X-CSRF-Token": csrf},
        )
        assert signed.status_code == 303
        home = await client.get("/")
        assert home.status_code == 200
        assert "/notebook" not in home.text
        headers = {"X-CSRF-Token": csrf_from_html(home.text)}

        nb_get = await client.get("/notebook")
        assert nb_get.status_code == 403
        assert "notebook" in nb_get.text.lower()

        nb_post = await client.post(
            "/notebook", data={"title": "Test"}, headers=headers
        )
        assert nb_post.status_code == 403

    # 2. RunMode.EMBEDDED default (notebook=None)
    embedded_cfg = AdminConfig(
        run=RunMode.EMBEDDED,
        secret=EMBEDDED_SECRET,
    )
    person = Principal(
        name="analyst",
        user_id="analyst",
        roles=(
            AccessRole(
                name="analyst",
                mode=Mode.READ_ONLY,
                collections=Collections.ALL,
                rights={Right.READ, Right.NOTEBOOK},
                notebook_login="analysts",
            ),
        ),
    )
    async with open_embedded_client(
        scratch_db,
        config=embedded_cfg,
        person=person,
        models=[Order],
    ) as client:
        home = await client.get("/")
        assert home.status_code == 200
        assert "/notebook" not in home.text

        nb_get = await client.get("/notebook")
        assert nb_get.status_code == 403
        assert "notebook" in nb_get.text.lower()

        nb_post = await client.post(
            "/notebook", data={"title": "Test"}, headers=EMBEDDED_TOKEN
        )
        assert nb_post.status_code == 403


async def test_container_image_model_drift_and_beanie_version_handshake(
    scratch_db: AsyncDatabase[Any],
    tmp_path: Path,
    monkeypatch: Any,
) -> None:
    """NB-30: Default image refuses registered models; drifted models emit SESSION_ERROR; Bridge refuses old version."""
    await init_on(scratch_db, Order)

    # 1. Default image (None and "default") fails fast with AdminSettingsError when models are registered
    for image in (None, "default"):
        extra = {} if image is None else {"notebook_image": image}
        cfg = AdminConfig(
            run=RunMode.SERVER,
            secret=SERVER_SECRET,
            notebook=NotebookMode.CONTAINER,
            notebook_runner=closed_url(),
            notebook_runner_token=RUNNER_TOKEN,
            notebook_gateway_token=GATEWAY_TOKEN,
            **extra,
        )
        with pytest.raises(AdminSettingsError) as caught:
            create_admin_app(cfg, database=scratch_db, models=[Order])
        assert "this image has no app models" in str(caught.value)
        assert "build your own image" in str(caught.value)
        assert caught.value.beanie_hint

    # 2. Custom image name succeeds at app creation
    own_cfg = AdminConfig(
        run=RunMode.SERVER,
        secret=SERVER_SECRET,
        notebook=NotebookMode.CONTAINER,
        notebook_image="own",
        notebook_runner=closed_url(),
        notebook_runner_token=RUNNER_TOKEN,
        notebook_gateway_token=GATEWAY_TOKEN,
    )
    app = create_admin_app(own_cfg, database=scratch_db, models=[Order])
    assert app is not None

    # 3. Drifted models in container worker emit SESSION_ERROR listing differences + rebuild hint
    module_name = "nb_scenario_drift_order"
    write_importable_module(
        tmp_path,
        module_name,
        "from beanie import Document\n\n"
        "class Order(Document):\n"
        "    item: str\n"
        "    extra_field: int = 0\n\n"
        "    class Settings:\n"
        '        name = "orders"\n',
    )
    added = with_sys_path(tmp_path)
    monkeypatch.setenv("BEANIE_NOTEBOOK_MODELS", module_name)
    parent, child = socket.socketpair()
    parent.settimeout(10.0)
    task = asyncio.create_task(worker.serve(child))
    reader = parent.makefile("rb")
    try:
        ready = protocol.decode(await asyncio.to_thread(reader.readline))
        assert ready.method == protocol.Method.READY

        # Send panel's Order description (missing extra_field) -> worker detects drift!
        panel_models_json = json.dumps(describe_models([Order]).data)
        rights = RightsProfile(
            held={"orders": frozenset({Right.READ})},
            sensitive={"orders": False},
        )
        parent.sendall(
            protocol.encode(
                protocol.notification(
                    protocol.Method.SESSION_RIGHTS,
                    {"rights": rights.model_dump_json()},
                )
            )
        )
        parent.sendall(
            protocol.encode(
                protocol.notification(
                    protocol.Method.SESSION_MODELS,
                    {"models": panel_models_json},
                )
            )
        )
        parent.sendall(
            protocol.encode(
                protocol.notification(
                    protocol.Method.SESSION_LOGIN,
                    {"uri": dsn_with_database(scratch_db.name)},
                )
            )
        )

        err_msg = protocol.decode(await asyncio.to_thread(reader.readline))
        assert err_msg.method == protocol.Method.SESSION_ERROR
        err_text = err_msg.params["text"]
        assert "Order" in err_text
        assert "rebuild" in err_text.lower() or "image" in err_text.lower()
    finally:
        reader.close()
        parent.close()
        child.close()
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task
        remove_sys_path(added, [module_name])

    # 4. Mismatched beanie.__version__ in `ready` handshake is refused by Bridge
    class _OldVersionChannel(Channel):
        def __init__(self) -> None:
            self._lines = [
                protocol.encode(
                    protocol.notification(
                        protocol.Method.READY,
                        {"version": "0.0.1-ancient", "python": "3.14"},
                    )
                ).rstrip(b"\n")
            ]

        async def read_line(self) -> bytes | None:
            await asyncio.sleep(0)
            return self._lines.pop(0) if self._lines else None

        async def write_line(self, line: bytes) -> None:
            await asyncio.sleep(0)

        async def close(self) -> None:
            await asyncio.sleep(0)

    async def _noop_stop(_reason: str) -> None:
        await asyncio.sleep(0)

    bridge = Bridge(_OldVersionChannel(), on_stop=_noop_stop)
    with pytest.raises(ContainerError) as ver_err:
        await bridge.start(timeout=5.0)
    assert "Beanie version" in str(ver_err.value)
    assert "0.0.1-ancient" in ver_err.value.beanie_hint


async def test_embedded_container_notebook_fences_collections_and_stops_on_right_drop(
    scratch_db: AsyncDatabase[Any],
) -> None:
    """NB-31: Embedded container notebook respects host Principal rights and stops container when right drops."""
    await init_on(scratch_db, Order, Payment)
    await Order(item="Desk", amount=200).insert()
    await Payment(reference="pay-alpha", cents=5000).insert()

    engine = FakeExecutor(kernel=True)
    journal = RecordingJournal()
    from types import SimpleNamespace

    class _RelayStub:
        async def open(
            self, session_id: str, person: str, *, uid: int | None = None
        ) -> str:
            return f"/run/beanie/relay/{session_id}.sock"

        async def close(self, session_id: str) -> None:
            await asyncio.sleep(0)

        async def close_all(self) -> None:
            await asyncio.sleep(0)

    from urllib.parse import urlsplit, urlunsplit

    parts = urlsplit(dsn_with_database(scratch_db.name))
    auth_uri = urlunsplit(
        parts._replace(netloc=f"reader:secret@{parts.netloc}")
    )

    gateway = NotebookGateway(SimpleNamespace(journal=journal), GATEWAY_TOKEN)
    runner = Runner(
        engine,
        RunnerConfig(
            runner_id="emb-runner",
            images={"own": IMAGE},
            defaults=DEFAULTS,
            caps=DEFAULTS,
            relay_directory="/run/beanie/relay",
            lease_seconds=30.0,
        ),
        gateway,
        login_check=fine_login,
        logins={
            "orders_ro": NamedLogin(
                uri=auth_uri,
                login=parse_login(auth_uri),
                relay=_RelayStub(),
            )
        },
    )

    has_notebook_right = True

    def host_auth(_request: Any) -> Principal:
        rights = (
            {Right.READ, Right.NOTEBOOK}
            if has_notebook_right
            else {Right.READ}
        )
        role = AccessRole(
            name="orders_analyst",
            mode=Mode.READ_ONLY,
            collections=Collections.SELECTED,
            select=(Name("orders"),),
            rights=rights,
            notebook_login="orders_ro" if has_notebook_right else None,
        )
        return Principal(name="dana", user_id="dana", roles=(role,))

    try:
        async with serve_runner_http(runner, RUNNER_TOKEN) as runner_url:
            cfg = AdminConfig(
                run=RunMode.EMBEDDED,
                secret=EMBEDDED_SECRET,
                notebook=NotebookMode.CONTAINER,
                notebook_image="own",
                notebook_runner=runner_url,
                notebook_runner_token=RUNNER_TOKEN,
                notebook_gateway_token=GATEWAY_TOKEN,
            )
            async with open_embedded_client(
                scratch_db,
                config=cfg,
                auth=host_auth,
                models=[Order, Payment],
            ) as client:
                # 1. Host grants Right.NOTEBOOK -> /notebook creates book and opens
                landing = await client.get("/notebook")
                assert landing.status_code == 303
                book_url = landing.headers["location"]
                book_id = book_url.rsplit("/", 1)[-1]

                page = await client.get(book_url)
                assert page.status_code == 200

                # Start a cell run so the container session is live on the runner
                run_reply = await client.post(
                    f"/notebook/{book_id}/cells/c1/run",
                    data={"code": "1 + 1"},
                    headers=EMBEDDED_TOKEN,
                )
                assert run_reply.status_code == 200
                assert len(runner.sessions_of("dana")) >= 1

                # Verify SESSION_RIGHTS delivered to the container kernel fences to orders and excludes payments
                assert len(engine.kernels) == 1
                kernel = next(iter(engine.kernels.values()))
                rights_msgs = [
                    msg
                    for msg in kernel.seen
                    if msg.method == protocol.Method.SESSION_RIGHTS
                ]
                assert len(rights_msgs) == 1
                profile = RightsProfile.model_validate_json(
                    rights_msgs[0].params["rights"]
                )
                assert "orders" in profile.held
                assert Right.READ in profile.held["orders"]
                assert "payments" not in profile.held

                # 2. Host drops Right.NOTEBOOK -> /notebook returns 403 and check_owners revokes container
                has_notebook_right = False
                denied = await client.get(book_url)
                assert denied.status_code == 403

                await client.app.state.admin.notebooks.check_owners()
                assert runner.sessions_of("dana") == []
    finally:
        await runner.close()


def test_config_precedence_limits_validation_toml_uri_refusal_and_login_file_mode(
    tmp_path: Path,
) -> None:
    """NB-32: TOML/Python/CLI config validation, limits bounds, plaintext notebook_uri refusal, login-file mode."""
    # 1. Valid custom [admin.notebook_limits] in TOML parses cleanly
    valid_toml = write_admin_config(
        tmp_path,
        "[admin]\n"
        'notebook = "local"\n'
        "\n"
        "[admin.notebook_limits]\n"
        "max_cells = 42\n"
        "max_rows = 25\n",
        name="valid.toml",
    )
    ctx = click.Context(admin_command)
    read_config(ctx, valid_toml, CONFIG_SPEC)
    assert config_value(ctx, "max_cells") == 42
    assert config_value(ctx, "max_rows") == 25
    parsed_limits = NotebookLimits(
        max_cells=config_value(ctx, "max_cells"),
        max_rows=config_value(ctx, "max_rows"),
    )
    assert parsed_limits.max_cells == 42
    assert parsed_limits.max_rows == 25

    # 2. Out-of-range limits (0, max_cells=501, unknown key) fail fast via Pydantic ValidationError
    with pytest.raises(ValidationError):
        NotebookLimits(max_cells=0)
    with pytest.raises(ValidationError):
        NotebookLimits(max_cells=501)
    with pytest.raises(ValidationError):
        NotebookLimits.model_validate({"unknown_limit_key": 10})

    # 3. Plaintext notebook_uri in TOML is refused by AdminSettings / CLI config check
    bad_uri_toml = write_admin_config(
        tmp_path,
        '[admin]\nnotebook_uri = "not-allowed-in-toml"\n',
        name="bad_uri.toml",
    )
    runner_cli = CliRunner()
    res = runner_cli.invoke(cli, ["admin", "--config", bad_uri_toml])
    assert res.exit_code != 0
    assert "notebook_uri" in res.output

    # 4. notebook-runner --login-file refuses world-readable 0644 and accepts 0600
    secret_file = tmp_path / "login.txt"
    secret_file.write_text("secret-login-placeholder\n", encoding="utf-8")

    os.chmod(secret_file, 0o644)
    with pytest.raises((ContainerError, click.ClickException)) as mode_err:
        read_login_file(str(secret_file))
    assert "chmod 600" in str(mode_err.value)

    os.chmod(secret_file, 0o600)
    assert read_login_file(str(secret_file)) == "secret-login-placeholder"
