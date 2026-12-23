"""BEANI-277: the page "Testing your app" shows `init_test_db()` and the
example of it runs against the database."""

import re

from tests.support.database import server_dsn
from tests.support.process import REPOSITORY, run_python

PAGE = REPOSITORY / "docs" / "odm" / "testing.md"


def test_the_page_names_the_helpers():
    text = PAGE.read_text()
    for name in ("init_test_db", "ThrowawayDatabase", "reset"):
        assert f"`{name}" in text


def test_the_fixture_of_the_page_runs():
    """The example runs in a process of its own: its teardown calls `reset()`,
    which forgets the set-up state of the whole process, so in this process it
    would break every later test that needs an initialized model."""
    text = PAGE.read_text()
    source = re.search(
        r"```python\n(import pytest\n\nfrom beanie\.testing import "
        r"init_test_db.*?)```",
        text,
        re.S,
    ).group(1)
    source = source.replace("import pytest\n", "")
    script = (
        "import asyncio\n"
        "from types import SimpleNamespace\n"
        "from beanie import Document\n"
        "pytest = SimpleNamespace(fixture=lambda function: function)\n"
        "DSN = " + repr(server_dsn()) + "\n"
        "class Product(Document):\n"
        "    name: str = ''\n\n" + source + "\n\nasync def main():\n"
        "    generator = db()\n"
        "    await generator.__anext__()\n"
        "    try:\n"
        "        await Product(name='a').insert()\n"
        "        assert await Product.find().count() == 1\n"
        "    finally:\n"
        "        try:\n"
        "            await generator.__anext__()\n"
        "        except StopAsyncIteration:\n"
        "            pass\n"
        "        else:\n"
        "            raise AssertionError('the fixture yielded twice')\n\n"
        "asyncio.run(main())\n"
    )
    done = run_python(script, timeout=120)
    assert done.returncode == 0, done.stderr
