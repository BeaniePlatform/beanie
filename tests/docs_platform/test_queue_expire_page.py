"""docs/batteries/queue.md, "Expire time": the text says what the index does
and the example of the page makes the expire time it promises."""

import re

from beanie.queue import Task
from tests.support.database import init
from tests.support.process import REPOSITORY

PAGE = REPOSITORY / "docs" / "batteries" / "queue.md"


def _section() -> str:
    text = PAGE.read_text(encoding="utf8")
    return text.split("### Expire time", 1)[1].split("\n## ", 1)[0]


def test_the_text_names_the_states_that_expire():
    section = _section()
    assert "whatever their state" not in section
    assert "only when its state is `FINISHED` or `FAILED`" in section
    assert "never removed" in section


async def _indexes(model):
    collection = model.get_pymongo_collection()
    return await (await collection.list_indexes()).to_list()


async def test_the_default_index_is_the_one_the_page_describes():
    class Plain(Task):
        s: str

        class Settings(Task.Settings):
            name = "docs_queue_plain"

    async with init(Plain):
        ttl = [i for i in await _indexes(Plain) if "expireAfterSeconds" in i]
        assert len(ttl) == 1
        assert ttl[0]["expireAfterSeconds"] == 86400
        assert ttl[0]["partialFilterExpression"] == {
            "state": {"$in": ["FINISHED", "FAILED"]}
        }


async def test_the_example_of_the_page_makes_an_expire_time_of_7_days():
    block = re.search(
        r"```python\n(from pymongo import ASCENDING, IndexModel.*?)```",
        _section(),
        re.S,
    )
    assert block
    code = block.group(1).replace(
        "class Settings(Task.Settings):",
        'class Settings(Task.Settings):\n        name = "docs_queue_longlived"',
    )
    scope: dict = {}
    exec(code, scope)  # the code block of the page
    long_lived = scope["LongLived"]
    async with init(long_lived):
        indexes = await _indexes(long_lived)
        ttl = [i for i in indexes if "expireAfterSeconds" in i]
        assert [i["expireAfterSeconds"] for i in ttl] == [7 * 86400]
        assert ttl[0]["partialFilterExpression"] == {
            "state": {"$in": ["FINISHED", "FAILED"]}
        }
        # the index that pop() uses is kept
        assert any(
            list(i["key"].keys()) == ["state", "priority", "created_at"]
            for i in indexes
        )


async def test_the_form_the_page_warns_about_is_not_an_expire_time():
    from pymongo import ASCENDING

    class Wrong(Task):
        s: str

        class Settings(Task.Settings):
            name = "docs_queue_wrong"
            indexes = [
                [("created_at", ASCENDING), ("expireAfterSeconds", 604800)]
            ]

    async with init(Wrong):
        assert not [
            i for i in await _indexes(Wrong) if "expireAfterSeconds" in i
        ]
