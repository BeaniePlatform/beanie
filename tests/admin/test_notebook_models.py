"""Feature tests for container notebook model description checks, image names, and delivery."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest
from pydantic import ConfigDict
from pydantic_core import core_schema

from beanie import Document
from beanie.exceptions import AdminSettingsError
from beanie.platform.admin import AdminConfig, NotebookMode, create_admin_app
from beanie.platform.admin._notebook_container import (
    ContainerNotebooks,
    NotebookGateway,
)
from beanie.platform.admin._notebook_models import (
    describe_for_image,
    notebook_models,
)
from beanie.platform.introspection._description import describe_models
from tests.support.admin import KEY
from tests.support.database import server_dsn
from tests.support.notebook_runner import (
    RecordingJournal,
    RecordingRunnerClient,
)

pytestmark = pytest.mark.feature

SECRET = "s" * 40
GATEWAY = "g" * 40


class Money:
    def __init__(self, value: Any) -> None:
        self.value = value

    @classmethod
    def __get_pydantic_core_schema__(
        cls, source: Any, handler: Any
    ) -> core_schema.CoreSchema:
        return core_schema.no_info_plain_validator_function(cls)


class Plain(Document):
    name: str = ""

    class Settings:
        name = "chk_plain"


class OwnType(Document):
    model_config = ConfigDict(arbitrary_types_allowed=True)

    price: Money

    class Settings:
        name = "chk_own_type"


class Pet(Document):
    name: str

    class Settings:
        name = "pd_pets"


def _config(**changes: Any) -> AdminConfig:
    values: dict[str, Any] = {
        "key": KEY,
        "notebook": NotebookMode.CONTAINER,
        "notebook_runner": "http://runner.invalid",
        "notebook_runner_token": SECRET,
        "notebook_gateway_token": GATEWAY,
    }
    return AdminConfig(**{**values, **changes})


@pytest.mark.parametrize("image", [None, "default"])
def test_the_default_image_refuses_registered_models(
    image: str | None,
) -> None:
    extra = {} if image is None else {"notebook_image": image}
    with pytest.raises(AdminSettingsError) as caught:
        create_admin_app(
            _config(**extra), models=[Plain, OwnType, Pet], uri=server_dsn()
        )
    assert "this image has no app models" in str(caught.value)
    assert "build your own image" in str(caught.value)
    assert caught.value.beanie_hint


def test_an_own_image_gets_the_description_of_a_model_that_holds_code() -> (
    None
):
    app = create_admin_app(
        _config(notebook_image="own"), models=[OwnType], uri=server_dsn()
    )
    text = app.state.admin.notebooks._models_text
    assert text is not None
    assert '"custom"' in text
    assert text == describe_models([OwnType]).json


@pytest.mark.parametrize("mode", [NotebookMode.OFF, NotebookMode.LOCAL])
def test_the_other_kinds_do_not_describe_the_models(
    mode: NotebookMode,
) -> None:
    extra = (
        {"notebook_uri": server_dsn()} if mode is NotebookMode.LOCAL else {}
    )
    app = create_admin_app(
        AdminConfig(key=KEY, notebook=mode, **extra),
        models=[OwnType],
        uri=server_dsn(),
    )
    assert app.state.admin.notebook_mode is mode
    if mode is NotebookMode.OFF:
        assert app.state.admin.notebooks is None
    else:
        assert app.state.admin.notebooks is not None
        assert not hasattr(app.state.admin.notebooks, "_models_text")


@pytest.mark.parametrize(
    "name", ["defualt!", "Own Image", "", "a" * 80, "-x", "x/y"]
)
def test_a_notebook_image_name_that_is_not_a_plain_name_is_a_setting_error(
    name: str,
) -> None:
    with pytest.raises(AdminSettingsError) as raised:
        create_admin_app(
            _config(notebook_image=name), models=[Plain], uri=server_dsn()
        )
    assert "notebook_image" in str(raised.value)
    assert raised.value.beanie_hint


@pytest.mark.parametrize("name", ["own", "my-image", "my_image2"])
def test_a_plain_image_name_is_accepted(name: str) -> None:
    app = create_admin_app(
        _config(notebook_image=name), models=[Plain], uri=server_dsn()
    )
    assert app.state.admin.notebooks._image == name
    assert app.state.admin.notebooks._models_text is not None


def test_the_default_image_name_is_accepted_without_models() -> None:
    app = create_admin_app(
        _config(notebook_image="default"), models=[], uri=server_dsn()
    )
    assert app.state.admin.notebooks._image == "default"
    assert app.state.admin.notebooks._models_text is None


def test_the_list_of_the_notebook_has_the_children_of_a_family() -> None:
    class Animal(Document):
        name: str

        class Settings:
            is_root = True
            name = "lst_animals"

    class Bird(Animal):
        wing: int = 0

    app = create_admin_app(
        _config(notebook_image="own"),
        models=[Animal, Bird, Plain],
        uri=server_dsn(),
    )
    found = notebook_models(app.state.admin)
    assert {m.__name__ for m in found} == {"Animal", "Bird", "Plain"}


def test_a_class_that_cannot_be_described_at_all_is_a_setting_error_with_its_words() -> (
    None
):
    with pytest.raises(AdminSettingsError) as raised:
        describe_for_image([int])
    assert "not a Beanie document" in str(raised.value)
    assert raised.value.beanie_hint


def test_two_classes_with_one_name_are_a_setting_error() -> None:
    def make() -> type[Document]:
        class Twin(Document):
            name: str

        return Twin

    with pytest.raises(AdminSettingsError) as raised:
        describe_for_image([make(), make()])
    assert "Twin" in str(raised.value)
    assert raised.value.beanie_hint


async def test_the_start_of_a_container_carries_the_text_of_the_description() -> (
    None
):
    client = RecordingRunnerClient()
    gateway = NotebookGateway(
        SimpleNamespace(journal=RecordingJournal()), GATEWAY
    )
    books = ContainerNotebooks(client, gateway, models_text='{"v":1}')
    book = books.create("ana")
    await book.process.start()
    assert client.started[0]["models"] == '{"v":1}'


async def test_a_start_without_a_description_sends_none() -> None:
    client = RecordingRunnerClient()
    gateway = NotebookGateway(
        SimpleNamespace(journal=RecordingJournal()), GATEWAY
    )
    books = ContainerNotebooks(client, gateway)
    await books.create("ana").process.start()
    assert client.started[0]["models"] is None


def test_an_own_image_gets_the_description_of_every_model_of_the_catalog() -> (
    None
):
    app = create_admin_app(
        _config(notebook_image="own"), models=[Pet], uri=server_dsn()
    )
    state = app.state.admin
    expected = describe_models(notebook_models(state)).json
    assert state.notebooks._models_text == expected


async def test_the_start_asks_the_runner_for_the_image_of_the_setting() -> (
    None
):
    client = RecordingRunnerClient()
    gateway = NotebookGateway(
        SimpleNamespace(journal=RecordingJournal()), GATEWAY
    )
    books = ContainerNotebooks(client, gateway, image="own")
    await books.create("ana").process.start()
    assert client.started[0]["image"] == "own"


async def test_the_default_image_is_asked_for_by_its_name() -> None:
    client = RecordingRunnerClient()
    gateway = NotebookGateway(
        SimpleNamespace(journal=RecordingJournal()), GATEWAY
    )
    await ContainerNotebooks(client, gateway).create("ana").process.start()
    assert client.started[0]["image"] == "default"


def test_a_panel_without_models_sends_none() -> None:
    app = create_admin_app(_config(), uri=server_dsn())
    assert app.state.admin.notebooks is not None
    assert app.state.admin.notebooks._models_text is None


async def test_the_state_of_the_runner_shows_the_words_of_a_build_error() -> (
    None
):
    class ListingClient(RecordingRunnerClient):
        async def health(self) -> dict[str, bool]:
            await asyncio.sleep(0)
            return {"ok": True}

        async def listing(self, owner: str) -> dict[str, Any]:
            await asyncio.sleep(0)
            return {
                "sessions": [],
                "failures": [{"notebook": "x", "text": "Order.total: custom"}],
            }

    gateway = NotebookGateway(
        SimpleNamespace(journal=RecordingJournal()), GATEWAY
    )
    books = ContainerNotebooks(ListingClient(), gateway)
    book = books.create("ana")
    book.id = "x"
    books._books = {"x": book}
    state = await books.state("ana")
    assert state["ok"] is True
    [failure] = state["failures"]
    assert failure["text"] == "Order.total: custom"
    assert failure["title"] == book.title
    assert "your own image" in failure["advice"]
