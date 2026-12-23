"""The contract with FastAPI behind `__signature__` (BEANI-2144, BEANI-30).

`by_id()` (beanie/fastapi/_depends.py) and the dependencies of
`FastAPIAuth` (beanie/auth/fastapi/_adapter.py) are objects that carry a
`__signature__`. FastAPI does not read the attribute itself: it calls the
public `inspect.signature(call, eval_str=True)` of the standard library, and
takes the parameters, their annotations and the `Depends` / `Security`
defaults from the result. Beanie relies on that documented behavior, not on
a private part of FastAPI.

These tests run on a real FastAPI application, without mocks, and read what
FastAPI really publishes: the OpenAPI document and the answers of the
routes. CI runs this file on the lowest FastAPI that pyproject.toml allows
and on the latest one (job `fastapi-versions` of
.github/workflows/github-actions-tests.yml), so a change on the FastAPI side
fails here, with a message that names the part of the contract that moved.
"""

import uuid
from typing import Annotated
from uuid import UUID

import httpx2
import pytest
from asgi_lifespan import LifespanManager
from fastapi import Depends, FastAPI
from pydantic import Field

from beanie import Document
from beanie.auth import (
    Auth,
    Backend,
    BasicStrategy,
    BasicTransport,
    HeaderTransport,
    MFARealm,
    TokenSettings,
    User,
)
from beanie.auth.fastapi import FastAPIAuth
from beanie.fastapi import beanie_lifespan, by_id
from tests.support.database import unique_database_name

pytestmark = pytest.mark.contract

BAD_ID = "not-an-object-id"


class Account(User):
    """The user of the auth system in the routes below."""


def make_auth(backends: list[Backend] | None = None) -> Auth[Account]:
    """An `Auth` for `Account`; `backends` None keeps the default two (a
    session cookie and a bearer token)."""
    return Auth(
        user_model=Account,
        tokens=TokenSettings(backends=backends),
        mfa=MFARealm.disabled(),
    )


class Shelf(Document):
    name: str

    class Settings:
        name = "fastapi_contract_shelves"


class Item(Document):
    name: str

    class Settings:
        name = "fastapi_contract_items"


class Tagged(Document):
    id: UUID = Field(default_factory=uuid.uuid4)
    name: str

    class Settings:
        name = "fastapi_contract_tagged"


def build(lifespan=None) -> FastAPI:
    app = FastAPI(lifespan=lifespan)

    @app.get("/items/{id}")
    async def item(
        found: Annotated[Item, Depends(by_id(Item))],
    ) -> str:
        return found.name

    @app.get("/items-named/{item_id}")
    async def named(
        found: Annotated[Item, Depends(by_id(Item, param="item_id"))],
    ) -> str:
        return found.name

    @app.get("/shelves/{shelf_id}/items/{item_id}")
    async def nested(
        shelf: Annotated[Shelf, Depends(by_id(Shelf, param="shelf_id"))],
        found: Annotated[Item, Depends(by_id(Item, param="item_id"))],
    ) -> str:
        return f"{shelf.name}/{found.name}"

    @app.get("/tagged/{id}")
    async def tagged(
        found: Annotated[Tagged, Depends(by_id(Tagged))],
    ) -> str:
        return found.name

    return app


def parameters_of(app: FastAPI, path: str) -> dict[str, dict]:
    """The parameters of the GET operation of a path, by name."""
    spec = app.openapi()
    assert path in spec["paths"], (
        f"FastAPI no longer publishes {path}: {sorted(spec['paths'])}"
    )
    operation = spec["paths"][path]["get"]
    return {p["name"]: p for p in operation.get("parameters", [])}


def schema_of(app: FastAPI, parameter: dict) -> dict:
    """The schema of a parameter with a `$ref` followed."""
    schema = parameter["schema"]
    if "$ref" in schema:
        name = schema["$ref"].rsplit("/", 1)[-1]
        schema = app.openapi()["components"]["schemas"][name]
    return schema


# -- by_id: the path parameter comes from the signature ---------------------------


def test_by_id_gives_a_required_path_parameter_named_id():
    app = build()
    found = parameters_of(app, "/items/{id}")
    assert list(found) == ["id"], (
        "the signature of by_id() did not give exactly one parameter "
        f"'id' to the route: {list(found)}"
    )
    assert found["id"]["in"] == "path"
    assert found["id"]["required"] is True


def test_the_param_argument_names_the_path_parameter():
    app = build()
    found = parameters_of(app, "/items-named/{item_id}")
    assert list(found) == ["item_id"]
    assert found["item_id"]["in"] == "path"
    assert found["item_id"]["required"] is True


def test_two_by_id_in_one_path_give_two_parameters():
    app = build()
    found = parameters_of(app, "/shelves/{shelf_id}/items/{item_id}")
    assert sorted(found) == ["item_id", "shelf_id"]
    assert all(p["in"] == "path" and p["required"] for p in found.values())


def test_the_parameter_has_the_type_of_the_id_of_the_model():
    app = build()
    object_id = schema_of(app, parameters_of(app, "/items/{id}")["id"])
    assert object_id["type"] == "string"
    assert "{24}" in object_id["pattern"]  # an ObjectId: 24 hex digits
    uuid_id = schema_of(app, parameters_of(app, "/tagged/{id}")["id"])
    assert uuid_id["type"] == "string"
    assert uuid_id["format"] == "uuid"


def test_the_dependency_adds_nothing_to_the_operation_but_its_parameter():
    app = build()
    operation = app.openapi()["paths"]["/items/{id}"]["get"]
    assert "requestBody" not in operation
    assert "security" not in operation
    assert set(operation["responses"]) == {"200", "422"}


@pytest.fixture
async def client(dsn, cli):
    name = unique_database_name("fastapi")
    app = build(
        beanie_lifespan(
            connection_string=dsn,
            database=name,
            document_models=[Shelf, Item, Tagged],
        )
    )
    async with (
        LifespanManager(app),
        httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app), base_url="http://test"
        ) as http,
    ):
        yield http
    await cli.drop_database(name)


async def test_a_known_id_gives_the_document(client):
    item = await Item(name="tea").insert()
    answer = await client.get(f"/items/{item.id}")
    assert answer.status_code == 200
    assert answer.json() == "tea"
    other = await client.get(f"/items-named/{item.id}")
    assert other.json() == "tea"


async def test_a_malformed_id_is_a_422_that_names_the_parameter(client):
    answer = await client.get(f"/items/{BAD_ID}")
    assert answer.status_code == 422
    [problem] = answer.json()["detail"]
    assert problem["loc"] == ["path", "id"]


async def test_an_unknown_id_is_a_404(client):
    answer = await client.get("/items/5eb7cf5a86d9755df3a6c593")
    assert answer.status_code == 404
    assert "Item" in answer.json()["detail"]


async def test_the_nested_path_checks_both_ids(client):
    shelf = await Shelf(name="top").insert()
    item = await Item(name="tea").insert()
    ok = await client.get(f"/shelves/{shelf.id}/items/{item.id}")
    assert ok.status_code == 200
    assert ok.json() == "top/tea"
    bad = await client.get(f"/shelves/{shelf.id}/items/{BAD_ID}")
    assert bad.status_code == 422
    assert bad.json()["detail"][0]["loc"] == ["path", "item_id"]
    missing = await client.get(
        f"/shelves/5eb7cf5a86d9755df3a6c593/items/{item.id}"
    )
    assert missing.status_code == 404
    assert "Shelf" in missing.json()["detail"]


async def test_a_uuid_id_is_read_as_a_uuid(client):
    tagged = await Tagged(name="blue").insert()
    assert (await client.get(f"/tagged/{tagged.id}")).json() == "blue"
    assert (await client.get(f"/tagged/{BAD_ID}")).status_code == 422


# -- the auth dependencies: the security schemes come from the signature ----------


def auth_app(backends=None) -> FastAPI:
    fa = FastAPIAuth(make_auth(backends))
    app = FastAPI()

    @app.get("/user")
    async def user(
        who: Annotated[Account, Depends(fa.current_user())],
    ) -> dict:
        return {}

    @app.get("/maybe")
    async def maybe(
        who: Annotated[
            Account | None, Depends(fa.current_user(optional=True))
        ],
    ) -> dict:
        return {}

    @app.get("/principal")
    async def principal(
        who: Annotated[object, Depends(fa.current_principal())],
    ) -> dict:
        return {}

    @app.post("/write")
    async def write(
        who: Annotated[Account, Depends(fa.require("post:update"))],
    ) -> dict:
        return {}

    return app


# the two schemes of the default backends: a session cookie and a bearer token
DEFAULT_SCHEMES: dict[str, dict[str, str]] = {
    "APIKeyCookie": {
        "type": "apiKey",
        "in": "cookie",
        "name": "beanie_session",
    },
    "HTTPBearer": {"type": "http", "scheme": "bearer"},
}
DEFAULT_SECURITY: list[dict[str, list[str]]] = [
    {"APIKeyCookie": []},
    {"HTTPBearer": []},
]


def operation(spec: dict, path: str, method: str) -> dict:
    assert path in spec["paths"], (
        f"FastAPI no longer publishes {path}: {sorted(spec['paths'])}"
    )
    return spec["paths"][path][method]


def test_the_default_backends_give_exactly_their_two_schemes():
    spec = auth_app().openapi()
    assert spec["components"]["securitySchemes"] == DEFAULT_SCHEMES


@pytest.mark.parametrize(
    "path, method",
    [
        ("/user", "get"),
        ("/maybe", "get"),
        ("/principal", "get"),
        ("/write", "post"),
    ],
    ids=["user", "optional user", "principal", "with a permission"],
)
def test_every_kind_of_dependency_puts_the_schemes_in_the_operation(
    path, method
):
    spec = auth_app().openapi()
    assert operation(spec, path, method)["security"] == DEFAULT_SECURITY


@pytest.mark.parametrize(
    "path, method",
    [("/user", "get"), ("/write", "post")],
)
def test_the_signature_adds_no_parameter_to_the_operation(path, method):
    # `request` and the scheme parameters belong to the dependency: they are
    # not a query or path parameter of the route
    spec = auth_app().openapi()
    found = operation(spec, path, method)
    assert found.get("parameters", []) == []
    assert "requestBody" not in found


def test_the_schemes_follow_the_backends_that_are_set():
    backends = [
        Backend(BasicTransport(), BasicStrategy()),
        Backend(
            HeaderTransport("X-Api-Key"),
            BasicStrategy(),
            credential_source="client",
        ),
    ]
    spec = auth_app(backends).openapi()
    assert spec["components"]["securitySchemes"] == {
        "HTTPBasic": {"type": "http", "scheme": "basic"},
        "APIKeyHeader": {
            "type": "apiKey",
            "in": "header",
            "name": "X-Api-Key",
        },
    }
    assert operation(spec, "/user", "get")["security"] == [
        {"HTTPBasic": []},
        {"APIKeyHeader": []},
    ]


def test_two_backends_with_one_transport_give_one_scheme():
    backends = [
        Backend(BasicTransport(), BasicStrategy()),
        Backend(BasicTransport(), BasicStrategy()),
    ]
    spec = auth_app(backends).openapi()
    assert operation(spec, "/user", "get")["security"] == [{"HTTPBasic": []}]
