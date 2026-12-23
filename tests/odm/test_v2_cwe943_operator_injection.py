import pytest
from pydantic import BaseModel, Field

from beanie import Document, init_beanie
from beanie.odm.operators.find.comparison import GT, NE, Eq


class Profile(BaseModel):
    role: str


class Account(Document):
    name: str
    token: str
    age: int
    profile: Profile

    class Settings:
        name = "cwe943_accounts"


class DollarPayload(BaseModel):
    ne_val: str = Field(alias="$ne")


@pytest.fixture
async def seeded_accounts(db):
    await init_beanie(database=db, document_models=[Account])
    await Account.delete_all()
    victim = await Account(
        name="victim",
        token="AAA-secret",
        age=40,
        profile=Profile(role="admin"),
    ).insert()
    alice = await Account(
        name="alice",
        token="BBB",
        age=30,
        profile=Profile(role="user"),
    ).insert()
    yield victim, alice
    await Account.delete_all()


async def test_cwe943_eq_refuses_operator_dict_on_scalar_fields(
    seeded_accounts,
):
    with pytest.raises(ValueError, match=r"\$ne"):
        await Account.find(Account.name == {"$ne": "victim"}).to_list()

    with pytest.raises(ValueError, match=r"\$ne"):
        await Account.find(Eq(Account.name, {"$ne": "alice"})).to_list()

    with pytest.raises(ValueError, match=r"\$gt"):
        await Account.find(Account.age == {"$gt": 35}).to_list()


async def test_cwe943_token_check_and_update_chain_refuse_operator_dict(
    seeded_accounts,
):
    victim, _ = seeded_accounts
    with pytest.raises(ValueError, match=r"\$ne"):
        await Account.find_one(
            Account.name == "victim",
            Account.token == {"$ne": "wrong"},
        )

    with pytest.raises(ValueError, match=r"\$ne"):
        await Account.find_one(
            Account.name == "victim",
            Account.token == {"$ne": "wrong"},
        ).set({Account.age: 99})

    reloaded = await Account.get(victim.id)
    assert reloaded is not None
    assert reloaded.age == 40


async def test_cwe943_comparison_operators_refuse_operator_dicts_and_models(
    seeded_accounts,
):
    with pytest.raises(ValueError, match=r"\$ne"):
        await Account.find(NE(Account.name, {"$ne": "alice"})).to_list()

    with pytest.raises(ValueError, match=r"\$gt"):
        await Account.find(GT(Account.age, {"$gt": 10})).to_list()

    payload = DollarPayload(**{"$ne": "wrong"})
    with pytest.raises(ValueError, match=r"\$ne"):
        await Account.find_one(Account.token == payload)


async def test_cwe943_literal_non_dollar_dict_still_matches(seeded_accounts):
    victim, _ = seeded_accounts
    found = await Account.find(Account.profile == {"role": "admin"}).to_list()
    assert [doc.id for doc in found] == [victim.id]
