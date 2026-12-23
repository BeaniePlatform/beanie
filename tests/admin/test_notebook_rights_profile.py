"""Feature tests for notebook rights profiles and role notebook login selection."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from types import SimpleNamespace
from typing import Any

import pytest
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from beanie._modes import Mode
from beanie._rights import Right
from beanie._rights_patterns import Name
from beanie.exceptions import AdminSettingsError, NotebookError
from beanie.notebook._guard import Guard, RightsProfile
from beanie.platform.access import AccessRole, Collections, RunMode
from beanie.platform.access._accounts import Accounts
from beanie.platform.admin import AdminConfig, NotebookMode
from beanie.platform.admin._notebook_container import (
    ContainerNotebooks,
    NotebookGateway,
)
from beanie.platform.admin._notebook_rights import (
    login_name_for,
    rights_profile_for,
)
from tests.support.admin import SERVER_SECRET
from tests.support.database import init_on, server_dsn
from tests.support.notebook_runner import (
    RecordingJournal,
    RecordingRunnerClient,
)
from tests.support.servers import LOCALHOST, closed_port

pytestmark = pytest.mark.feature

PASSWORD = "correct horse battery staple"
CONFIG = AdminConfig(
    run=RunMode.SERVER,
    secret=SERVER_SECRET,
    secure_cookies=True,
    notebook=NotebookMode.CONTAINER,
    notebook_image="own",
    notebook_runner="http://runner.invalid",
    notebook_runner_token="r" * 40,
    notebook_gateway_token="g" * 40,
    notebook_gateway=f"{LOCALHOST}:{closed_port()}",
)


class Pet(Document):
    name: str
    legs: int = 4

    class Settings:
        name = "pets"


@pytest.fixture
async def state(
    make_client: Callable[..., Any], scratch_db: AsyncDatabase[Any]
) -> Any:
    await scratch_db["pets"].insert_one({"name": "rex"})
    await scratch_db["orders"].insert_one({"n": 1})
    await scratch_db["a*b"].insert_one({"n": 1})
    accounts = Accounts(scratch_db)
    await accounts._start(indexes=True)
    reader = AccessRole(
        name="reader",
        mode=Mode.READ_ONLY,
        collections=Collections.SELECTED,
        select=(Name("pets"),),
        rights={Right.READ, Right.QUERY},
    )
    plain = AccessRole(
        name="plain",
        mode=Mode.READ_ONLY,
        collections=Collections.SELECTED,
        select=(Name("pets"),),
        rights={Right.READ},
    )
    wide = AccessRole(
        name="wide",
        mode=Mode.FULL,
        collections=Collections.ALL,
        rights={Right.READ, Right.QUERY, Right.NOTEBOOK},
        notebook_login="analysts",
    )
    for role in (reader, plain, wide):
        await accounts.create_role(role)
    for name, role in (("ann", reader), ("pam", plain), ("bob", wide)):
        await accounts.create_user(name, [role.name], password=PASSWORD)
    await init_on(scratch_db, Pet)
    made = await make_client(
        CONFIG.model_copy(
            update={"notebook_gateway": f"{LOCALHOST}:{closed_port()}"}
        ),
        signed_in=False,
        uri=server_dsn(),
        database_name=scratch_db.name,
        models=[Pet],
    )
    return made.app.state.admin


async def _id_of(state: Any, name: str) -> str:
    """The key of a person: their id, as the panel passes it."""
    return str((await (await state.accounts()).get_user(name)).id)


async def _profile_of(state: Any, name: str) -> RightsProfile:
    text = await rights_profile_for(state, RunMode.SERVER)(
        await _id_of(state, name)
    )
    return RightsProfile.model_validate_json(text)


async def test_a_role_with_one_collection_reads_that_one_only(
    state: Any,
) -> None:
    guard = Guard(await _profile_of(state, "ann"))
    guard.check("pets")
    with pytest.raises(NotebookError, match="orders") as denied:
        guard.check("orders")
    assert denied.value.beanie_hint


async def test_the_aggregate_right_of_the_role_is_kept(state: Any) -> None:
    reader = Guard(await _profile_of(state, "ann"))
    reader.check_pipeline("pets", [{"$match": {}}])
    plain = Guard(await _profile_of(state, "pam"))
    with pytest.raises(NotebookError, match="aggregate") as denied:
        plain.check_pipeline("pets", [{"$match": {}}])
    assert denied.value.beanie_hint


async def test_a_wide_role_reads_every_collection_that_exists(
    state: Any,
) -> None:
    guard = Guard(await _profile_of(state, "bob"))
    guard.check("pets")
    guard.check("orders")


async def test_the_sensitivity_comes_from_the_models(state: Any) -> None:
    profile = await _profile_of(state, "bob")
    assert profile.sensitive["pets"] is False
    assert profile.sensitive.get("orders", True) is True


async def test_a_collection_name_with_a_pattern_character_is_left_out(
    state: Any,
) -> None:
    guard = Guard(await _profile_of(state, "bob"))
    with pytest.raises(NotebookError, match=r"a\*b") as denied:
        guard.check("a*b")
    assert denied.value.beanie_hint


async def test_the_role_is_read_now_not_cached(
    state: Any, scratch_db: AsyncDatabase[Any]
) -> None:
    produce = rights_profile_for(state, RunMode.SERVER)
    first = RightsProfile.model_validate_json(
        await produce(await _id_of(state, "ann"))
    )
    assert "pets" in first.held
    accounts = Accounts(scratch_db)
    await accounts._start(indexes=True)
    other = AccessRole(
        name="other",
        mode=Mode.READ_ONLY,
        collections=Collections.SELECTED,
        select=(Name("orders"),),
        rights={Right.READ},
    )
    await accounts.create_role(other)
    await accounts.set_roles("ann", [other.name])
    second = RightsProfile.model_validate_json(
        await produce(await _id_of(state, "ann"))
    )
    guard = Guard(second)
    guard.check("orders")
    with pytest.raises(NotebookError, match="pets") as denied:
        guard.check("pets")
    assert denied.value.beanie_hint


async def test_a_person_that_cannot_be_read_stops_the_start_in_words(
    state: Any,
) -> None:
    with pytest.raises(NotebookError) as caught:
        await rights_profile_for(state, RunMode.SERVER)("nobody")
    assert "rights" in str(caught.value)
    assert caught.value.beanie_hint


async def test_the_local_owner_gets_the_ceiling_of_the_panel(
    state: Any,
) -> None:
    text = await rights_profile_for(state, RunMode.LOCAL)("local")
    guard = Guard(RightsProfile.model_validate_json(text))
    guard.check("pets")
    guard.check("orders")


async def test_the_start_of_a_container_carries_the_profile() -> None:
    client = RecordingRunnerClient()
    gateway = NotebookGateway(
        SimpleNamespace(journal=RecordingJournal()), "g" * 40
    )

    async def rights(owner: str) -> str:
        await asyncio.sleep(0)
        return f'{{"for": "{owner}"}}'

    books = ContainerNotebooks(client, gateway, rights=rights)
    await books.create("ana").process.start()
    assert client.started[0]["rights"] == '{"for": "ana"}'


async def test_a_start_without_a_producer_sends_none() -> None:
    client = RecordingRunnerClient()
    gateway = NotebookGateway(
        SimpleNamespace(journal=RecordingJournal()), "g" * 40
    )
    await ContainerNotebooks(client, gateway).create("ana").process.start()
    assert client.started[0]["rights"] is None


async def test_a_producer_that_fails_stops_the_start_before_the_container() -> (
    None
):
    client = RecordingRunnerClient()
    journal = RecordingJournal()
    gateway = NotebookGateway(SimpleNamespace(journal=journal), "g" * 40)

    async def rights(owner: str) -> str:
        await asyncio.sleep(0)
        raise NotebookError("the rights of your role could not be read")

    books = ContainerNotebooks(client, gateway, rights=rights)
    with pytest.raises(NotebookError, match="rights"):
        await books.create("ana").process.start()
    assert client.started == []
    assert journal.entries == []


async def test_a_person_with_two_roles_gets_their_merged_profile(
    state: Any,
) -> None:
    accounts = await state.accounts()
    reader = await accounts.get_role("reader")
    wide = await accounts.get_role("wide")
    await accounts.set_roles("ann", [reader.name, wide.name])
    guard = Guard(await _profile_of(state, "ann"))
    guard.check("pets")
    guard.check("orders")


async def test_two_roles_with_conflicting_notebook_logins_are_refused(
    state: Any,
) -> None:
    accounts = await state.accounts()
    first = AccessRole(
        name="nb-one",
        mode=Mode.READ_ONLY,
        collections=Collections.ALL,
        rights={Right.READ, Right.NOTEBOOK},
        notebook_login="analysts",
    )
    second = AccessRole(
        name="nb-two",
        mode=Mode.READ_ONLY,
        collections=Collections.ALL,
        rights={Right.READ, Right.NOTEBOOK},
        notebook_login="ops",
    )
    await accounts.create_role(first)
    await accounts.create_role(second)
    await accounts.set_roles("ann", [first.name, second.name])
    with pytest.raises(NotebookError, match="different logins") as denied:
        await login_name_for(state, RunMode.SERVER)(await _id_of(state, "ann"))
    assert "one role" in denied.value.beanie_hint


async def test_the_start_carries_the_login_name() -> None:
    client = RecordingRunnerClient()
    gateway = NotebookGateway(
        SimpleNamespace(journal=RecordingJournal()), "g" * 40
    )

    async def login(owner: str) -> str | None:
        await asyncio.sleep(0)
        return "analysts"

    books = ContainerNotebooks(client, gateway, login=login)
    await books.create("ana").process.start()
    assert client.started[0]["login"] == "analysts"


async def test_a_start_without_a_login_producer_sends_none() -> None:
    client = RecordingRunnerClient()
    gateway = NotebookGateway(
        SimpleNamespace(journal=RecordingJournal()), "g" * 40
    )
    await ContainerNotebooks(client, gateway).create("ana").process.start()
    assert client.started[0]["login"] is None


async def test_a_login_producer_that_fails_stops_the_start() -> None:
    client = RecordingRunnerClient()
    journal = RecordingJournal()
    gateway = NotebookGateway(SimpleNamespace(journal=journal), "g" * 40)

    async def login(owner: str) -> str | None:
        await asyncio.sleep(0)
        raise NotebookError("the login of your role could not be read")

    books = ContainerNotebooks(client, gateway, login=login)
    with pytest.raises(NotebookError, match="login"):
        await books.create("ana").process.start()
    assert client.started == []
    assert journal.entries == []


async def test_the_login_of_the_role_is_read_now(state: Any) -> None:
    accounts = Accounts(state.database)
    await accounts._start(indexes=True)
    nb = AccessRole(
        name="nb",
        mode=Mode.FULL,
        collections=Collections.ALL,
        rights={Right.READ, Right.QUERY, Right.NOTEBOOK},
        notebook_login="analysts",
    )
    await accounts.create_role(nb)
    await accounts.create_user(
        "nina", [nb.name], password="correct horse battery"
    )
    produce = login_name_for(state, RunMode.SERVER)
    assert await produce(await _id_of(state, "nina")) == "analysts"
    await accounts.set_role_notebook_login("nb", "ops")
    assert await produce(await _id_of(state, "nina")) == "ops"
    assert await produce(await _id_of(state, "ann")) is None


def test_the_config_lists_the_logins_with_their_sensitive_flag() -> None:
    config = AdminConfig(notebook_logins={"analysts": False, "ops": True})
    assert config.notebook_logins == {"analysts": False, "ops": True}
    assert AdminConfig().notebook_logins == {}


@pytest.mark.parametrize("name", ["Analysts", "1x", "a b", "", "x" * 40])
def test_a_login_name_that_is_no_name_is_refused(name: str) -> None:
    with pytest.raises(AdminSettingsError) as raised:
        AdminConfig(notebook_logins={name: False})
    assert "login" in str(raised.value)
    assert raised.value.beanie_hint
