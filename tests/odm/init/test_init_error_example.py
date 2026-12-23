"""docs/odm/errors.md: the example of an error of init runs as the page shows
it. The subject is `init_beanie` itself, so the call is direct."""

import pytest

from beanie import exceptions
from tests.support.process import REPOSITORY

pytestmark = pytest.mark.scenario

PAGE = REPOSITORY / "docs" / "odm" / "errors.md"


async def test_the_example_of_the_init_error_runs_as_the_page_shows_it(db):
    """The block of the page is run as written, on a class that init_beanie
    refuses: the logged names are the database and the collection."""
    from beanie import Document, init_beanie

    text = PAGE.read_text(encoding="utf8")
    start = text.index(
        "await init_beanie(database=db, document_models=[Note])"
    )
    begin = text.rindex("```python", 0, start)
    block = text[begin + len("```python") : text.index("```", start)]
    source = "async def example():\n" + "\n".join(
        f"    {x}" for x in block.strip("\n").splitlines()
    )

    class Note(Document):
        class Settings:
            name = "errors_page_note"
            no_such_setting = 1

    logged = []
    namespace = {
        "Note": Note,
        "db": db,
        "init_beanie": init_beanie,
        "BeanieError": exceptions.BeanieError,
        "log": lambda *names: logged.append(names),
    }
    exec(source, namespace)
    await namespace["example"]()
    assert logged == [(db.name, None)]
