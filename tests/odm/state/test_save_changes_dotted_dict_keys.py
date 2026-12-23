"""`save_changes` preserves literal dict keys containing `.` or starting with `$`.

A dotted update path (`meta.a.b`) tells MongoDB to write nested `{"a": {"b": ...}}`
instead of the literal key `"a.b"`, and a `$`-prefixed segment is invalid in a
dotted `$set` path. When a map holds such a key, `save_changes` must replace the
parent map whole so MongoDB stores the literal keys intact.
"""

import pytest

from beanie import Document
from tests.support.database import init

pytestmark = pytest.mark.feature


class ConfigEntry(Document):
    meta: dict[str, int] = {}
    nested: dict[str, dict[str, int]] = {}
    version: int = 0

    class Settings:
        use_state_management = True


@pytest.fixture
async def database():
    async with init(ConfigEntry, skip_search_indexes=True) as database:
        yield database


async def test_save_changes_keeps_modified_dotted_key_literal(database):
    entry = await ConfigEntry(meta={"a.b": 1}).insert()
    entry.meta["a.b"] = 2
    assert entry.beanie_state._pending_changes() == {"meta": {"a.b": 2}}
    await entry.save_changes()

    reloaded = await ConfigEntry.get(entry.id)
    assert reloaded is not None
    assert reloaded.meta == {"a.b": 2}
    assert "a" not in reloaded.meta


async def test_save_changes_keeps_added_dotted_key_literal(database):
    entry = await ConfigEntry(meta={}).insert()
    entry.meta["a.b"] = 1
    assert entry.beanie_state._pending_changes() == {"meta": {"a.b": 1}}
    await entry.save_changes()

    reloaded = await ConfigEntry.get(entry.id)
    assert reloaded is not None
    assert reloaded.meta == {"a.b": 1}
    assert "a" not in reloaded.meta


async def test_save_changes_keeps_removed_dotted_key_clean(database):
    entry = await ConfigEntry(meta={"a.b": 1, "keep": 2}).insert()
    del entry.meta["a.b"]
    assert entry.beanie_state._pending_changes() == {"meta": {"keep": 2}}
    assert entry.beanie_state.changes() == {"meta.a.b": None}
    await entry.save_changes()

    reloaded = await ConfigEntry.get(entry.id)
    assert reloaded is not None
    assert reloaded.meta == {"keep": 2}
    assert "a.b" not in reloaded.meta


async def test_save_changes_keeps_dotted_key_in_nested_dict_literal(database):
    entry = await ConfigEntry(
        nested={"sub": {"x.y": 1}, "other": {"plain": 5}}
    ).insert()
    entry.nested["sub"]["x.y"] = 2
    assert entry.beanie_state._pending_changes() == {"nested.sub": {"x.y": 2}}
    await entry.save_changes()

    reloaded = await ConfigEntry.get(entry.id)
    assert reloaded is not None
    assert reloaded.nested == {"sub": {"x.y": 2}, "other": {"plain": 5}}
    assert "x" not in reloaded.nested["sub"]


async def test_save_changes_keeps_dollar_prefixed_key_literal(database):
    entry = await ConfigEntry(meta={"$tag": 1}).insert()
    entry.meta["$tag"] = 2
    assert entry.beanie_state._pending_changes() == {"meta": {"$tag": 2}}
    await entry.save_changes()

    reloaded = await ConfigEntry.get(entry.id)
    assert reloaded is not None
    assert reloaded.meta == {"$tag": 2}


async def test_save_changes_does_not_touch_unchanged_dotted_key(database):
    entry = await ConfigEntry(meta={"a.b": 1}, version=1).insert()
    entry.version = 2
    assert entry.beanie_state._pending_changes() == {"version": 2}
    assert entry.beanie_state.changes() == {"version": 2}
    await entry.save_changes()

    reloaded = await ConfigEntry.get(entry.id)
    assert reloaded is not None
    assert reloaded.version == 2
    assert reloaded.meta == {"a.b": 1}
