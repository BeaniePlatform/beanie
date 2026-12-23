"""Feature tests for notebook stores (collection and file) and panel persistence across restarts."""

from __future__ import annotations

import asyncio
import datetime
import json
import os
import random
import zlib
from pathlib import Path
from typing import Any

import pytest
from bson import Binary
from pymongo.asynchronous.database import AsyncDatabase

from beanie.exceptions import NotebookError
from beanie.notebook._limits import NotebookLimits
from beanie.platform.access._accounts import protected_collections
from beanie.platform.admin._notebook_store import (
    CollectionStore,
    FileStore,
    NotebookStore,
    StoredNotebook,
)
from beanie.platform.admin._notebooks import Notebooks
from tests.support.database import server_dsn

pytestmark = pytest.mark.feature

IPYNB: dict[str, Any] = {
    "nbformat": 4,
    "nbformat_minor": 5,
    "metadata": {"beanie": {"format_version": 1, "title": "A"}},
    "cells": [
        {
            "cell_type": "code",
            "id": "c1",
            "metadata": {},
            "source": "1 + 1",
            "execution_count": None,
            "outputs": [],
        }
    ],
}


@pytest.fixture(params=["collection", "files"])
def store(
    request: pytest.FixtureRequest,
    scratch_db: AsyncDatabase[Any],
    tmp_path: Path,
) -> NotebookStore:
    if request.param == "collection":
        return CollectionStore(scratch_db["_beanie_admin_notebooks"])
    return FileStore(tmp_path / "books")


def _small(store: NotebookStore, bytes_: int) -> NotebookStore:
    return store.with_limits(NotebookLimits(max_file_compressed=bytes_))


def _panel(store: NotebookStore) -> Notebooks:
    return Notebooks(server_dsn(), "db", [], store=store)


class RefusingStore:
    """Wrapper store that delegates normally until configured to fail save or delete."""

    def __init__(
        self,
        inner: NotebookStore,
        *,
        fail_save: NotebookError | None = None,
        fail_delete: NotebookError | None = None,
    ) -> None:
        self._inner = inner
        self.fail_save = fail_save
        self.fail_delete = fail_delete

    def with_limits(self, limits: NotebookLimits) -> RefusingStore:
        return RefusingStore(
            self._inner.with_limits(limits),
            fail_save=self.fail_save,
            fail_delete=self.fail_delete,
        )

    async def list_of(self, owner: str) -> Any:
        return await self._inner.list_of(owner)

    async def load(
        self, owner: str, notebook_id: str
    ) -> StoredNotebook | None:
        return await self._inner.load(owner, notebook_id)

    async def save(
        self,
        owner: str,
        notebook_id: str,
        title: str,
        ipynb: dict[str, Any],
        *,
        revision: int | None,
    ) -> StoredNotebook:
        if self.fail_save is not None:
            raise self.fail_save
        return await self._inner.save(
            owner, notebook_id, title, ipynb, revision=revision
        )

    async def delete(self, owner: str, notebook_id: str) -> bool:
        if self.fail_delete is not None:
            raise self.fail_delete
        return await self._inner.delete(owner, notebook_id)


# -- store contract (CollectionStore and FileStore) --------------------------


async def test_a_saved_notebook_is_loaded_the_way_it_was_saved(
    store: NotebookStore,
) -> None:
    saved = await store.save("ana", "nb1", "A", IPYNB, revision=None)
    assert saved.revision == 1
    got = await store.load("ana", "nb1")
    assert isinstance(got, StoredNotebook)
    assert (got.id, got.owner, got.title, got.revision) == (
        "nb1",
        "ana",
        "A",
        1,
    )
    assert got.ipynb["cells"] == IPYNB["cells"]


async def test_a_person_sees_only_their_own_notebooks(
    store: NotebookStore,
) -> None:
    await store.save("ana", "nb1", "A", IPYNB, revision=None)
    await store.save("bob", "nb2", "B", IPYNB, revision=None)
    assert [item.id for item in await store.list_of("ana")] == ["nb1"]
    assert await store.load("bob", "nb1") is None
    assert await store.delete("bob", "nb1") is False
    assert await store.load("ana", "nb1") is not None


async def test_a_second_save_needs_the_revision_it_read(
    store: NotebookStore,
) -> None:
    first = await store.save("ana", "nb1", "A", IPYNB, revision=None)
    second = await store.save(
        "ana", "nb1", "A2", IPYNB, revision=first.revision
    )
    assert second.revision == 2
    with pytest.raises(NotebookError) as caught:
        await store.save("ana", "nb1", "A3", IPYNB, revision=first.revision)
    assert caught.value.beanie_code == "conflict"
    assert "another browser" in str(caught.value)
    assert caught.value.beanie_hint
    loaded = await store.load("ana", "nb1")
    assert loaded is not None
    assert loaded.title == "A2"


async def test_a_new_notebook_does_not_overwrite_an_existing_one(
    store: NotebookStore,
) -> None:
    await store.save("ana", "nb1", "A", IPYNB, revision=None)
    with pytest.raises(NotebookError) as caught:
        await store.save("ana", "nb1", "B", IPYNB, revision=None)
    assert caught.value.beanie_code == "conflict"
    assert caught.value.beanie_hint
    loaded = await store.load("ana", "nb1")
    assert loaded is not None
    assert loaded.title == "A"


async def test_a_deleted_notebook_is_gone(store: NotebookStore) -> None:
    await store.save("ana", "nb1", "A", IPYNB, revision=None)
    assert await store.delete("ana", "nb1") is True
    assert await store.load("ana", "nb1") is None
    assert await store.list_of("ana") == []


async def test_a_file_over_the_ceiling_is_refused_and_the_old_one_stays(
    store: NotebookStore,
) -> None:
    await store.save("ana", "nb1", "A", IPYNB, revision=None)
    noisy = json.loads(json.dumps(IPYNB))
    noise = random.Random(7)
    noisy["cells"][0]["source"] = "".join(
        chr(33 + noise.randrange(90)) for _ in range(20_000)
    )
    tight = _small(store, 2_000)
    with pytest.raises(NotebookError) as caught:
        await tight.save("ana", "nb1", "A", noisy, revision=1)
    assert caught.value.beanie_code == "notebook_size"
    assert "2000" in str(caught.value) or "2,000" in str(caught.value)
    assert caught.value.beanie_hint
    loaded = await store.load("ana", "nb1")
    assert loaded is not None
    assert loaded.ipynb["cells"] == IPYNB["cells"]


async def test_the_listing_says_the_size_of_each_notebook(
    store: NotebookStore,
) -> None:
    await store.save("ana", "nb1", "A", IPYNB, revision=None)
    (item,) = await store.list_of("ana")
    assert (item.title, item.revision) == ("A", 1)
    assert item.size > 0


async def test_the_card_holds_the_compressed_file_and_no_cells(
    scratch_db: AsyncDatabase[Any],
) -> None:
    store = CollectionStore(scratch_db["_beanie_admin_notebooks"])
    await store.save("ana", "nb1", "A", IPYNB, revision=None)
    raw = await scratch_db["_beanie_admin_notebooks"].find_one({"_id": "nb1"})
    assert raw is not None
    assert "cells" not in raw
    assert raw["owner"] == "ana"
    assert (
        json.loads(zlib.decompress(bytes(raw["body"])))["cells"]
        == IPYNB["cells"]
    )


async def test_the_file_store_writes_a_valid_ipynb_a_person_can_open(
    tmp_path: Path,
) -> None:
    store = FileStore(tmp_path / "books")
    await store.save("ana", "nb1", "A", IPYNB, revision=None)
    (path,) = list((tmp_path / "books").rglob("*.ipynb"))
    file = json.loads(path.read_text(encoding="utf-8"))
    assert file["nbformat"] == 4
    assert file["cells"][0]["source"] == "1 + 1"


@pytest.mark.parametrize("owner", ["../x", "a/b", "", "a\\b", "x" * 300])
async def test_the_file_store_refuses_an_owner_that_is_a_path(
    tmp_path: Path, owner: str
) -> None:
    store = FileStore(tmp_path / "books")
    with pytest.raises(NotebookError) as caught:
        await store.save(owner, "nb1", "A", IPYNB, revision=None)
    assert caught.value.beanie_code == "notebook_name"
    assert str(caught.value)
    assert caught.value.beanie_hint


@pytest.mark.parametrize("notebook", ["../x", "a/b", "", "a.b", "x" * 300])
async def test_the_file_store_refuses_a_notebook_id_that_is_a_path(
    tmp_path: Path, notebook: str
) -> None:
    store = FileStore(tmp_path / "books")
    with pytest.raises(NotebookError) as caught:
        await store.save("ana", notebook, "A", IPYNB, revision=None)
    assert caught.value.beanie_code == "notebook_name"
    assert str(caught.value)
    assert caught.value.beanie_hint
    assert await store.load("ana", notebook) is None


def test_the_cards_of_the_notebooks_are_closed_to_agents_and_cells() -> None:
    names = protected_collections("_beanie_admin")
    assert "_beanie_admin_notebooks" in names
    assert "_beanie_admin_users" in names


async def test_a_card_that_is_not_a_notebook_is_said_not_guessed(
    scratch_db: AsyncDatabase[Any],
) -> None:
    cards = scratch_db["_beanie_admin_notebooks"]
    store = CollectionStore(cards)
    for name, body in {
        "garbage": b"not zlib",
        "list": zlib.compress(b"[1, 2]"),
        "bomb": zlib.compress(b" " * 5_000),
    }.items():
        await cards.insert_one(
            {
                "_id": name,
                "owner": "ana",
                "title": name,
                "body": Binary(body),
                "revision": 1,
                "updated": datetime.datetime.now(datetime.UTC),
            }
        )
    bounded = store.with_limits(NotebookLimits(max_upload=1_024 * 1_024))
    for name in ("garbage", "list"):
        with pytest.raises(NotebookError) as caught:
            await bounded.load("ana", name)
        assert caught.value.beanie_code == "notebook_stored"
        assert caught.value.beanie_hint
    tiny = CollectionStore(cards, NotebookLimits(max_upload=1))
    with pytest.raises(NotebookError) as bomb_err:
        await tiny.load("ana", "bomb")
    assert bomb_err.value.beanie_code == "notebook_stored"
    assert bomb_err.value.beanie_hint


async def test_a_damaged_file_is_said_not_guessed(tmp_path: Path) -> None:
    store = FileStore(tmp_path / "books")
    await store.save("ana", "nb1", "A", IPYNB, revision=None)
    (path,) = list((tmp_path / "books").rglob("nb1.ipynb"))
    path.write_text("{ not json", encoding="utf-8")
    with pytest.raises(NotebookError) as caught:
        await store.load("ana", "nb1")
    assert caught.value.beanie_code == "notebook_stored"
    assert caught.value.beanie_hint
    path.write_text("[1]", encoding="utf-8")
    with pytest.raises(NotebookError) as list_err:
        await store.load("ana", "nb1")
    assert list_err.value.beanie_code == "notebook_stored"
    assert list_err.value.beanie_hint


async def test_the_file_store_lists_newest_first_and_ignores_other_owners(
    tmp_path: Path,
) -> None:
    store = FileStore(tmp_path / "books")
    await store.save("ana", "old", "Old", IPYNB, revision=None)
    await store.save("bob", "other", "Other", IPYNB, revision=None)
    await store.save("ana", "new", "New", IPYNB, revision=None)

    old = tmp_path / "books" / "ana" / "old.ipynb"
    os.utime(old, (1, 1))
    assert [item.id for item in await store.list_of("ana")] == ["new", "old"]
    assert await store.list_of("../x") == []


async def test_a_notebook_that_is_small_packed_but_huge_unpacked_is_refused(
    store: NotebookStore,
) -> None:
    big = json.loads(json.dumps(IPYNB))
    big["cells"][0]["source"] = "a" * 5_000
    tight = store.with_limits(NotebookLimits(max_upload=1_000))
    with pytest.raises(NotebookError) as caught:
        await tight.save("ana", "nb1", "A", big, revision=None)
    assert caught.value.beanie_code == "notebook_size"
    assert "max_upload" in str(caught.value)
    assert caught.value.beanie_hint
    assert await store.load("ana", "nb1") is None


async def test_an_email_is_a_good_owner_and_a_newline_is_not(
    tmp_path: Path,
) -> None:
    store = FileStore(tmp_path / "books")
    await store.save("ana@x.org", "nb1", "A", IPYNB, revision=None)
    loaded = await store.load("ana@x.org", "nb1")
    assert loaded is not None
    assert loaded.title == "A"
    assert await store.load("ana\n", "nb1") is None
    assert await store.load("ana@x.org", "nb1\n") is None


@pytest.mark.parametrize(
    "text",
    [
        "{}",
        '{"metadata": 5, "cells": []}',
        '{"metadata": {"beanie": 5}, "cells": []}',
        '{"metadata": {"beanie": {"revision": "x"}}, "cells": []}',
        '{"metadata": {"beanie": {"revision": true}}, "cells": []}',
        '{"metadata": {}, "cells": 3}',
    ],
)
async def test_a_file_that_other_software_wrote_wrongly_is_said_not_crashed(
    tmp_path: Path, text: str
) -> None:
    store = FileStore(tmp_path / "books")
    await store.save("ana", "nb1", "A", IPYNB, revision=None)
    (path,) = list((tmp_path / "books").rglob("nb1.ipynb"))
    path.write_text(text, encoding="utf-8")
    if text == "{}":
        loaded = await store.load("ana", "nb1")
        assert loaded is not None
        assert loaded.revision == 1
        return
    with pytest.raises(NotebookError) as caught:
        await store.load("ana", "nb1")
    assert caught.value.beanie_code == "notebook_stored"
    assert caught.value.beanie_hint


async def test_the_list_shows_a_damaged_file_and_skips_foreign_names(
    tmp_path: Path,
) -> None:
    store = FileStore(tmp_path / "books")
    await store.save("ana", "good", "Good", IPYNB, revision=None)
    await store.save("ana", "bad", "Bad", IPYNB, revision=None)
    folder = tmp_path / "books" / "ana"
    (folder / "bad.ipynb").write_text("{ no", encoding="utf-8")
    (folder / "a.b.ipynb").write_text("{}", encoding="utf-8")
    (folder / "notes.txt").write_text("x", encoding="utf-8")
    items = {item.id: item for item in await store.list_of("ana")}
    assert set(items) == {"good", "bad"}
    assert "damaged" in items["bad"].title
    assert await store.delete("ana", "bad") is True


async def test_the_written_file_is_readable_by_others_and_has_unix_newlines(
    tmp_path: Path,
) -> None:
    store = FileStore(tmp_path / "books")
    await store.save("ana", "nb1", "A", IPYNB, revision=None)
    (path,) = list((tmp_path / "books").rglob("nb1.ipynb"))
    assert (path.stat().st_mode & 0o777) == 0o644
    assert b"\r" not in path.read_bytes()


async def test_a_folder_that_cannot_be_written_is_said(tmp_path: Path) -> None:
    blocker = tmp_path / "books"
    blocker.write_text("a file where the folder should be", encoding="utf-8")
    store = FileStore(blocker)
    with pytest.raises(NotebookError) as caught:
        await store.save("ana", "nb1", "A", IPYNB, revision=None)
    assert caught.value.beanie_code == "notebook_write"
    assert caught.value.beanie_hint


async def test_two_saves_of_the_same_revision_at_once_only_one_wins(
    store: NotebookStore,
) -> None:
    await store.save("ana", "nb1", "A", IPYNB, revision=None)
    results = await asyncio.gather(
        *(
            store.save("ana", "nb1", f"T{n}", IPYNB, revision=1)
            for n in range(6)
        ),
        return_exceptions=True,
    )
    wins = [r for r in results if not isinstance(r, Exception)]
    assert len(wins) == 1
    assert all(
        getattr(r, "beanie_code", "") == "conflict"
        for r in results
        if isinstance(r, Exception)
    )


async def test_an_id_of_another_owner_is_a_conflict_not_an_overwrite(
    scratch_db: AsyncDatabase[Any],
) -> None:
    store = CollectionStore(scratch_db["_beanie_admin_notebooks"])
    await store.save("ana", "nb1", "A", IPYNB, revision=None)
    with pytest.raises(NotebookError) as caught:
        await store.save("bob", "nb1", "B", IPYNB, revision=None)
    assert caught.value.beanie_code == "conflict"
    assert caught.value.beanie_hint
    loaded = await store.load("ana", "nb1")
    assert loaded is not None
    assert loaded.title == "A"


async def test_a_file_that_cannot_be_read_is_said_not_a_server_error(
    tmp_path: Path,
) -> None:
    store = FileStore(tmp_path / "books")
    await store.save("ana", "nb1", "A", IPYNB, revision=None)
    (path,) = list((tmp_path / "books").rglob("nb1.ipynb"))
    os.chmod(path, 0)
    try:
        if hasattr(os, "geteuid") and os.geteuid() == 0:
            pytest.skip("root can read files with mode 0")
        with pytest.raises(NotebookError) as caught:
            await store.load("ana", "nb1")
        assert caught.value.beanie_code == "notebook_read"
        assert caught.value.beanie_hint
        (item,) = await store.list_of("ana")
        assert "damaged" in item.title
        os.chmod(path.parent, 0o500)
        with pytest.raises(NotebookError) as refused:
            await store.delete("ana", "nb1")
        assert refused.value.beanie_code == "notebook_write"
        assert refused.value.beanie_hint
    finally:
        os.chmod(path.parent, 0o700)
        os.chmod(path, 0o644)


async def test_the_folders_of_the_notebooks_are_for_their_owner_only(
    tmp_path: Path,
) -> None:
    store = FileStore(tmp_path / "books")
    await store.save("ana", "nb1", "A", IPYNB, revision=None)
    assert ((tmp_path / "books").stat().st_mode & 0o777) == 0o700
    assert ((tmp_path / "books" / "ana").stat().st_mode & 0o777) == 0o700


# -- panel persistence across restarts ---------------------------------------


async def test_a_notebook_is_there_after_the_panel_restarts(
    store: NotebookStore,
) -> None:
    first = _panel(store)
    book = first.create("ana", "Sales")
    book.set_code(book.cells[0].id, "1 + 1")
    text = book.add_cell(None, "text")
    book.set_code(text.id, "# Notes")
    await first.save(book)

    second = _panel(store)
    assert second.of("ana") == []
    await second.load_owner("ana")
    (again,) = second.of("ana")
    assert again.id == book.id
    assert again.title == "Sales"
    assert [(c.kind, c.code) for c in again.cells] == [
        ("code", "1 + 1"),
        ("text", "# Notes"),
    ]
    assert again.started is False


async def test_a_person_loads_only_their_own_notebooks(
    store: NotebookStore,
) -> None:
    first = _panel(store)
    await first.save(first.create("ana", "A"))
    await first.save(first.create("bob", "B"))
    second = _panel(store)
    await second.load_owner("ana")
    assert [b.title for b in second.of("ana")] == ["A"]
    assert second.of("bob") == []


async def test_loading_twice_does_not_make_a_second_copy(
    store: NotebookStore,
) -> None:
    first = _panel(store)
    await first.save(first.create("ana", "A"))
    second = _panel(store)
    await second.load_owner("ana")
    (one,) = second.of("ana")
    await second.load_owner("ana")
    assert second.of("ana") == [one]


async def test_a_deleted_notebook_is_deleted_from_the_store(
    store: NotebookStore,
) -> None:
    first = _panel(store)
    book = first.create("ana", "A")
    await first.save(book)
    await first.delete("ana", book.id)
    second = _panel(store)
    await second.load_owner("ana")
    assert second.of("ana") == []


async def test_the_stored_file_has_no_setup_cell_and_no_export_note(
    store: NotebookStore,
) -> None:
    first = _panel(store)
    book = first.create("ana", "A")
    book.set_code(book.cells[0].id, "x = 1")
    await first.save(book)
    stored = await store.load("ana", book.id)
    assert stored is not None
    sources = ["".join(c["source"]) for c in stored.ipynb["cells"]]
    assert sources == ["x = 1"]
    assert "kernelspec" not in stored.ipynb["metadata"]
    assert stored.ipynb["metadata"]["beanie"]["title"] == "A"


async def test_the_results_of_the_cells_are_not_stored_without_a_policy(
    store: NotebookStore,
) -> None:
    first = _panel(store)
    book = first.create("ana", "A")
    cell = book.cells[0]
    book.set_code(cell.id, "customers")
    cell.outputs = [{"type": "text", "text": "secret@example.com"}]
    cell.status = "ok"
    await first.save(book)
    stored = await store.load("ana", book.id)
    assert stored is not None
    assert "secret@example.com" not in json.dumps(stored.ipynb)
    assert stored.ipynb["cells"][0]["outputs"] == []


async def test_an_unknown_part_of_the_metadata_survives_a_restart(
    store: NotebookStore,
) -> None:
    first = _panel(store)
    book = first.create("ana", "A")
    book.metadata = {"colab": {"name": "x"}, "beanie": {"mine": 1}}
    await first.save(book)
    second = _panel(store)
    await second.load_owner("ana")
    (again,) = second.of("ana")
    assert again.metadata["colab"] == {"name": "x"}
    assert again.metadata["beanie"]["mine"] == 1


async def test_a_change_made_elsewhere_is_said_not_overwritten(
    store: NotebookStore,
) -> None:
    first = _panel(store)
    book = first.create("ana", "A")
    await first.save(book)
    other = _panel(store)
    await other.load_owner("ana")
    (theirs,) = other.of("ana")
    theirs.set_code(theirs.cells[0].id, "from the other browser")
    await other.save(theirs)
    book.set_code(book.cells[0].id, "mine")
    with pytest.raises(NotebookError) as caught:
        await first.save(book)
    assert caught.value.beanie_code == "conflict"
    assert caught.value.beanie_hint
    stored = await store.load("ana", book.id)
    assert stored is not None
    assert (
        "".join(stored.ipynb["cells"][0]["source"]) == "from the other browser"
    )


async def test_two_saves_at_once_do_not_fight_each_other(
    store: NotebookStore,
) -> None:
    first = _panel(store)
    book = first.create("ana", "A")
    await first.save(book)
    await asyncio.gather(*(first.save(book) for _ in range(5)))
    stored = await store.load("ana", book.id)
    assert stored is not None
    assert stored.revision == 6


async def test_a_panel_without_a_store_keeps_working_in_memory() -> None:
    books = Notebooks(server_dsn(), "db", [])
    book = books.create("ana", "A")
    await books.save(book)
    await books.load_owner("ana")
    assert books.of("ana") == [book]


async def test_after_a_conflict_the_book_is_read_again_and_can_be_saved(
    store: NotebookStore,
) -> None:
    first = _panel(store)
    book = first.create("ana", "A")
    await first.save(book)
    other = _panel(store)
    await other.load_owner("ana")
    (theirs,) = other.of("ana")
    theirs.set_code(theirs.cells[0].id, "theirs")
    await other.save(theirs)
    book.set_code(book.cells[0].id, "mine")
    with pytest.raises(NotebookError) as caught:
        await first.save(book)
    assert caught.value.beanie_code == "conflict"
    assert caught.value.beanie_hint
    await first.load_owner("ana")
    (again,) = first.of("ana")
    assert again is book
    assert again.cells[0].code == "theirs"
    again.set_code(again.cells[0].id, "mine, after reading theirs")
    await first.save(again)
    stored = await store.load("ana", book.id)
    assert stored is not None
    assert "".join(stored.ipynb["cells"][0]["source"]).startswith(
        "mine, after"
    )


async def test_a_notebook_made_in_another_process_is_seen_at_the_next_call(
    store: NotebookStore,
) -> None:
    first = _panel(store)
    await first.load_owner("ana")
    other = _panel(store)
    await other.save(other.create("ana", "Made elsewhere"))
    await first.load_owner("ana")
    assert [b.title for b in first.of("ana")] == ["Made elsewhere"]


async def test_one_damaged_notebook_does_not_hide_the_others_and_can_be_deleted(
    tmp_path: Path,
) -> None:
    store = FileStore(tmp_path / "books")
    first = _panel(store)
    await first.save(first.create("ana", "Good"))
    bad = first.create("ana", "Bad")
    await first.save(bad)
    (tmp_path / "books" / "ana" / f"{bad.id}.ipynb").write_text(
        "{ no", encoding="utf-8"
    )
    second = _panel(store)
    await second.load_owner("ana")
    assert [b.title for b in second.of("ana")] == ["Good"]
    assert [item.id for item in second.broken("ana")] == [bad.id]
    await second.delete("ana", bad.id)
    assert second.broken("ana") == []
    third = _panel(store)
    await third.load_owner("ana")
    assert third.broken("ana") == []


async def test_stored_notebooks_over_the_old_limit_are_all_loaded(
    store: NotebookStore,
) -> None:
    first = Notebooks(server_dsn(), "db", [], store=store)
    for number in range(5):
        await first.save(first.create("ana", f"N{number}"))
    tight = Notebooks(
        server_dsn(),
        "db",
        [],
        store=store,
        limits=NotebookLimits(max_notebooks=2),
    )
    await tight.load_owner("ana")
    assert len(tight.of("ana")) == 5
    with pytest.raises(NotebookError) as caught:
        tight.create("ana", "one more")
    assert caught.value.beanie_code == "notebooks"
    assert caught.value.beanie_hint


async def test_two_loads_at_once_make_one_book_each(
    store: NotebookStore,
) -> None:
    first = _panel(store)
    await first.save(first.create("ana", "A"))
    second = _panel(store)
    await asyncio.gather(*(second.load_owner("ana") for _ in range(5)))
    assert len(second.of("ana")) == 1


async def test_the_store_is_deleted_first_so_a_failure_keeps_the_notebook(
    store: NotebookStore,
) -> None:
    wrapped = RefusingStore(
        store,
        fail_delete=NotebookError("no", "notebook_write", hint="try again"),
    )
    first = _panel(wrapped)
    book = first.create("ana", "A")
    await first.save(book)
    with pytest.raises(NotebookError) as caught:
        await first.delete("ana", book.id)
    assert caught.value.beanie_code == "notebook_write"
    assert "no" in str(caught.value)
    assert caught.value.beanie_hint
    assert first.find("ana", book.id) is book
    assert await store.load("ana", book.id) is not None


async def test_a_new_notebook_whose_first_save_fails_is_not_kept_in_memory(
    store: NotebookStore,
) -> None:
    wrapped = RefusingStore(
        store,
        fail_save=NotebookError("full", "notebook_size", hint="clear results"),
    )
    first = _panel(wrapped)
    book = first.create("ana", "A")
    with pytest.raises(NotebookError) as caught:
        await first.save(book)
    assert caught.value.beanie_code == "notebook_size"
    assert "full" in str(caught.value)
    assert caught.value.beanie_hint
    assert first.of("ana") == []
