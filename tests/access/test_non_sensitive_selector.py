"""The `Collections.NON_SENSITIVE` selector across sensitivity index, `effective()`,
`Policy`, and `DataService`.

`Collections.NON_SENSITIVE` selects every collection whose models hold no
`Sensitive[T]` field anywhere (own fields, nested models, links). Collections
with no model count as sensitive.
"""

from __future__ import annotations

import pytest
from pydantic import BaseModel

from beanie import Document
from beanie._modes import Mode
from beanie._rights import Right
from beanie._rights_patterns import Name
from beanie._sensitive import SensitivityIndex
from beanie.auth import TokenLimit
from beanie.exceptions import PolicyError
from beanie.fields import Link, Sensitive
from beanie.platform.access import AccessRole, Collections
from beanie.platform.access._policy import Policy
from beanie.platform.access._role import effective
from beanie.platform.access._service import DataService
from tests.support.database import init_on, scratch_database

pytestmark = pytest.mark.feature


class Product(Document):
    name: str

    class Settings:
        name = "products"


class Person(Document):
    pin: Sensitive[str]

    class Settings:
        name = "people"


class Order(Document):
    owner: Link[Person]

    class Settings:
        name = "orders"


class Note(Document):
    text: str

    class Settings:
        name = "notes"


def test_the_index_lists_the_collections_without_sensitive_data() -> None:
    index = SensitivityIndex.of([Product, Person, Order, Note])
    assert index.non_sensitive() == frozenset({"products", "notes"})


def test_a_model_that_gains_a_sensitive_field_leaves_the_set() -> None:
    class SecretPart(BaseModel):
        secret: Sensitive[str]

    class NoteWithSecret(Document):
        text: str
        inner: SecretPart

        class Settings:
            name = "notes"

    assert SensitivityIndex.of([NoteWithSecret]).non_sensitive() == frozenset()
    assert SensitivityIndex.of([Note]).non_sensitive() == frozenset({"notes"})


def test_the_policy_gives_non_sensitive_role_rights_to_free_collections() -> (
    None
):
    role = AccessRole(
        name="ns",
        mode=Mode.FULL,
        collections=Collections.NON_SENSITIVE,
        rights={Right.READ},
    )
    policy = Policy(
        mode=Mode.FULL,
        person=effective([role], non_sensitive=frozenset({"products"})),
    )
    assert Right.READ in policy.rights_of("products")
    assert policy.rights_of("people") == frozenset()
    assert policy.rights_of("unknown") == frozenset()


def test_without_a_known_collection_non_sensitive_holds_nothing() -> None:
    role = AccessRole(
        name="ns",
        mode=Mode.FULL,
        collections=Collections.NON_SENSITIVE,
        rights={Right.READ},
    )
    policy = Policy(mode=Mode.FULL, person=effective([role]))
    assert policy.rights_of("products") == frozenset()


def test_token_limit_narrows_a_non_sensitive_role() -> None:
    role = AccessRole(
        name="ns",
        mode=Mode.FULL,
        collections=Collections.NON_SENSITIVE,
        rights={Right.READ, Right.EDIT},
    )
    limit = TokenLimit(
        mode=Mode.READ_ONLY,
        rights={Right.READ},
        collections=(Name("products"),),
    )
    policy = Policy(
        mode=Mode.FULL,
        person=effective(
            [role], limit=limit, non_sensitive=frozenset({"products", "notes"})
        ),
    )
    assert Right.READ in policy.rights_of("products")
    assert Right.EDIT not in policy.rights_of("products")
    assert Right.READ not in policy.rights_of("notes")
    assert Right.READ not in policy.rights_of("people")


async def test_data_service_blocks_sensitive_collections_for_non_sensitive_role() -> (
    None
):
    async with scratch_database("acc_ns_svc") as db:
        await init_on(db, Product, Person, Order, Note)
        await db["products"].insert_one({"name": "widget"})
        await db["people"].insert_one({"pin": "1234"})
        index = SensitivityIndex.of([Product, Person, Order, Note])
        role = AccessRole(
            name="ns",
            mode=Mode.READ_ONLY,
            collections=Collections.NON_SENSITIVE,
            rights={Right.READ, Right.QUERY},
        )
        policy = Policy(
            mode=Mode.READ_ONLY,
            person=effective([role], non_sensitive=index.non_sensitive()),
        )
        service = DataService(
            db,
            policy,
            models={
                "products": Product,
                "people": Person,
                "orders": Order,
                "notes": Note,
            },
        )
        page = await service.find("products")
        assert len(page.documents) == 1
        with pytest.raises(PolicyError):
            await service.find("people")
