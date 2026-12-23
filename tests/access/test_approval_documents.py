"""The waiting list is a Beanie Document: the collection
`<service>_approvals`, one row for each person, and a damaged row is skipped
in the lists and named in the log, so one bad row never hides the others."""

from __future__ import annotations

import asyncio
import datetime as dt
import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Any

import pytest
from pydantic import ValidationError
from pymongo.asynchronous.database import AsyncDatabase

from beanie.exceptions import AccessError
from beanie.platform.access._approvals import (
    Approvals,
    Approver,
    Request,
    approvals_collection,
)
from tests.support.database import scratch_database

pytestmark = pytest.mark.feature

T0 = dt.datetime(2026, 12, 1, 9, 0, tzinfo=dt.UTC)
ANN = Approver(uid="u-ann", email="ann@corp.example")


@pytest.fixture
async def scratch_db() -> AsyncIterator[AsyncDatabase[Any]]:
    async with scratch_database("appr_docs") as database:
        yield database


def test_the_collection_is_named_after_the_service_collection() -> None:
    assert approvals_collection("_shop") == "_shop_approvals"


async def test_a_request_is_one_row_in_its_own_collection(
    scratch_db: AsyncDatabase[Any],
) -> None:
    approvals = Approvals(scratch_db, "_shop")
    asked = await approvals.request("google", "g-1", "a@x.example", now=T0)
    assert await scratch_db.list_collection_names() == ["_shop_approvals"]
    [row] = await scratch_db["_shop_approvals"].find({}).to_list()
    assert str(row["_id"]) == asked.id
    assert row["status"] == "waiting"
    assert "kind" not in row


async def test_a_damaged_row_is_skipped_in_the_lists_and_named(
    scratch_db: AsyncDatabase[Any], caplog: pytest.LogCaptureFixture
) -> None:
    approvals = Approvals(scratch_db, "_shop")
    await approvals.request("google", "g-1", "a@x.example", now=T0)
    bad = await scratch_db["_shop_approvals"].insert_many(
        [
            {"provider": "google", "subject": "g-2", "status": "waiting"},
            {
                "provider": "google",
                "subject": "g-3",
                "email": "c@x.example",
                "status": "waiting",
                "requested_at": T0,
                "stray": 1,
            },
        ]
    )
    with caplog.at_level(logging.WARNING, logger="beanie.platform.access"):
        waiting = await approvals.waiting(now=T0)
    assert [w.subject for w in waiting] == ["g-1"]
    for row_id in bad.inserted_ids:
        assert str(row_id) in caplog.text
    assert "c@x.example" not in caplog.text


async def test_a_damaged_row_of_one_person_is_an_error_for_that_person(
    scratch_db: AsyncDatabase[Any],
) -> None:
    await scratch_db["_shop_approvals"].insert_one(
        {"provider": "google", "subject": "g-2", "status": "waiting"}
    )
    with pytest.raises(AccessError) as refused:
        await Approvals(scratch_db, "_shop").state("google", "g-2", now=T0)
    assert refused.value.beanie_hint


async def test_a_subject_over_the_limit_is_refused_by_the_model(
    scratch_db: AsyncDatabase[Any],
) -> None:
    with pytest.raises(ValidationError):
        await Approvals(scratch_db, "_shop").request(
            "google", "g" * 257, "a@x.example", now=T0
        )
    assert await scratch_db.list_collection_names() == []


async def test_a_request_cannot_be_changed_after_it_is_read(
    scratch_db: AsyncDatabase[Any],
) -> None:
    asked = await Approvals(scratch_db, "_shop").request(
        "google", "g-1", "a@x.example", now=T0
    )
    with pytest.raises(ValidationError):
        asked.status = "active"


async def test_many_first_requests_of_one_person_at_once_leave_one_row(
    scratch_db: AsyncDatabase[Any],
) -> None:
    approvals = Approvals(scratch_db, "_shop")
    for round_ in range(3):
        asked = await asyncio.gather(
            *(
                approvals.request(
                    "google", f"g-{round_}", "a@x.example", now=T0
                )
                for _ in range(16)
            )
        )
        assert len({item.id for item in asked}) == 1
        assert (
            await scratch_db["_shop_approvals"].count_documents(
                {"subject": f"g-{round_}"}
            )
            == 1
        )


async def test_a_rejection_without_an_end_date_names_today_in_the_refusal(
    scratch_db: AsyncDatabase[Any],
) -> None:
    await scratch_db["_shop_approvals"].insert_one(
        {
            "provider": "google",
            "subject": "g-1",
            "email": "a@x.example",
            "status": "rejected",
            "requested_at": T0,
        }
    )
    with pytest.raises(AccessError) as refused:
        await Approvals(scratch_db, "_shop").request(
            "google", "g-1", "a@x.example", now=T0
        )
    assert "2026-12-01" in str(refused.value.beanie_hint)


async def test_a_request_that_is_gone_before_its_removal_is_not_reported(
    scratch_db: AsyncDatabase[Any],
) -> None:
    async def around(
        request: Request, delete: Callable[[], Awaitable[bool]]
    ) -> bool:
        assert await delete() is True
        return await delete()

    approvals = Approvals(scratch_db, "_shop", approval_days=1, around=around)
    await approvals.request("google", "g-1", "a@x.example", now=T0)
    assert await approvals.expire(now=T0 + dt.timedelta(days=2)) == []


async def test_only_an_existing_rejection_is_brought_back(
    scratch_db: AsyncDatabase[Any],
) -> None:
    approvals = Approvals(scratch_db, "_shop")
    asked = await approvals.request("google", "g-1", "a@x.example", now=T0)
    for request_id in ("0" * 24, asked.id):
        with pytest.raises(AccessError, match="not rejected"):
            await approvals.restore(request_id, ANN, now=T0)


async def test_requests_that_arrive_together_do_not_pass_the_waiting_cap(
    scratch_db: AsyncDatabase[Any],
) -> None:
    """The cap of the list holds when many people ask at once (audit S6-215):
    all of them used to see the count below the cap and all inserted."""
    approvals = Approvals(scratch_db, "_shop", max_waiting=3)
    answers = await asyncio.gather(
        *(
            approvals.request("google", f"g-{n}", f"p{n}@x.example", now=T0)
            for n in range(10)
        ),
        return_exceptions=True,
    )
    refused = [a for a in answers if isinstance(a, AccessError)]
    assert [a for a in answers if isinstance(a, BaseException)] == refused
    waiting = await scratch_db["_shop_approvals"].count_documents(
        {"status": "waiting"}
    )
    assert 1 <= waiting <= 3
    assert waiting + len(refused) == 10
    assert all("too many people wait" in a.message for a in refused)


async def test_processes_that_ask_together_keep_to_the_cap(
    scratch_db: AsyncDatabase[Any],
) -> None:
    """Every `Approvals` object stands for a process with its own lock, so
    all of them may count before any inserts. A row that finds the list over
    the cap takes itself back, so the cap holds (all may be refused)."""
    processes = [
        Approvals(scratch_db, "_shop", max_waiting=1) for _ in range(30)
    ]
    await asyncio.gather(
        *(
            process.request("google", f"g-{n}", f"p{n}@x.example", now=T0)
            for n, process in enumerate(processes)
        ),
        return_exceptions=True,
    )
    waiting = await scratch_db["_shop_approvals"].count_documents(
        {"status": "waiting"}
    )
    assert waiting <= 1, f"{waiting} rows wait under a cap of 1"


async def test_a_list_takes_requests_up_to_the_cap_and_refuses_the_next(
    scratch_db: AsyncDatabase[Any],
) -> None:
    approvals = Approvals(scratch_db, "_shop", max_waiting=2)
    await approvals.request("google", "g-1", "a@x.example", now=T0)
    await approvals.request("google", "g-2", "b@x.example", now=T0)
    with pytest.raises(AccessError, match="too many people wait"):
        await approvals.request("google", "g-3", "c@x.example", now=T0)
    waiting = await scratch_db["_shop_approvals"].count_documents(
        {"status": "waiting"}
    )
    assert waiting == 2
