"""The revision table of atomicity.md said that `find(...).update(...)` and
`update_all()` "do not change" the revision. They do: a write by query gives
every changed row a new revision (revision.md says so, and so does the code).
The table row and the run must agree."""

import pytest

from beanie import Document
from beanie.exceptions import RevisionConflictError
from tests.support.process import REPOSITORY

ATOMICITY = (REPOSITORY / "docs" / "odm" / "atomicity.md").read_text(
    encoding="utf8"
)


class Account(Document):
    owner: str
    balance: int

    class Settings:
        name = "doc_revision_table_query_update"
        use_revision = True


def _table_row() -> str:
    rows = [
        line
        for line in ATOMICITY.splitlines()
        if line.startswith("| `find(...).update(...)`") and "revision" in line
    ]
    assert len(rows) == 1
    return rows[0]


def test_the_table_row_says_the_rows_get_a_new_revision():
    row = _table_row()
    assert "do not change it" not in row
    assert "new revision" in row


@pytest.fixture
async def stale(fresh):
    await fresh(Account)
    return await Account(owner="Ann", balance=1).insert()


async def test_a_query_update_gives_the_row_a_new_revision(stale):
    await Account.find(Account.owner == "Ann").update({"$set": {"balance": 7}})
    stale.balance = 99
    with pytest.raises(RevisionConflictError):
        await stale.save()


async def test_update_all_gives_the_row_a_new_revision(stale):
    await Account.update_all({"$set": {"balance": 8}})
    stale.balance = 99
    with pytest.raises(RevisionConflictError):
        await stale.save()
