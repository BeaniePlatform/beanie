"""What a `Frame` returns for a `Sensitive[T]` field: a Frame is an analysis tool,
it returns plain data and does not hide the field, in a plain read, in a group,
and when the value is moved under a name that is not marked. The page
`docs/frame/sensitive.md` says the same; these tests keep the page and the
behavior equal."""

import pytest
from bson import Binary

from beanie import Document, agg
from beanie.fields import Sensitive
from beanie.queries import Frame
from tests.support.database import init

pytestmark = pytest.mark.feature

MASK = "[redacted]"  # the text an object shows for a sensitive field


class Account(Document):
    name: str = ""
    email: Sensitive[str]
    age: Sensitive[int] | None = None


@pytest.fixture
async def database():
    async with init(Account) as database:
        yield database


async def two_accounts() -> None:
    await Account(name="a", email="ann@example.com", age=30).insert()
    await Account(name="a", email="bob@example.com", age=12).insert()


async def test_a_plain_read_returns_the_value_not_the_mask(database):
    await two_accounts()
    rows = await Account.find().frame().sort("email").to_list()
    assert [r["email"] for r in rows] == ["ann@example.com", "bob@example.com"]
    assert MASK not in str(rows)


async def test_select_returns_the_value(database):
    await two_accounts()
    rows = await Account.find().frame().select("email").sort("email").to_list()
    assert [r["email"] for r in rows] == ["ann@example.com", "bob@example.com"]


async def test_a_copy_under_a_name_without_the_mark_is_the_value(database):
    await two_accounts()
    rows = await (
        Account.find()
        .frame()
        .with_columns(contact=Account.email)
        .select("contact")
        .sort("contact")
        .to_list()
    )
    assert [r["contact"] for r in rows] == [
        "ann@example.com",
        "bob@example.com",
    ]


async def test_a_group_key_is_the_value(database):
    await two_accounts()
    rows = await (
        Account.find()
        .frame()
        .group_by(Account.email)
        .agg(n=agg.Count())
        .sort("email")
        .to_list()
    )
    assert [r["email"] for r in rows] == ["ann@example.com", "bob@example.com"]


async def test_accumulators_return_the_values(database):
    await two_accounts()
    rows = await (
        Account.find()
        .frame()
        .group_by("name")
        .agg(
            first=agg.First(Account.email),
            biggest=agg.Max(Account.email),
            every=agg.Push(Account.email),
            total_age=agg.Sum(Account.age),
        )
        .to_list()
    )
    assert len(rows) == 1
    row = rows[0]
    assert row["first"] == "ann@example.com"
    assert row["biggest"] == "bob@example.com"
    assert sorted(row["every"]) == ["ann@example.com", "bob@example.com"]
    assert row["total_age"] == 42


async def test_a_stored_encrypted_value_comes_back_as_stored(database):
    # A value that the database holds encrypted (client-side field level
    # encryption, a Binary of subtype 6) is returned as the driver gives it:
    # Beanie neither decrypts it nor hides it. With auto decryption on, the
    # driver already gives the plain value; without the key, the Binary.
    stored = Binary(b"\x01ciphertext", 6)
    await database.database[Account.beanie_model.collection_name].insert_one(
        {"name": "z", "email": stored}
    )
    rows = await Account.find({"name": "z"}).frame().select("email").to_list()
    assert rows[0]["email"] == stored
    assert rows[0]["email"] != MASK


async def test_a_frame_built_from_the_model_returns_the_value(database):
    await Account(name="Ann", email="ann@example.com").insert()
    rows = await Frame(Account).to_list()
    assert rows[0]["email"] == "ann@example.com"
