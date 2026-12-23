"""Scenario test for Cross-Surface Parity across Admin, MCP, Assistant, and Notebooks (NB-53)."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from beanie._modes import Mode, NotebookMode, RunMode
from beanie._rights import Right
from beanie._rights_patterns import Name
from beanie.exceptions import NotebookError
from beanie.notebook._container.fake import FakeExecutor
from beanie.notebook._container.limits import DEFAULTS
from beanie.notebook._container.runner import Runner
from beanie.notebook._container.sessions import RunnerConfig
from beanie.notebook._guard import Guard, RightsProfile
from beanie.platform.access._role import AccessRole, Collections
from beanie.platform.admin import AdminConfig
from beanie.platform.admin._notebook_container import NotebookGateway
from tests.support.admin import (
    SERVER_SECRET,
    csrf_from_html,
    open_admin_client,
)
from tests.support.database import init_on
from tests.support.mcp import LocalAssistant, assert_refused
from tests.support.notebook_runner import RecordingJournal, serve_runner_http
from tests.support.servers import LOCALHOST, closed_port

pytestmark = pytest.mark.scenario

IMAGE = "registry.example/beanie-notebook@sha256:" + "f" * 64
RUNNER_TOKEN = "r" * 40
GATEWAY_TOKEN = "g" * 40


class Pet(Document):
    name: str
    species: str

    class Settings:
        name = "pets"


async def test_service_notebooks_collection_hidden_and_pet_revocation_consistent_across_surfaces(
    scratch_db: AsyncDatabase[Any],
) -> None:
    """NB-53: _beanie_admin_notebooks is hidden across Admin/MCP/Notebook; pets revocation hides outputs."""
    await init_on(scratch_db, Pet)
    await Pet(name="Milo", species="cat").insert()

    engine = FakeExecutor(kernel=True)
    gateway = NotebookGateway(
        SimpleNamespace(journal=RecordingJournal()), GATEWAY_TOKEN
    )
    runner = Runner(
        engine,
        RunnerConfig(
            runner_id="r-nb53",
            images={"own": IMAGE},
            defaults=DEFAULTS,
            caps=DEFAULTS,
            relay_directory="/run/beanie/relay",
            lease_seconds=30.0,
        ),
        gateway,
    )
    try:
        async with serve_runner_http(runner, RUNNER_TOKEN) as runner_url:
            cfg = AdminConfig(
                run=RunMode.SERVER,
                secret=SERVER_SECRET,
                notebook=NotebookMode.CONTAINER,
                notebook_image="own",
                notebook_runner=runner_url,
                notebook_runner_token=RUNNER_TOKEN,
                notebook_gateway_token=GATEWAY_TOKEN,
                notebook_gateway=f"{LOCALHOST}:{closed_port()}",
            )
            async with open_admin_client(
                scratch_db,
                config=cfg,
                signed_in=False,
                base_url="https://testserver",
                models=[Pet],
            ) as client:
                accounts = await client.app.state.admin.accounts()
                pets_role = AccessRole(
                    name="pets_analyst",
                    mode=Mode.READ_ONLY,
                    collections=Collections.SELECTED,
                    select=(Name("pets"),),
                    rights={Right.READ, Right.NOTEBOOK},
                    notebook_login="analysts",
                )
                no_pets_role = AccessRole(
                    name="no_pets_analyst",
                    mode=Mode.READ_ONLY,
                    collections=Collections.SELECTED,
                    select=(Name("other_items"),),
                    rights={Right.READ, Right.NOTEBOOK},
                    notebook_login="analysts",
                )
                await accounts.create_role(pets_role)
                await accounts.create_role(no_pets_role)
                ana = await accounts.create_user(
                    "ana", roles=[pets_role.name], password="Passw0rd!1234"
                )

                # Sign in as ana and save a notebook into _beanie_admin_notebooks
                login_page = await client.get("/login")
                resp = await client.post(
                    "/login",
                    data={"username": "ana", "password": "Passw0rd!1234"},
                    headers={"X-CSRF-Token": csrf_from_html(login_page.text)},
                )
                assert resp.status_code == 303
                home = await client.get("/")
                headers = {"X-CSRF-Token": csrf_from_html(home.text)}
                created = await client.post(
                    "/notebook",
                    data={
                        "title": "Pets Report",
                        "code": "await Pet.find().to_list()",
                    },
                    headers=headers,
                )
                assert created.status_code == 303
                nb_id = created.headers["location"].rsplit("/", 1)[-1]

                # 1. _beanie_admin_notebooks is refused in Admin UI
                admin_service_resp = await client.get(
                    "/c/_beanie_admin_notebooks"
                )
                assert admin_service_resp.status_code in (403, 404)

                # 2. _beanie_admin_notebooks is invisible/refused in MCP even with Collections.ALL
                mcp_all = LocalAssistant(
                    scratch_db, "*:read,query", models=[Pet]
                )
                described = await mcp_all.call("describe", {})
                assert "_beanie_admin_notebooks" not in str(described)
                assert_refused(
                    await mcp_all.call(
                        "query",
                        {
                            "collection": "_beanie_admin_notebooks",
                            "filter": {},
                        },
                    )
                )

                # 3. _beanie_admin_notebooks is refused by fenced notebook Guard
                guard = Guard(
                    RightsProfile(
                        held={"pets": frozenset({Right.READ})},
                        sensitive={"pets": False},
                    )
                )
                with pytest.raises(NotebookError) as guard_err:
                    guard.check("_beanie_admin_notebooks")
                assert guard_err.value.beanie_code == "guard"
                assert guard_err.value.beanie_hint

                # 4. Revoke READ on pets -> MCP query("pets") denied AND stored notebook output hidden
                mcp_revoked = LocalAssistant(
                    scratch_db, no_pets_role, models=[Pet]
                )
                assert_refused(
                    await mcp_revoked.call(
                        "query", {"collection": "pets", "filter": {}}
                    ),
                )

                # Save a cell output with reads=["pets"] into ana's stored notebook, then revoke pets role
                stored = await client.app.state.admin.notebooks._store.load(
                    str(ana.id), nb_id
                )
                assert stored is not None
                stored.ipynb["cells"][0]["outputs"] = [
                    {
                        "output_type": "execute_result",
                        "execution_count": 1,
                        "data": {"text/plain": ["Milo"]},
                        "metadata": {},
                    }
                ]
                stored.ipynb["cells"][0]["metadata"]["beanie"] = {
                    "reads": ["pets"]
                }
                await client.app.state.admin.notebooks._store.save(
                    str(ana.id),
                    nb_id,
                    stored.title,
                    stored.ipynb,
                    revision=stored.revision,
                )
                await accounts.set_roles("ana", [no_pets_role.name])

                # Fresh panel instance reloads the stored notebook from MongoDB with ana's updated role
                async with open_admin_client(
                    scratch_db,
                    config=AdminConfig(
                        run=RunMode.SERVER,
                        secret=SERVER_SECRET,
                        notebook=NotebookMode.CONTAINER,
                        notebook_image="own",
                        notebook_runner=runner_url,
                        notebook_runner_token=RUNNER_TOKEN,
                        notebook_gateway_token=GATEWAY_TOKEN,
                        notebook_gateway=f"{LOCALHOST}:{closed_port()}",
                    ),
                    signed_in=False,
                    base_url="https://testserver",
                    models=[Pet],
                ) as client2:
                    lp2 = await client2.get("/login")
                    r2 = await client2.post(
                        "/login",
                        data={"username": "ana", "password": "Passw0rd!1234"},
                        headers={"X-CSRF-Token": csrf_from_html(lp2.text)},
                    )
                    assert r2.status_code == 303
                    reloaded = await client2.get(f"/notebook/{nb_id}")
                    assert reloaded.status_code == 200
                    assert "Milo" not in reloaded.text
                    assert (
                        "your role cannot read pets any more" in reloaded.text
                    )
    finally:
        await runner.close()
