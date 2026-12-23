"""`link_rule=WriteRules.WRITE` on an insert inserts the linked documents that
are not stored and leaves the stored ones as they are: not replaced, not
saved, only linked. `save()` and `replace()` keep replacing."""

import asyncio
from datetime import UTC, datetime
from typing import Annotated
from uuid import UUID, uuid4

import pytest
from pydantic import ConfigDict, Field, ValidationError
from pymongo import AsyncMongoClient, ReadPreference, monitoring
from pymongo.errors import BulkWriteError, DuplicateKeyError

from beanie import Document
from beanie.actions import (
    Insert,
    Replace,
    Save,
    ValidateOnSave,
    after_event,
    before_event,
)
from beanie.bulk import BulkWriter
from beanie.exceptions import DocumentNotFoundError, NotSupportedError
from beanie.fields import (
    BackLink,
    DeleteRules,
    Indexed,
    Link,
    PydanticObjectId,
    WriteRules,
)
from beanie.settings import TimeSeriesConfig
from tests.support.database import (
    init,
    init_on,
    require_replica_set,
    scratch_database,
    server_dsn,
)

pytestmark = pytest.mark.feature

CALLS: list[str] = []
# the claimants whose after-insert hook ran
CLAIMED: list[str] = []


class Member(Document):
    name: Annotated[str, Indexed(unique=True)]
    role: str = "reader"

    class Settings:
        use_state_management = True

    @before_event(Insert)
    def note_before_insert(self):
        CALLS.append("before-insert")

    @after_event(Insert)
    def note_after_insert(self):
        CALLS.append("after-insert")

    @before_event(Save)
    def note_before_save(self):
        CALLS.append("before-save")

    @after_event(Save)
    def note_after_save(self):
        CALLS.append("after-save")

    @before_event(Replace)
    def note_before_replace(self):
        CALLS.append("before-replace")

    @after_event(Replace)
    def note_after_replace(self):
        CALLS.append("after-replace")


class Post(Document):
    title: str = ""
    author: Link[Member] | None = None
    reviewer: Link[Member] | None = None
    editors: list[Link[Member]] = Field(default_factory=list)


class Shelf(Document):
    label: str = ""
    post: Link[Post] | None = None


class Ledger(Document):
    total: int = 0

    class Settings:
        use_revision = True


class Invoice(Document):
    ledger: Link[Ledger]


class Country(Document):
    id: str
    title: str = ""


class Traveller(Document):
    home: Link[Country]


class Parcel(Document):
    id: UUID = Field(default_factory=uuid4)
    weight: int = 0


class Courier(Document):
    parcel: Link[Parcel]


class Writer(Document):
    name: str = ""
    novels: list[BackLink["Novel"]] = Field(
        default_factory=list, json_schema_extra={"original_field": "writer"}
    )


class Novel(Document):
    title: str = ""
    writer: Link[Writer] | None = None


class Prize(Document):
    winner: Link[Writer]


class Badge(Document):
    code: str = Field(max_length=3)

    class Settings:
        validate_on_save = True

    @before_event(ValidateOnSave)
    def note_validation(self):
        CALLS.append("validate")


class Wearer(Document):
    badge: Link[Badge]


class Locker(Document):
    claimant: str = ""

    @before_event(Insert)
    async def wait_for_the_other_claimants(self):
        # every contender has started before any of them writes
        await asyncio.sleep(0.2)

    @after_event(Insert)
    def note_claim(self):
        CLAIMED.append(self.claimant)


class Claim(Document):
    locker: Link[Locker]


class Stamp(Document):
    colour: str = Field(default="red", max_length=10)

    class Settings:
        use_revision = True
        use_state_management = True
        validate_on_save = True

    @before_event(ValidateOnSave)
    def note_validation(self):
        CALLS.append("validate")


class Letter(Document):
    stamp: Link[Stamp]


class Voucher(Document):
    id: UUID = Field(default_factory=uuid4)
    amount: int = 0

    class Settings:
        bson_encoders = {UUID: str}

    @before_event(Insert)
    def note_voucher(self):
        CALLS.append("voucher-insert")


class Purchase(Document):
    voucher: Link[Voucher]


class Seat(Document):
    holder: str = ""

    class Settings:
        use_state_management = True

    @after_event(Insert)
    def note_after_insert(self):
        CALLS.append("seat-after-insert")

    @before_event(Insert, Save)
    async def let_another_writer_win(self):
        # another client stores the same id after the call has started and
        # before this document is written
        if self.holder == "late":
            await self.get_pymongo_collection().insert_one(
                {"_id": self.id, "holder": "first"}
            )


class Ticket(Document):
    seat: Link[Seat]


@pytest.fixture(autouse=True)
def _clean_calls():
    CALLS.clear()
    CLAIMED.clear()
    yield
    CALLS.clear()
    CLAIMED.clear()


@pytest.fixture
async def database():
    async with init(
        Member,
        Post,
        Shelf,
        Ledger,
        Invoice,
        Country,
        Traveller,
        Parcel,
        Courier,
        Writer,
        Novel,
        Prize,
        Badge,
        Wearer,
        Locker,
        Claim,
        Stamp,
        Letter,
        Voucher,
        Purchase,
        Seat,
        Ticket,
    ) as database:
        yield database


async def stored_row(document: Document) -> dict:
    row = await document.get_pymongo_collection().find_one(
        {"_id": document.id}
    )
    assert row is not None
    return row


async def stored_member(name: str = "alice") -> tuple[Member, dict]:
    member = await Member(name=name, role="reader").insert()
    CALLS.clear()
    return member, await stored_row(member)


def forged(member: Member) -> Member:
    """What a request body with the id of a stored member gives."""
    return Member.model_validate(
        {"_id": member.id, "name": "eve", "role": "admin"}
    )


async def insert_plain(post: Post) -> None:
    await post.insert(link_rule=WriteRules.WRITE)


async def insert_create(post: Post) -> None:
    await post.create(link_rule=WriteRules.WRITE)


async def insert_one(post: Post) -> None:
    await Post.insert_one(post, link_rule=WriteRules.WRITE)


async def insert_many(post: Post) -> None:
    await Post.insert_many([post], link_rule=WriteRules.WRITE)


async def insert_with_writer(post: Post) -> None:
    async with BulkWriter() as writer:
        await post.insert(link_rule=WriteRules.WRITE, bulk_writer=writer)


async def insert_many_with_writer(post: Post) -> None:
    async with BulkWriter() as writer:
        await Post.insert_many(
            [post], link_rule=WriteRules.WRITE, bulk_writer=writer
        )


async def assert_the_stored_member_is_only_linked(insert) -> None:
    alice, before = await stored_member()
    post = Post.model_validate(
        {"author": {"_id": alice.id, "name": "eve", "role": "admin"}}
    )

    await insert(post)

    assert await stored_row(alice) == before
    assert await Member.all().count() == 1
    assert (await stored_row(post))["author"].id == alice.id


async def test_insert_leaves_a_stored_linked_document(database):
    await assert_the_stored_member_is_only_linked(insert_plain)


async def test_create_leaves_a_stored_linked_document(database):
    await assert_the_stored_member_is_only_linked(insert_create)


async def test_insert_one_leaves_a_stored_linked_document(database):
    await assert_the_stored_member_is_only_linked(insert_one)


async def test_insert_many_leaves_a_stored_linked_document(database):
    await assert_the_stored_member_is_only_linked(insert_many)


async def test_a_queued_insert_leaves_a_stored_linked_document(database):
    await assert_the_stored_member_is_only_linked(insert_with_writer)


async def test_a_queued_insert_many_leaves_a_stored_linked_document(database):
    await assert_the_stored_member_is_only_linked(insert_many_with_writer)


@pytest.mark.replica_set
async def test_insert_in_a_transaction_leaves_a_stored_linked_document(
    database,
):
    await require_replica_set(database.client)
    alice, before = await stored_member()
    post = Post(author=forged(alice))

    async with (
        database.client.start_session() as session,
        await session.start_transaction(),
    ):
        await post.insert(link_rule=WriteRules.WRITE, session=session)

    assert await stored_row(alice) == before
    assert (await stored_row(post))["author"].id == alice.id


@pytest.mark.replica_set
async def test_an_aborted_transaction_leaves_no_new_linked_document(database):
    await require_replica_set(database.client)
    post = Post(author=Member(id=PydanticObjectId(), name="carol"))

    async with (
        database.client.start_session() as session,
        await session.start_transaction(),
    ):
        await post.insert(link_rule=WriteRules.WRITE, session=session)
        await session.abort_transaction()

    assert await Member.all().count() == 0
    assert await Post.all().count() == 0


@pytest.mark.replica_set
async def test_a_linked_document_stored_in_the_same_transaction_is_left(
    database,
):
    await require_replica_set(database.client)
    alice = Member(name="alice")

    async with (
        database.client.start_session() as session,
        await session.start_transaction(),
    ):
        await alice.insert(session=session)
        CALLS.clear()
        await Post(author=forged(alice)).insert(
            link_rule=WriteRules.WRITE, session=session
        )

    assert (await stored_row(alice))["role"] == "reader"
    assert await Post.all().count() == 1
    assert CALLS == []


async def test_insert_runs_no_hook_of_a_stored_linked_document(database):
    alice, _ = await stored_member()

    await Post(author=forged(alice)).insert(link_rule=WriteRules.WRITE)

    assert CALLS == []


async def test_insert_many_runs_no_hook_of_a_stored_linked_document(database):
    alice, _ = await stored_member()

    await Post.insert_many(
        [Post(author=forged(alice))], link_rule=WriteRules.WRITE
    )

    assert CALLS == []


async def assert_no_hook_of_a_stored_linked_document(insert) -> None:
    alice, _ = await stored_member()

    await insert(Post(author=forged(alice)))

    assert CALLS == []


async def test_a_queued_insert_runs_no_hook_of_a_stored_linked_document(
    database,
):
    await assert_no_hook_of_a_stored_linked_document(insert_with_writer)


async def test_a_queued_insert_many_runs_no_hook_of_a_stored_linked_document(
    database,
):
    await assert_no_hook_of_a_stored_linked_document(insert_many_with_writer)


async def assert_a_stored_linked_document_is_not_validated(insert) -> None:
    badge = await Badge(code="abc").insert()
    before = await stored_row(badge)
    wearer = Wearer(badge=badge)
    # validation on save would refuse this value
    badge.code = "too long"
    CALLS.clear()

    await insert(wearer)

    assert CALLS == []
    assert await stored_row(badge) == before
    assert await Wearer.all().count() == 1


async def test_insert_does_not_validate_a_stored_linked_document(database):
    await assert_a_stored_linked_document_is_not_validated(
        lambda wearer: wearer.insert(link_rule=WriteRules.WRITE)
    )


async def test_insert_many_does_not_validate_a_stored_linked_document(
    database,
):
    await assert_a_stored_linked_document_is_not_validated(
        lambda wearer: Wearer.insert_many([wearer], link_rule=WriteRules.WRITE)
    )


async def assert_the_state_of_a_stored_linked_document_is_kept(insert) -> None:
    alice, _ = await stored_member()
    bob, _ = await stored_member("bob")
    attacker = forged(alice)
    changed = await Member.get(bob.id)
    changed.role = "admin"
    saved = dict(changed.beanie_state.saved_state)

    await insert(Post(author=attacker, reviewer=changed))

    assert attacker.beanie_state.saved_state is None
    assert dict(changed.beanie_state.saved_state) == saved
    assert changed.beanie_state.is_changed


async def test_insert_keeps_the_state_of_a_stored_linked_document(database):
    await assert_the_state_of_a_stored_linked_document_is_kept(insert_plain)


async def test_insert_many_keeps_the_state_of_a_stored_linked_document(
    database,
):
    await assert_the_state_of_a_stored_linked_document_is_kept(insert_many)


async def test_a_queued_insert_keeps_the_state_of_a_stored_linked_document(
    database,
):
    await assert_the_state_of_a_stored_linked_document_is_kept(
        insert_with_writer
    )


async def test_a_list_of_links_inserts_the_new_and_leaves_the_stored(
    database,
):
    alice, before = await stored_member()
    bob = Member(name="bob")

    await Post(editors=[forged(alice), bob]).insert(link_rule=WriteRules.WRITE)

    assert await stored_row(alice) == before
    assert (await stored_row(bob))["name"] == "bob"
    assert CALLS == ["before-insert", "after-insert"]


async def test_an_optional_link_inserts_the_new_and_leaves_the_stored(
    database,
):
    alice, before = await stored_member()
    bob = Member(name="bob")
    post = Post(author=bob, reviewer=forged(alice))

    await post.insert(link_rule=WriteRules.WRITE)

    assert await stored_row(alice) == before
    assert (await stored_row(bob))["name"] == "bob"
    row = await stored_row(post)
    assert (row["author"].id, row["reviewer"].id) == (bob.id, alice.id)


async def test_a_stored_document_below_a_new_one_is_left(database):
    alice, before = await stored_member()
    post = Post(title="new", author=forged(alice))

    await Shelf(post=post).insert(link_rule=WriteRules.WRITE)

    assert await stored_row(alice) == before
    assert (await stored_row(post))["author"].id == alice.id


async def test_links_below_a_stored_document_are_not_walked(database):
    alice, _ = await stored_member()
    post = await Post(title="old", author=alice).insert()
    before = await stored_row(post)
    changed = Post(id=post.id, title="changed", author=Member(name="new"))
    CALLS.clear()

    await Shelf(post=changed).insert(link_rule=WriteRules.WRITE)

    assert await stored_row(post) == before
    assert await Member.all().count() == 1
    assert CALLS == []


async def test_back_links_below_a_stored_document_are_not_walked(database):
    writer = await Writer(name="old").insert()
    changed = Writer(id=writer.id, novels=[Novel(title="new")])

    await Prize(winner=changed).insert(link_rule=WriteRules.WRITE)

    assert await Novel.all().count() == 0
    assert await Prize.all().count() == 1


async def assert_a_new_linked_document_is_inserted(insert) -> None:
    member = Member(id=PydanticObjectId(), name="carol", role="admin")

    await insert(Post(author=member))

    assert (await stored_row(member))["role"] == "admin"
    assert CALLS == ["before-insert", "after-insert"]


async def test_a_new_linked_document_with_its_own_id_is_inserted(database):
    await assert_a_new_linked_document_is_inserted(insert_plain)


async def test_a_queued_new_linked_document_with_its_own_id_is_inserted(
    database,
):
    await assert_a_new_linked_document_is_inserted(insert_with_writer)


async def test_a_stored_linked_document_with_a_string_id_is_left(database):
    country = await Country(id="nl", title="Netherlands").insert()

    await Traveller(home=Country(id="nl", title="changed")).insert(
        link_rule=WriteRules.WRITE
    )

    assert (await stored_row(country))["title"] == "Netherlands"


async def assert_an_inserted_link_is_saved_in_memory(insert) -> None:
    stamp = Stamp(id=PydanticObjectId())

    await insert(Letter(stamp=stamp))

    stored = await Stamp.get(stamp.id)
    assert stamp.beanie_revision_id is not None
    assert stamp.beanie_revision_id == stored.beanie_revision_id
    assert stamp.beanie_state.saved_state["colour"] == "red"
    assert not stamp.beanie_state.is_changed
    assert CALLS == ["validate"]


async def test_an_inserted_link_with_its_own_id_is_saved_in_memory(database):
    await assert_an_inserted_link_is_saved_in_memory(
        lambda letter: letter.insert(link_rule=WriteRules.WRITE)
    )


async def test_a_queued_inserted_link_with_its_own_id_is_saved_in_memory(
    database,
):
    async def insert(letter):
        async with BulkWriter() as writer:
            await letter.insert(link_rule=WriteRules.WRITE, bulk_writer=writer)

    await assert_an_inserted_link_is_saved_in_memory(insert)


async def test_a_new_linked_document_with_its_own_id_is_validated(database):
    stamp = Stamp(id=PydanticObjectId())
    letter = Letter(stamp=stamp)
    stamp.colour = "much too long"

    with pytest.raises(ValidationError):
        await letter.insert(link_rule=WriteRules.WRITE)

    assert await Stamp.all().count() == 0
    assert await Letter.all().count() == 0


async def test_a_queued_insert_does_not_validate_a_stored_linked_document(
    database,
):
    async def insert(wearer):
        async with BulkWriter() as writer:
            await wearer.insert(link_rule=WriteRules.WRITE, bulk_writer=writer)

    await assert_a_stored_linked_document_is_not_validated(insert)


async def test_two_queued_inserts_queue_a_shared_new_link_once(database):
    shared = PydanticObjectId()

    async with BulkWriter() as writer:
        for name in ("first", "second"):
            await Post(author=Member(id=shared, name=name)).insert(
                link_rule=WriteRules.WRITE, bulk_writer=writer
            )
        assert len(writer.operations) == 3

    assert (await Member.get(shared)).name == "first"


async def test_a_queued_insert_after_a_queued_save_adds_no_operation(
    database,
):
    member = Member(id=PydanticObjectId(), name="carol")

    async with BulkWriter() as writer:
        await Post(author=member).save(
            link_rule=WriteRules.WRITE, bulk_writer=writer
        )
        member.role = "admin"
        await Post(author=member).insert(
            link_rule=WriteRules.WRITE, bulk_writer=writer
        )
        assert len(writer.operations) == 3

    assert (await stored_row(member))["role"] == "reader"


async def test_a_queued_insert_after_a_queued_delete_stores_the_link_again(
    database,
):
    member = Member(id=PydanticObjectId(), name="carol")
    post = await Post(author=member).insert(link_rule=WriteRules.WRITE)
    await member.delete()

    async with BulkWriter() as writer:
        await post.delete(
            link_rule=DeleteRules.DELETE_LINKS, bulk_writer=writer
        )
        await Post(author=member).insert(
            link_rule=WriteRules.WRITE, bulk_writer=writer
        )

    assert await Member.all().count() == 1


async def test_a_stored_linked_document_with_a_uuid_id_is_left(database):
    parcel = await Parcel(weight=1).insert()

    await Courier(parcel=Parcel(id=parcel.id, weight=9)).insert(
        link_rule=WriteRules.WRITE
    )

    assert (await Parcel.get(parcel.id)).weight == 1


async def test_a_stored_linked_document_with_an_encoded_id_is_found(database):
    voucher = await Voucher(amount=1).insert()
    CALLS.clear()

    await Purchase(voucher=Voucher(id=voucher.id, amount=9)).insert(
        link_rule=WriteRules.WRITE
    )

    assert CALLS == []
    assert await Voucher.all().count() == 1


async def test_a_queued_insert_of_a_stored_owner_is_refused(database):
    post = await Post(title="old").insert()

    with pytest.raises(BulkWriteError):
        await insert_with_writer(Post(id=post.id, title="new"))

    assert (await Post.get(post.id)).title == "old"


async def test_a_stale_stored_linked_document_is_left_without_a_conflict(
    database,
):
    ledger = await Ledger(total=1).insert()
    stale = await Ledger.get(ledger.id)
    ledger.total = 2
    await ledger.save()
    before = await stored_row(ledger)
    held = stale.beanie_revision_id

    await Invoice(ledger=stale).insert(link_rule=WriteRules.WRITE)

    assert await stored_row(ledger) == before
    assert stale.beanie_revision_id == held


async def test_a_clash_of_a_stored_linked_document_with_another_row_is_no_error(
    database,
):
    alice, before = await stored_member()
    await stored_member("bob")

    await Post(author=Member(id=alice.id, name="bob")).insert(
        link_rule=WriteRules.WRITE
    )

    assert await stored_row(alice) == before


async def test_a_new_linked_document_that_breaks_a_unique_index_raises(
    database,
):
    await stored_member()
    post = Post(author=Member(id=PydanticObjectId(), name="alice"))

    with pytest.raises(DuplicateKeyError) as raised:
        await post.insert(link_rule=WriteRules.WRITE)

    assert "name" in raised.value.details["keyPattern"]
    assert await Member.all().count() == 1
    assert await Post.all().count() == 0


async def test_a_queued_new_linked_document_that_breaks_a_unique_index_raises(
    database,
):
    await stored_member()
    post = Post(author=Member(id=PydanticObjectId(), name="alice"))

    with pytest.raises(BulkWriteError) as raised:
        await insert_with_writer(post)

    assert "name" in raised.value.details["writeErrors"][0]["keyPattern"]
    assert await Member.all().count() == 1


async def test_a_row_stored_while_the_insert_runs_is_not_replaced(database):
    seat = Seat(id=PydanticObjectId(), holder="late")

    await Ticket(seat=seat).insert(link_rule=WriteRules.WRITE)

    assert (await stored_row(seat))["holder"] == "first"
    assert await Ticket.all().count() == 1
    assert "seat-after-insert" not in CALLS
    assert seat.beanie_state.saved_state is None


async def test_a_row_stored_before_the_commit_is_not_replaced(database):
    seat = Seat(id=PydanticObjectId(), holder="queued")

    async with BulkWriter() as writer:
        await Ticket(seat=seat).insert(
            link_rule=WriteRules.WRITE, bulk_writer=writer
        )
        await Seat.get_pymongo_collection().insert_one(
            {"_id": seat.id, "holder": "first"}
        )

    assert (await stored_row(seat))["holder"] == "first"
    assert await Ticket.all().count() == 1


async def test_of_concurrent_inserts_only_one_inserts_the_linked_document(
    database,
):
    shared = PydanticObjectId()

    await asyncio.gather(
        *(
            Claim(locker=Locker(id=shared, claimant=str(number))).insert(
                link_rule=WriteRules.WRITE
            )
            for number in range(10)
        )
    )

    assert len(CLAIMED) == 1
    assert (await Locker.get(shared)).claimant == CLAIMED[0]
    assert await Claim.all().count() == 10


async def test_insert_leaves_a_stored_back_linked_document(database):
    novel = await Novel(title="old").insert()
    before = await stored_row(novel)
    changed = Novel(id=novel.id, title="changed")

    await Writer(novels=[changed]).insert(link_rule=WriteRules.WRITE)

    assert await stored_row(novel) == before


async def test_insert_inserts_a_new_back_linked_document(database):
    novel = Novel(title="new")

    await Writer(novels=[novel]).insert(link_rule=WriteRules.WRITE)

    assert (await stored_row(novel))["title"] == "new"


async def test_save_still_replaces_a_stored_linked_document(database):
    alice, _ = await stored_member()

    await Post(author=forged(alice)).save(link_rule=WriteRules.WRITE)

    assert (await stored_row(alice))["role"] == "admin"


async def test_replace_still_replaces_a_stored_linked_document(database):
    alice, _ = await stored_member()
    post = await Post(author=alice).insert()

    post.author = forged(alice)
    await post.replace(link_rule=WriteRules.WRITE)

    assert (await stored_row(alice))["role"] == "admin"


async def test_a_queued_save_after_a_queued_insert_still_replaces(database):
    alice, _ = await stored_member()
    changed = forged(alice)

    async with BulkWriter() as writer:
        await Post(author=changed).insert(
            link_rule=WriteRules.WRITE, bulk_writer=writer
        )
        await Post(author=changed).save(
            link_rule=WriteRules.WRITE, bulk_writer=writer
        )

    assert (await stored_row(alice))["role"] == "admin"


class Reading(Document):
    taken_at: datetime = Field(default_factory=lambda: datetime.now(UTC))

    class Settings:
        timeseries = TimeSeriesConfig(time_field="taken_at")


class Sample(Document):
    reading: Link[Reading]


async def test_a_linked_time_series_document_with_an_id_is_refused():
    async with init(Reading, Sample):
        sample = Sample(reading=Reading(id=PydanticObjectId()))

        with pytest.raises(NotSupportedError) as raised:
            await sample.insert(link_rule=WriteRules.WRITE)

        assert "time-series" in str(raised.value)
        assert "Leave its id unset" in raised.value.beanie_hint
        assert await Sample.all().count() == 0


class Archive(Document):
    title: str = ""

    class Settings:
        use_soft_delete = True


class Loan(Document):
    archive: Link[Archive]


class Patron(Document):
    loans: list[BackLink["Card"]] = Field(
        default_factory=list, json_schema_extra={"original_field": "patron"}
    )


class Card(Document):
    patron: Link[Patron] | None = None

    class Settings:
        use_soft_delete = True


async def assert_a_marked_linked_document_is_refused(insert) -> None:
    async with init(Archive, Loan):
        archive = await Archive(title="old").insert()
        await archive.delete()
        before = await stored_row(archive)
        loan = Loan(archive=Archive(id=archive.id, title="forged"))

        with pytest.raises(DocumentNotFoundError, match="marked as deleted"):
            await insert(loan)

        assert await stored_row(archive) == before
        assert await Loan.all().count() == 0


async def test_insert_refuses_a_marked_linked_document():
    await assert_a_marked_linked_document_is_refused(
        lambda loan: loan.insert(link_rule=WriteRules.WRITE)
    )


async def test_insert_many_refuses_a_marked_linked_document():
    await assert_a_marked_linked_document_is_refused(
        lambda loan: Loan.insert_many([loan], link_rule=WriteRules.WRITE)
    )


async def test_a_queued_insert_refuses_a_marked_linked_document():
    async def insert(loan):
        async with BulkWriter() as writer:
            await loan.insert(link_rule=WriteRules.WRITE, bulk_writer=writer)

    await assert_a_marked_linked_document_is_refused(insert)


async def test_a_queued_insert_many_refuses_a_marked_linked_document():
    async def insert(loan):
        async with BulkWriter() as writer:
            await Loan.insert_many(
                [loan], link_rule=WriteRules.WRITE, bulk_writer=writer
            )

    await assert_a_marked_linked_document_is_refused(insert)


async def test_insert_refuses_a_marked_back_linked_document():
    async with init(Patron, Card):
        card = await Card().insert()
        await card.delete()

        with pytest.raises(DocumentNotFoundError, match="marked as deleted"):
            await Patron(loans=[Card(id=card.id)]).insert(
                link_rule=WriteRules.WRITE
            )

        assert await Patron.all().count() == 0


async def test_a_stored_linked_time_series_document_is_left():
    async with init(Reading, Sample):
        reading = await Reading().insert()

        await Sample(reading=Reading(id=reading.id)).insert(
            link_rule=WriteRules.WRITE
        )

        assert await Sample.all().count() == 1
        assert await Reading.all().count() == 1


class ReadPreferenceLog(monitoring.CommandListener):
    """The read preference of every `find` that reaches the server."""

    def __init__(self) -> None:
        self.modes: dict[str, str] = {}

    def started(self, event):
        if event.command_name == "find":
            preference = event.command.get("$readPreference", {})
            self.modes[event.command["find"]] = preference.get("mode", "")

    def succeeded(self, event):
        pass

    def failed(self, event):
        pass


@pytest.mark.replica_set
async def test_the_check_for_a_stored_link_reads_the_primary():
    log = ReadPreferenceLog()
    # a direct connection hides the preference, so the set is discovered
    dsn = server_dsn().replace(
        "directConnection=true", "directConnection=false"
    )
    async with (
        scratch_database() as scratch,
        AsyncMongoClient(
            dsn,
            event_listeners=[log],
            read_preference=ReadPreference.SECONDARY_PREFERRED,
        ) as client,
    ):
        await require_replica_set(client)
        await init_on(client[scratch.name], Member, Post)
        alice = await Member(name="alice").insert()
        await Member.find_one(Member.name == "alice")
        assert log.modes["Member"] == "secondaryPreferred"
        log.modes.clear()

        await Post(author=forged(alice)).insert(link_rule=WriteRules.WRITE)

        assert log.modes == {"Member": ""}


class Bag(Document):
    model_config = ConfigDict(extra="allow")


class Carrier(Document):
    bag: Link[Bag]


async def test_a_new_linked_document_keeps_a_key_with_a_dot():
    async with init(Bag, Carrier):
        bag = Bag(id=PydanticObjectId(), **{"a.b": 1})

        await Carrier(bag=bag).insert(link_rule=WriteRules.WRITE)

        assert (await stored_row(bag))["a.b"] == 1


async def test_a_queued_insert_refuses_a_key_it_cannot_keep():
    async with init(Bag, Carrier):
        bag = Bag(id=PydanticObjectId(), **{"a.b": 1})

        with pytest.raises(NotSupportedError, match=r"a\.b"):
            async with BulkWriter() as writer:
                await Carrier(bag=bag).insert(
                    link_rule=WriteRules.WRITE, bulk_writer=writer
                )

        assert await Bag.all().count() == 0


async def test_a_new_linked_document_keeps_an_empty_key():
    async with init(Bag, Carrier):
        bag = Bag.model_validate({"_id": PydanticObjectId(), "": 1})

        await Carrier(bag=bag).insert(link_rule=WriteRules.WRITE)

        assert (await stored_row(bag))[""] == 1


async def test_a_queued_insert_refuses_an_empty_key():
    async with init(Bag, Carrier):
        bag = Bag.model_validate({"_id": PydanticObjectId(), "": 1})

        with pytest.raises(NotSupportedError, match="key ''"):
            async with BulkWriter() as writer:
                await Carrier(bag=bag).insert(
                    link_rule=WriteRules.WRITE, bulk_writer=writer
                )

        assert await Bag.all().count() == 0


class Sack(Document):
    model_config = ConfigDict(extra="allow")

    label: Annotated[str, Indexed(unique=True)]


class Porter(Document):
    sack: Link[Sack]


async def test_a_clash_of_an_inserted_linked_document_names_its_id():
    async with init(Sack, Porter):
        await Sack(label="one").insert()
        sack = Sack(id=PydanticObjectId(), label="one", **{"a.b": 1})

        with pytest.raises(DuplicateKeyError) as caught:
            await Porter(sack=sack).insert(link_rule=WriteRules.WRITE)

        assert caught.value.document_id == sack.id


class Crate(Document):
    model_config = ConfigDict(extra="allow")

    id: UUID = Field(default_factory=uuid4)
    label: Annotated[str, Indexed(unique=True)]


class Dock(Document):
    crate: Link[Crate]


async def assert_a_clash_names_the_uuid_id(**extra) -> None:
    async with init(Crate, Dock):
        await Crate(label="one").insert()
        crate = Crate(id=uuid4(), label="one", **extra)

        with pytest.raises(DuplicateKeyError) as caught:
            await Dock(crate=crate).insert(link_rule=WriteRules.WRITE)

        assert caught.value.document_id == crate.id


async def test_a_clash_of_an_upserted_linked_document_names_its_uuid_id():
    await assert_a_clash_names_the_uuid_id()


async def test_a_clash_of_an_inserted_linked_document_names_its_uuid_id():
    await assert_a_clash_names_the_uuid_id(**{"a.b": 1})


async def test_a_new_linked_document_keeps_a_positional_operator_key():
    for key in ("$", "$[]", "$[x]"):
        async with init(Bag, Carrier):
            bag = Bag.model_validate({"_id": PydanticObjectId(), key: 1})

            await Carrier(bag=bag).insert(link_rule=WriteRules.WRITE)

            assert (await stored_row(bag))[key] == 1, key


async def test_a_queued_insert_refuses_a_positional_operator_key():
    for key in ("$", "$[]", "$[x]"):
        async with init(Bag, Carrier):
            bag = Bag.model_validate({"_id": PydanticObjectId(), key: 1})

            with pytest.raises(NotSupportedError, match="cannot be queued"):
                async with BulkWriter() as writer:
                    await Carrier(bag=bag).insert(
                        link_rule=WriteRules.WRITE, bulk_writer=writer
                    )

            assert await Bag.all().count() == 0, key
