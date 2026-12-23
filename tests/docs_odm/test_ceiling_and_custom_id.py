"""BEANI-659 (decisions 273 and 279 of Roman): the page says that a custom id
type needs a type-ignore note for the checker, and that the model ceiling of
the nesting depth is strict: a query can only lower it."""

import re

import pytest

from beanie import Document
from beanie.fields import Link
from tests.support.database import init
from tests.support.process import REPOSITORY

DOCS = REPOSITORY / "docs" / "odm"
DEFINING = (DOCS / "defining-a-document.md").read_text(encoding="utf-8")
RELATIONS = (DOCS / "relations.md").read_text(encoding="utf-8")


# ----------------------------------------------------- 273: custom id type


def _uuid_example() -> str:
    section = DEFINING.split("You can use another type.", 1)[1]
    return re.search(r"```python\n(.*?)```", section, re.S).group(1)


def test_the_uuid_example_carries_the_type_ignore_note():
    example = _uuid_example()
    assert "id: uuid.UUID = Field(default_factory=uuid.uuid4)" in example
    assert "# type: ignore[assignment]" in example


def test_the_page_says_why_the_note_is_there():
    section = DEFINING.split("You can use another type.", 1)[1].split(
        "UUIDs need one more setting", 1
    )[0]
    assert "type checker" in section
    assert "Document" in section
    assert "BeanieObjectId" in section


def test_the_checker_really_needs_the_note(tmp_path):
    mypy_api = pytest.importorskip("mypy.api")
    example = _uuid_example().replace("  # type: ignore[assignment]", "")
    source = "from beanie import Document\n" + example
    file = tmp_path / "custom_id.py"
    file.write_text(source, encoding="utf-8")
    out, _, status = mypy_api.run([str(file), "--no-incremental"])
    assert status == 1
    assert "[assignment]" in out


def test_the_note_silences_the_checker(tmp_path):
    mypy_api = pytest.importorskip("mypy.api")
    source = "from beanie import Document\n" + _uuid_example()
    file = tmp_path / "custom_id_noted.py"
    file.write_text(source, encoding="utf-8")
    out, _, status = mypy_api.run([str(file), "--no-incremental"])
    assert status == 0, out


# ------------------------------------------------------- 279: the ceiling


def test_the_defining_page_says_a_query_can_only_lower_the_depth():
    assert "can override both" not in DEFINING
    assert "can only lower" in DEFINING


def test_the_relations_page_says_the_model_value_is_a_ceiling():
    section = RELATIONS.split("### How deep to load", 1)[1].split("###", 1)[0]
    assert "ceiling" in section
    assert "only lower" in section


class DepC(Document):
    name: str = "c"

    class Settings:
        name = "docs_659_c"


class DepB(Document):
    c: Link[DepC] | None = None

    class Settings:
        name = "docs_659_b"


class DepA(Document):
    b: Link[DepB] | None = None

    class Settings:
        name = "docs_659_a"
        max_nesting_depth = 1


@pytest.fixture
async def chain():
    async with init(DepA, DepB, DepC, skip_search_indexes=True):
        c = await DepC().insert()
        b = await DepB(c=c).insert()
        a = await DepA(b=b).insert()
        yield a


async def test_a_query_cannot_go_deeper_than_the_model_ceiling(chain):
    loaded = await DepA.get(chain.id, fetch_links=True, nesting_depth=5)
    assert isinstance(loaded.b, DepB)
    assert isinstance(loaded.b.c, Link)


async def test_a_query_can_lower_the_depth(chain):
    loaded = await DepA.get(chain.id, fetch_links=True, nesting_depth=0)
    assert isinstance(loaded.b, Link)
