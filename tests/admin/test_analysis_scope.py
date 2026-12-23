"""Feature tests for analysis steps after a join or a group, repeated joins, and the collections the page names."""

from __future__ import annotations

import html
import re
from collections.abc import Callable
from html import unescape
from typing import Any
from urllib.parse import urlencode

import pytest
from pydantic import BaseModel, ConfigDict, Field
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from beanie._modes import Mode
from beanie._rights import Right
from beanie._rights_patterns import Name
from beanie.fields import PydanticObjectId
from beanie.platform.access import AccessRole, Collections, Principal
from beanie.platform.admin import AdminConfig
from tests.support.admin import KEY, AdminClient, SessionClient
from tests.support.database import init_on

pytestmark = pytest.mark.feature


class Person(Document):
    name: str

    class Settings:
        name = "sc_people"


class Parcel(Document):
    zip_code: str
    kind: str
    weight: int
    sender_id: PydanticObjectId | None = None
    receiver_id: PydanticObjectId | None = None

    class Settings:
        name = "sc_parcels"


class PlacePart(BaseModel):
    city: str


class Visit(Document):
    visitor: str
    place: PlacePart

    class Settings:
        name = "sc_visits"


class Crate(Document):
    """Two fields that swap names: the Python name of one is the stored name
    of the other."""

    left: str = Field(alias="right")
    right: str = Field(alias="left")

    class Settings:
        name = "sc_crates"


class Vault(Document):
    secret_tag: str

    class Settings:
        name = "sc_vault"


class PERSON(Document):
    """Its name is the name of `Person` in lower case: a join names the result
    after the model in lower case, so the two clash."""

    name: str

    class Settings:
        name = "sc_staff"


class ScRawRow(Document):
    model_config = ConfigDict(extra="allow")

    class Settings:
        name = "sc_raw"


MODELS: tuple[type[Document], ...] = (
    Crate,
    Parcel,
    Person,
    PERSON,
    Vault,
    Visit,
    ScRawRow,
)


@pytest.fixture
async def admin_models(
    scratch_db: AsyncDatabase[Any],
) -> tuple[type[Document], ...]:
    await init_on(scratch_db, *MODELS, skip_indexes=True)
    return MODELS


@pytest.fixture
async def world(
    scratch_db: AsyncDatabase[Any], make_client: Callable[..., Any]
) -> AdminClient:
    await init_on(scratch_db, Person, Parcel, Visit)
    ann = (
        await scratch_db["sc_people"].insert_one({"name": "Ann"})
    ).inserted_id
    bob = (
        await scratch_db["sc_people"].insert_one({"name": "Bob"})
    ).inserted_id
    await scratch_db["sc_parcels"].insert_many(
        [
            {
                "zip_code": "01234",
                "kind": "box",
                "weight": 5,
                "sender_id": ann,
                "receiver_id": bob,
            },
            {
                "zip_code": "99999",
                "kind": "bag",
                "weight": 7,
                "sender_id": bob,
                "receiver_id": ann,
            },
        ]
    )
    await scratch_db["sc_visits"].insert_many(
        [
            {"visitor": "v1", "place": {"city": "Oslo"}},
            {"visitor": "v2", "place": {"city": "Oslo"}},
            {"visitor": "v3", "place": {"city": "Rome"}},
        ]
    )
    return await make_client(
        AdminConfig(key=KEY), models=[Person, Parcel, Visit]
    )


def address(collection: str, *steps: str) -> str:
    return f"/c/{collection}/analysis?" + urlencode([("s", s) for s in steps])


def cells(html: str) -> list[str]:
    return re.findall(r'<td class="cell[^"]*"[^>]*>([^<]*)</td>', html)


def heads(html: str) -> list[str]:
    head = html.split("<thead>")[1].split("</thead>")[0]
    return [
        re.sub(r"<[^>]+>", "", h).strip()
        for h in re.findall(r"<th[^>]*>(.*?)</th>", head, re.S)
    ]


def alerts(html: str) -> list[str]:
    return re.findall(r'role="alert"[^>]*>(.*?)</', html, re.S)


JOIN = "join|sc_people|sender_id|_id|left"


# ------------------------------------ a filter after a join keeps its type


@pytest.mark.parametrize(
    "condition, shown, left_out",
    [
        ("zip_code|is|01234", "01234", "99999"),
        ("weight|is|5", "box", "bag"),
        ("kind|contains|bo", "box", "bag"),
        ("person.name|is|Ann", "box", "bag"),
    ],
)
async def test_a_filter_after_a_join_matches_like_before_the_join(
    world: AdminClient, condition: str, shown: str, left_out: str
) -> None:
    after = await world.get(address("sc_parcels", JOIN, f"filter|{condition}"))
    assert after.status_code == 200
    assert not alerts(after.text), alerts(after.text)
    assert shown in cells(after.text)
    assert left_out not in cells(after.text)


@pytest.mark.parametrize(
    "condition", ["zip_code|is|01234", "weight|is|5", "kind|contains|bo"]
)
async def test_a_filter_before_a_join_gives_the_same_row(
    world: AdminClient, condition: str
) -> None:
    page = await world.get(address("sc_parcels", f"filter|{condition}", JOIN))
    assert not alerts(page.text)
    assert "box" in cells(page.text)
    assert "bag" not in cells(page.text)


# ---------------------------------- a group by a nested field has one name


async def sorted_visits(world: AdminClient, direction: str) -> Any:
    return await world.get(
        address(
            "sc_visits",
            "group|place.city|n=count",
            f"sort|city|{direction}",
        )
    )


async def test_the_group_column_of_a_nested_field_is_shown_by_the_name_the_frame_gives(
    world: AdminClient,
) -> None:
    page = await world.get(address("sc_visits", "group|place.city|n=count"))
    assert not alerts(page.text)
    assert heads(page.text)[:2] == ["city", "n"]


async def test_a_group_by_a_nested_field_sorts_by_the_shown_column_descending(
    world: AdminClient,
) -> None:
    page = await sorted_visits(world, "desc")
    assert not alerts(page.text), alerts(page.text)
    assert cells(page.text)[0] == "Rome"


async def test_a_group_by_a_nested_field_sorts_by_the_shown_column_ascending(
    world: AdminClient,
) -> None:
    page = await sorted_visits(world, "asc")
    assert not alerts(page.text), alerts(page.text)
    assert cells(page.text)[0] == "Oslo"


# ------------------------------------ a second join of one collection


async def test_a_second_join_of_the_same_collection_names_the_clash(
    world: AdminClient,
) -> None:
    page = await world.get(
        address("sc_parcels", JOIN, "join|sc_people|receiver_id|_id|left")
    )
    assert page.status_code == 200
    (message,) = alerts(page.text)
    assert "person" in message
    assert "sc_people" in message
    assert "already" in message
    sentences = re.split(r"(?<=[.!?])\s+", message.strip())
    assert len(sentences) >= 2, message


async def test_two_models_with_the_same_name_in_lower_case_clash_and_both_are_named(
    scratch_db: AsyncDatabase[Any], make_client: Callable[..., Any]
) -> None:
    await init_on(scratch_db, Person, PERSON, Parcel)
    await scratch_db["sc_parcels"].insert_one(
        {"zip_code": "1", "kind": "box", "weight": 1}
    )
    await scratch_db["sc_people"].insert_one({"name": "Ann"})
    await scratch_db["sc_staff"].insert_one({"name": "Bob"})
    client = await make_client(
        AdminConfig(key=KEY), models=[Person, PERSON, Parcel]
    )
    page = await client.get(
        address(
            "sc_parcels",
            "join|sc_people|sender_id|_id|left",
            "join|sc_staff|receiver_id|_id|left",
        )
    )
    (message,) = [unescape(m) for m in alerts(page.text)]
    assert "'sc_staff'" in message
    assert "'sc_people'" in message
    assert "'person'" in message


# ----------------------------- the page names only what the role may open


@pytest.fixture
async def guarded(
    scratch_db: AsyncDatabase[Any], make_embedded_client: Callable[..., Any]
) -> Callable[..., Any]:
    await init_on(scratch_db, Person, Parcel, Vault)
    await scratch_db["sc_people"].insert_one({"name": "Ann"})
    await scratch_db["sc_parcels"].insert_one(
        {"zip_code": "1", "kind": "box", "weight": 1}
    )
    await scratch_db["sc_vault"].insert_one({"secret_tag": "closed-row"})
    await scratch_db["sc_raw"].insert_one({"loose": "raw-row"})

    async def start(role: AccessRole) -> SessionClient:
        client: SessionClient = await make_embedded_client(
            models=[Person, Parcel, Vault],
            person=Principal(name="ann", user_id="ann", roles=(role,)),
        )
        return client

    return start


def excluding(*names: str) -> AccessRole:
    return AccessRole(
        name="without",
        mode=Mode.READ_ONLY,
        collections=Collections.ALL,
        exclude=tuple(Name(n) for n in names),
        rights=frozenset({Right.READ, Right.QUERY, Right.EXPORT}),
    )


def selecting(*names: str) -> AccessRole:
    return AccessRole(
        name="only",
        mode=Mode.READ_ONLY,
        collections=Collections.SELECTED,
        select=tuple(Name(n) for n in names),
        rights=frozenset({Right.READ, Right.QUERY, Right.EXPORT}),
    )


async def test_the_side_menu_does_not_name_a_collection_the_role_may_not_open(
    guarded: Callable[..., Any],
) -> None:
    client = await guarded(excluding("sc_vault"))
    page = await client.get("/c/sc_parcels/analysis")
    assert page.status_code == 200
    assert "sc_people" in page.text
    assert "sc_vault" not in page.text


async def test_the_join_menu_does_not_offer_a_collection_the_role_may_not_open(
    guarded: Callable[..., Any],
) -> None:
    client = await guarded(excluding("sc_vault"))
    page = await client.get("/c/sc_parcels/analysis")
    options = " ".join(re.findall(r"<option[^>]*>([^<]*)</option>", page.text))
    assert "sc_people" in options
    assert "sc_vault" not in options


async def test_a_collection_made_only_from_data_is_not_named_when_closed(
    guarded: Callable[..., Any],
) -> None:
    client = await guarded(excluding("sc_raw"))
    page = await client.get("/c/sc_parcels/analysis")
    assert "sc_raw" not in page.text


async def test_a_role_with_selected_collections_sees_only_those_in_the_menu(
    guarded: Callable[..., Any],
) -> None:
    client = await guarded(selecting("sc_parcels", "sc_people"))
    page = await client.get("/c/sc_parcels/analysis")
    assert "sc_people" in page.text
    assert "sc_vault" not in page.text
    assert "sc_raw" not in page.text


async def test_the_analysis_page_of_a_closed_collection_is_refused(
    guarded: Callable[..., Any],
) -> None:
    client = await guarded(excluding("sc_vault"))
    page = await client.get("/c/sc_vault/analysis")
    assert page.status_code in (403, 404)
    assert "closed-row" not in page.text


async def test_a_typed_join_into_a_closed_collection_is_refused(
    guarded: Callable[..., Any],
) -> None:
    client = await guarded(excluding("sc_vault"))
    page = await client.get(
        address("sc_parcels", "join|sc_vault|kind|secret_tag|left")
    )
    assert page.status_code == 200
    assert "closed-row" not in page.text
    assert "not a collection you can join" in page.text


# ------------------------------- the shown Python quotes a renamed field path


async def test_the_shown_python_quotes_a_path_stored_under_another_name(
    scratch_db: AsyncDatabase[Any], make_client: Callable[..., Any]
) -> None:
    await init_on(scratch_db, Crate)
    await scratch_db["sc_crates"].insert_one({"left": "a", "right": "b"})
    client = await make_client(AdminConfig(key=KEY), models=[Crate])
    page = await client.get(
        address("sc_crates", "filter|left|is|a") + "&view=python"
    )
    assert not alerts(page.text), alerts(page.text)
    raw = re.search(
        r'<pre[^>]*id="analysis-python"[^>]*>(.*?)</pre>',
        page.text,
        re.DOTALL,
    )
    assert raw is not None
    code = html.unescape(re.sub(r"<[^>]+>", "", raw.group(1)))
    assert "    .filter({'left': 'a'})" in code.splitlines()
    assert "Crate.left" not in code
