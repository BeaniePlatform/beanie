"""The waiting list of new accounts: a person who signed in through a provider
waits with no rights until an approver approves or rejects. Time is passed
explicitly to every call.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Any

import pytest
from pymongo.asynchronous.database import AsyncDatabase

from beanie.exceptions import AccessError, BeanieError, JournalError
from beanie.platform.access._approvals import (
    ACTIVE,
    REJECTED,
    WAITING,
    Approvals,
    Approver,
    Request,
)
from tests.support.database import scratch_database

pytestmark = pytest.mark.feature

T0 = dt.datetime(2026, 12, 1, 9, 0, tzinfo=dt.UTC)
ANN = Approver(uid="u-ann", email="ann@corp.example")


def _later(**delta: float) -> dt.datetime:
    return T0 + dt.timedelta(**delta)


@pytest.fixture
async def approvals_db() -> AsyncIterator[
    tuple[Approvals, AsyncDatabase[Any]]
]:
    async with scratch_database("acc_appr") as db:
        yield Approvals(db), db


@pytest.fixture
def approvals(
    approvals_db: tuple[Approvals, AsyncDatabase[Any]],
) -> Approvals:
    return approvals_db[0]


async def _ask(
    approvals: Approvals,
    subject: str = "g-1",
    email: str = "new@corp.example",
    **options: Any,
) -> Request:
    return await approvals.request(
        "google", subject, email, now=options.pop("now", T0), **options
    )


# ------------------------------------------------------------- the request


async def test_a_request_waits_with_the_provider_and_the_email(
    approvals: Approvals,
) -> None:
    found = await _ask(approvals)
    assert found.status == WAITING
    assert (found.provider, found.subject, found.email) == (
        "google",
        "g-1",
        "new@corp.example",
    )
    assert found.requested_at == T0
    assert found.expires_at is None


async def test_the_same_person_asking_again_is_the_same_request(
    approvals: Approvals,
) -> None:
    first = await _ask(approvals)
    again = await _ask(approvals, now=_later(hours=1))
    assert again.id == first.id
    assert len(await approvals.waiting(now=_later(hours=1))) == 1


async def test_the_list_is_newest_first(approvals: Approvals) -> None:
    await _ask(approvals, "g-1", "a@x.example")
    await _ask(approvals, "g-2", "b@x.example", now=_later(minutes=5))
    names = [w.email for w in await approvals.waiting(now=_later(hours=1))]
    assert names == ["b@x.example", "a@x.example"]


async def test_a_state_tells_the_sign_in_side_where_a_person_stands(
    approvals: Approvals,
) -> None:
    assert await approvals.state("google", "g-1", now=T0) is None
    await _ask(approvals)
    assert await approvals.state("google", "g-1", now=T0) == WAITING
    assert await approvals.state("github", "g-1", now=T0) is None


# ------------------------------------------------------------------ limits


async def test_there_is_no_limit_unless_the_config_sets_one(
    approvals: Approvals,
) -> None:
    for number in range(150):
        await _ask(approvals, f"g-{number}", f"p{number}@x.example")
    assert len(await approvals.waiting(now=T0)) == 150


async def test_a_full_list_refuses_and_displaces_nobody() -> None:
    async with scratch_database("acc_appr_max") as db:
        approvals = Approvals(db, max_waiting=2)
        await _ask(approvals, "g-1", "a@x.example")
        await _ask(approvals, "g-2", "b@x.example")
        with pytest.raises(AccessError, match="try later") as refused:
            await _ask(approvals, "g-3", "c@x.example")
        assert refused.value.beanie_hint is not None
        assert "decide first" in refused.value.beanie_hint
        waiting = {w.subject for w in await approvals.waiting(now=T0)}
        assert waiting == {"g-1", "g-2"}


async def test_the_limit_is_per_provider() -> None:
    async with scratch_database("acc_appr_prov") as db:
        approvals = Approvals(db, max_waiting=1)
        await approvals.request("google", "g-1", "a@x.example", now=T0)
        await approvals.request("github", "h-1", "a@x.example", now=T0)
        with pytest.raises(AccessError, match="try later"):
            await approvals.request("google", "g-2", "b@x.example", now=T0)


async def test_a_person_already_waiting_is_not_refused_by_a_full_list() -> (
    None
):
    async with scratch_database("acc_appr_same") as db:
        approvals = Approvals(db, max_waiting=1)
        await _ask(approvals, "g-1", "a@x.example")
        again = await _ask(
            approvals, "g-1", "a@x.example", now=_later(hours=1)
        )
        assert again.subject == "g-1"


async def test_a_waiting_request_expires_after_approval_days() -> None:
    async with scratch_database("acc_appr_exp") as db:
        approvals = Approvals(db, approval_days=14)
        found = await _ask(approvals)
        assert found.expires_at == _later(days=14)
        assert len(await approvals.waiting(now=_later(days=13))) == 1
        assert await approvals.waiting(now=_later(days=15)) == []


async def test_an_expired_request_cannot_be_approved() -> None:
    async with scratch_database("acc_appr_exp2") as db:
        approvals = Approvals(db, approval_days=14)
        found = await _ask(approvals)
        with pytest.raises(AccessError, match="no one is waiting"):
            await approvals.approve(
                found.id, "viewer", ANN, now=_later(days=15)
            )


async def test_expiry_removes_the_record_and_says_which() -> None:
    async with scratch_database("acc_appr_exp3") as db:
        approvals = Approvals(db, approval_days=14)
        found = await _ask(approvals)
        gone = await approvals.expire(now=_later(days=15))
        assert [g.id for g in gone] == [found.id]
        assert await approvals.expire(now=_later(days=16)) == []
        assert (
            await approvals.state("google", "g-1", now=_later(days=16)) is None
        )


async def test_after_expiry_the_person_may_ask_again() -> None:
    async with scratch_database("acc_appr_exp4") as db:
        approvals = Approvals(db, approval_days=14)
        await _ask(approvals)
        fresh = await _ask(approvals, now=_later(days=20))
        assert fresh.status == WAITING
        assert fresh.requested_at == _later(days=20)


# -------------------------------------------------------------- the decision


async def test_approving_records_the_role_and_who_decided(
    approvals: Approvals,
) -> None:
    found = await _ask(approvals)
    done = await approvals.approve(
        found.id, "viewer", ANN, now=_later(hours=2)
    )
    assert done.status == ACTIVE
    assert done.role == "viewer"
    assert done.decided_by == "u-ann"
    assert done.decided_at == _later(hours=2)
    assert (
        await approvals.state("google", "g-1", now=_later(hours=3)) == ACTIVE
    )
    assert await approvals.waiting(now=_later(hours=3)) == []


async def test_a_decision_is_only_for_someone_who_waits(
    approvals: Approvals,
) -> None:
    found = await _ask(approvals)
    await approvals.approve(found.id, "viewer", ANN, now=T0)
    with pytest.raises(AccessError, match="no one is waiting"):
        await approvals.approve(found.id, "viewer", ANN, now=T0)
    with pytest.raises(AccessError, match="no one is waiting"):
        await approvals.reject(found.id, ANN, now=T0)


async def test_an_unknown_id_is_the_same_refusal(
    approvals: Approvals,
) -> None:
    with pytest.raises(AccessError, match="no one is waiting"):
        await approvals.approve("0" * 24, "viewer", ANN, now=T0)
    with pytest.raises(AccessError, match="no one is waiting"):
        await approvals.reject("not an id", ANN, now=T0)


async def test_nobody_approves_their_own_request_by_email(
    approvals: Approvals,
) -> None:
    found = await _ask(approvals, "g-9", "Ann@Corp.Example")
    with pytest.raises(AccessError, match="your own") as refused:
        await approvals.approve(found.id, "viewer", ANN, now=T0)
    assert refused.value.beanie_hint is not None
    assert "Another person" in refused.value.beanie_hint
    with pytest.raises(AccessError, match="your own"):
        await approvals.reject(found.id, ANN, now=T0)
    assert await approvals.state("google", "g-9", now=T0) == WAITING


async def test_nobody_approves_their_own_request_by_account_id(
    approvals: Approvals,
) -> None:
    found = await _ask(approvals, "g-9", "other@x.example", user_id="u-ann")
    with pytest.raises(AccessError, match="your own") as refused:
        await approvals.approve(found.id, "viewer", ANN, now=T0)
    assert refused.value.beanie_hint is not None
    assert "Another person" in refused.value.beanie_hint


async def test_another_approver_may_decide_the_same_request(
    approvals: Approvals,
) -> None:
    found = await _ask(approvals, "g-9", "ann@corp.example")
    bob = Approver(uid="u-bob", email="bob@corp.example")
    done = await approvals.approve(found.id, "viewer", bob, now=T0)
    assert done.status == ACTIVE


# ---------------------------------------------------------------- rejection


async def test_a_rejected_request_blocks_a_new_one_for_thirty_days(
    approvals: Approvals,
) -> None:
    found = await _ask(approvals)
    done = await approvals.reject(found.id, ANN, now=_later(hours=1))
    assert done.status == REJECTED
    assert done.decided_by == "u-ann"
    assert await approvals.waiting(now=_later(hours=2)) == []
    with pytest.raises(AccessError, match="rejected") as refused:
        await _ask(approvals, now=_later(days=29))
    assert refused.value.beanie_hint is not None
    assert "bring it back" in refused.value.beanie_hint
    assert (
        await approvals.state("google", "g-1", now=_later(days=29)) == REJECTED
    )


async def test_after_thirty_days_the_record_is_removed_and_the_person_may_ask(
    approvals: Approvals,
) -> None:
    found = await _ask(approvals)
    await approvals.reject(found.id, ANN, now=T0)
    gone = await approvals.expire(now=_later(days=31))
    assert [g.id for g in gone] == [found.id]
    assert await approvals.state("google", "g-1", now=_later(days=31)) is None
    again = await _ask(approvals, now=_later(days=31))
    assert again.status == WAITING


async def test_the_days_a_rejection_lasts_are_configurable() -> None:
    async with scratch_database("acc_appr_rej") as db:
        approvals = Approvals(db, rejected_days=7)
        found = await _ask(approvals)
        await approvals.reject(found.id, ANN, now=T0)
        with pytest.raises(AccessError, match="rejected"):
            await _ask(approvals, now=_later(days=6))
        assert (await _ask(approvals, now=_later(days=8))).status == WAITING


async def test_a_rejection_is_restored_to_waiting_by_a_decider(
    approvals: Approvals,
) -> None:
    found = await _ask(approvals)
    await approvals.reject(found.id, ANN, now=T0)
    bob = Approver(uid="u-bob", email="bob@corp.example")
    back = await approvals.restore(found.id, bob, now=_later(days=2))
    assert back.status == WAITING
    assert back.requested_at == _later(days=2)
    assert back.decided_by is None
    assert [w.id for w in await approvals.waiting(now=_later(days=2))] == [
        found.id
    ]


async def test_only_a_rejected_request_is_restored(
    approvals: Approvals,
) -> None:
    found = await _ask(approvals)
    with pytest.raises(AccessError, match="not rejected") as refused:
        await approvals.restore(found.id, ANN, now=T0)
    assert refused.value.beanie_hint is not None
    assert "rejected request" in refused.value.beanie_hint


async def test_restoring_your_own_rejected_request_is_refused(
    approvals: Approvals,
) -> None:
    found = await _ask(approvals, "g-9", "ann@corp.example")
    bob = Approver(uid="u-bob", email="bob@corp.example")
    await approvals.reject(found.id, bob, now=T0)
    with pytest.raises(AccessError, match="your own"):
        await approvals.restore(found.id, ANN, now=T0)


async def test_a_restore_into_a_full_list_is_refused() -> None:
    async with scratch_database("acc_appr_res") as db:
        approvals = Approvals(db, max_waiting=1)
        first = await _ask(approvals, "g-1", "a@x.example")
        await approvals.reject(first.id, ANN, now=T0)
        await _ask(approvals, "g-2", "b@x.example")
        with pytest.raises(AccessError, match="try later"):
            await approvals.restore(first.id, ANN, now=T0)


# ------------------------------------------------------------------ the rest


async def test_every_refusal_is_a_beanie_error(approvals: Approvals) -> None:
    with pytest.raises(BeanieError, match="no one is waiting") as refused:
        await approvals.approve("0" * 24, "viewer", ANN, now=T0)
    assert refused.value.beanie_hint is not None
    assert "reload" in refused.value.beanie_hint


async def test_nothing_secret_is_kept(
    approvals_db: tuple[Approvals, AsyncDatabase[Any]],
) -> None:
    approvals, db = approvals_db
    await _ask(approvals)
    stored = await db["_beanie_admin_approvals"].find_one({})
    assert stored is not None
    assert set(stored) <= {
        "_id",
        "provider",
        "subject",
        "email",
        "user_id",
        "status",
        "requested_at",
        "expires_at",
        "decided_at",
        "decided_by",
        "role",
        "blocked_until",
    }


# ------------------------------------------- expiry around a hook


async def test_expiry_goes_through_the_around_hook_before_it_deletes() -> None:
    async with scratch_database("acc_appr_hook") as db:
        seen: list[tuple[str, int]] = []

        async def around(
            request: Request, delete: Callable[[], Awaitable[bool]]
        ) -> bool:
            seen.append(
                (
                    request.email,
                    await db["_beanie_admin_approvals"].count_documents({}),
                )
            )
            return await delete()

        approvals = Approvals(db, approval_days=14, around=around)
        found = await _ask(approvals)
        gone = await approvals.expire(now=_later(days=15))
        assert [g.id for g in gone] == [found.id]
        assert seen == [(found.email, 1)]
        assert await db["_beanie_admin_approvals"].count_documents({}) == 0


async def test_a_hook_that_refuses_leaves_the_request_in_place() -> None:
    async with scratch_database("acc_appr_hook2") as db:

        def around(
            request: Request, delete: Callable[[], Awaitable[bool]]
        ) -> Awaitable[bool]:
            raise JournalError("the log is not writable")

        approvals = Approvals(db, approval_days=14, around=around)
        await _ask(approvals)
        assert await approvals.expire(now=_later(days=15)) == []
        assert await db["_beanie_admin_approvals"].count_documents({}) == 1
        assert await approvals.waiting(now=_later(days=15)) == []
        assert await db["_beanie_admin_approvals"].count_documents({}) == 1
