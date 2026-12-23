"""End-to-end scenario from docs/odm/collection-schema.md through the public API:
initialize models with manage_schema=True, inspect the $jsonSchema validator on
the collection, verify valid writes pass and raw invalid writes are rejected by
MongoDB with code 121, and verify a class with Settings.manage_schema=False gets
no validator."""

from decimal import Decimal
from typing import Literal

import pytest
from pymongo.errors import WriteError

from beanie import Document
from tests.support.database import init

pytestmark = pytest.mark.scenario


class Account(Document):
    name: str
    age: int = 0
    balance: Decimal = Decimal("0.00")
    role: Literal["member", "admin"] = "member"


class AuditLog(Document):
    message: str

    class Settings:
        manage_schema = False


async def test_collection_schema_end_to_end_story() -> None:
    async with init(Account, AuditLog, manage_schema=True) as env:
        account_collection = Account.beanie_model.collection_name
        audit_collection = AuditLog.beanie_model.collection_name

        # Inspect validator metadata on the managed collection as documented
        account_info = [
            entry
            async for entry in await env.database.list_collections(
                filter={"name": account_collection}
            )
        ]
        assert len(account_info) == 1
        options = account_info[0]["options"]
        assert options["validationLevel"] == "moderate"
        assert options["validationAction"] == "error"
        json_schema = options["validator"]["$jsonSchema"]
        assert json_schema["bsonType"] == "object"
        assert json_schema["required"] == ["name"]
        assert json_schema["properties"]["age"] == {
            "bsonType": ["int", "long"]
        }
        assert json_schema["properties"]["balance"] == {"bsonType": "decimal"}
        assert json_schema["properties"]["role"] == {
            "enum": ["member", "admin"]
        }

        # Opt-out model has no validator attached
        audit_info = [
            entry
            async for entry in await env.database.list_collections(
                filter={"name": audit_collection}
            )
        ]
        assert not audit_info or "validator" not in audit_info[0].get(
            "options", {}
        )

        # Valid write through Beanie passes and reads back accurately
        saved = await Account(
            name="Ada",
            age=36,
            balance=Decimal("125.50"),
            role="admin",
        ).insert()
        loaded = await Account.get(saved.id)
        assert loaded is not None
        assert loaded.name == "Ada"
        assert loaded.age == 36
        assert loaded.balance == Decimal("125.50")
        assert loaded.role == "admin"

        # Raw invalid writes from another client are rejected by MongoDB (121)
        raw_accounts = Account.get_pymongo_collection()
        with pytest.raises(WriteError) as bad_age:
            await raw_accounts.insert_one({"name": "Bob", "age": "thirty"})
        assert bad_age.value.code == 121

        with pytest.raises(WriteError) as missing_name:
            await raw_accounts.insert_one({"age": 20})
        assert missing_name.value.code == 121

        with pytest.raises(WriteError) as bad_role:
            await raw_accounts.insert_one({"name": "Bob", "role": "guest"})
        assert bad_role.value.code == 121

        # Unmanaged collection accepts arbitrary raw writes
        raw_audit = await AuditLog.get_pymongo_collection().insert_one(
            {"message": 42}
        )
        assert raw_audit.inserted_id is not None
