"""What a request for approval must be made of, and who may decide it: the
provider, the subject and the e-mail are checked when the request is written,
a missing e-mail does not make a request nobody can decide, and the same
person asking at the same moment is ONE request.
"""

from __future__ import annotations

import asyncio
import datetime as dt
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack
from typing import Any

import pytest
from pymongo import AsyncMongoClient
from pymongo.errors import DuplicateKeyError

from beanie.exceptions import AccessError
from beanie.platform.access._approvals import (
    ACTIVE,
    WAITING,
    Approvals,
    Approver,
)
from tests.support.database import (
    scratch_database,
    server_dsn,
    unique_database_name,
)
from tests.support.failpoint import failpoint, unique_app_name

pytestmark = pytest.mark.feature

T0 = dt.datetime(2026, 12, 1, 9, 0, tzinfo=dt.UTC)


@pytest.fixture
async def approvals() -> AsyncIterator[Approvals]:
    async with scratch_database("acc_appr_checks") as db:
        yield Approvals(db)


async def test_a_request_without_an_email_is_refused_with_a_hint(
    approvals: Approvals,
) -> None:
    email: Any = None
    with pytest.raises(AccessError) as refused:
        await approvals.request("google", "g-1", email, now=T0)
    assert refused.value.args[0] == (
        "an approval request needs an e-mail as text, or an empty text"
    )
    assert refused.value.beanie_hint == (
        "Pass an empty text when the provider gave no e-mail."
    )
    assert await approvals.waiting(now=T0) == []


@pytest.mark.parametrize(
    "provider, subject",
    [("", "g-1"), ("google", ""), (None, "g-1"), ("google", 7)],
)
async def test_a_request_without_a_provider_or_a_subject_is_refused(
    approvals: Approvals, provider: Any, subject: Any
) -> None:
    with pytest.raises(AccessError) as refused:
        await approvals.request(provider, subject, "new@corp.example", now=T0)
    assert refused.value.args[0] == (
        "an approval request needs a provider and a subject"
    )
    assert refused.value.beanie_hint == (
        "Pass the name of the provider and the id it gave the person."
    )
    assert await approvals.waiting(now=T0) == []


async def test_a_provider_without_an_email_makes_a_request_that_can_be_decided(
    approvals: Approvals,
) -> None:
    found = await approvals.request("github", "g-7", "", now=T0)
    assert found.email == ""
    decided = await approvals.approve(
        found.id, "viewer", Approver(uid="u-boss", email=""), now=T0
    )
    assert decided.status == ACTIVE
    assert decided.role == "viewer"


async def test_two_empty_emails_do_not_make_a_request_your_own(
    approvals: Approvals,
) -> None:
    found = await approvals.request("github", "g-7", "", now=T0)
    rejected = await approvals.reject(
        found.id, Approver(uid="u-boss", email=""), now=T0
    )
    assert rejected.decided_by == "u-boss"


async def test_the_same_person_asking_at_the_same_moment_is_one_request() -> (
    None
):
    """Ten clients of their own ask at once: nothing in the process can make
    them one, only a rule of the database does."""
    name = unique_database_name("acc_appr_race")
    async with AsyncExitStack() as stack:
        clients: list[AsyncMongoClient[Any]] = [
            await stack.enter_async_context(AsyncMongoClient(server_dsn()))
            for _ in range(10)
        ]
        try:
            asked = await asyncio.gather(
                *(
                    Approvals(client[name]).request(
                        "google", "g-1", "new@corp.example", now=T0
                    )
                    for client in clients
                )
            )
            assert len({item.id for item in asked}) == 1
            waiting = await Approvals(clients[0][name]).waiting(now=T0)
            assert [item.status for item in waiting] == [WAITING]
            assert waiting[0].id == asked[0].id
        finally:
            await clients[0].drop_database(name)


async def test_a_database_user_who_may_not_make_the_index_is_told_how() -> (
    None
):
    name = unique_database_name("acc_appr_index")
    client: AsyncMongoClient[Any]
    async with AsyncMongoClient(
        server_dsn(), appName=unique_app_name()
    ) as client:
        try:
            approvals = Approvals(client[name])
            async with failpoint(
                client,
                data={"failCommands": ["createIndexes"], "errorCode": 13},
            ):
                with pytest.raises(AccessError) as refused:
                    await approvals.request(
                        "google", "g-1", "new@corp.example", now=T0
                    )
            assert refused.value.args[0] == (
                "the approval list could not make its index: the database "
                "refused the request (Unauthorized, code 13)"
            )
            assert refused.value.beanie_hint == (
                "Look at the collection _beanie_admin_approvals: the database "
                "user needs the createIndex privilege on it, and it must "
                "hold no two requests of the same provider and subject."
            )
            assert await approvals.waiting(now=T0) == []
        finally:
            await client.drop_database(name)


async def test_another_unique_index_of_the_list_is_refused_not_retried_for_ever() -> (
    None
):
    async with scratch_database("acc_appr_unique") as db:
        await db["_beanie_admin_approvals"].create_index(
            [("email", 1)], unique=True
        )
        approvals = Approvals(db)
        await approvals.request("google", "g-1", "same@corp.example", now=T0)
        with pytest.raises(AccessError) as refused:
            # a retry for ever would never answer
            await asyncio.wait_for(
                approvals.request(
                    "google", "g-2", "same@corp.example", now=T0
                ),
                timeout=15,
            )
        assert refused.value.args[0] == (
            "the request could not be saved: the list holds another one "
            "with the same unique value"
        )
        assert refused.value.beanie_hint == (
            "Look at the unique indexes of the collection "
            "_beanie_admin_approvals: only (provider, subject) may be unique."
        )
        assert isinstance(refused.value.__cause__, DuplicateKeyError)
        assert [r.subject for r in await approvals.waiting(now=T0)] == ["g-1"]
