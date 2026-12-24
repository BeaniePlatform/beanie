"""BEANI-1908, decision 50 A: docs/odm/multiple-databases.md says how to get the
database and the collection of a class (`get_pymongo_database()`,
`get_pymongo_collection()`), that the argument beats the block, and that the
old `get_settings().pymongo_db` and `.pymongo_collection` warn. The migration
guide has the same in its row."""

import ast
import re
import types

import pytest
from pymongo.asynchronous.collection import AsyncCollection

from beanie import Document
from beanie.database import Database, add_database
from tests.support.database import init, unique_database_name
from tests.support.process import REPOSITORY

DOCS = REPOSITORY / "docs"
TITLE = "## The database and the collection of a class"


def section() -> str:
    text = (DOCS / "odm" / "multiple-databases.md").read_text(encoding="utf-8")
    start = text.index(TITLE)
    end = text.find("\n## ", start + 1)
    return text[start : end if end != -1 else len(text)]


@pytest.mark.parametrize(
    "statement",
    [
        "Product.get_pymongo_database()",
        "Product.get_pymongo_collection()",
        "Product.get_pymongo_database(\n        client.main\n    )",
        "Both follow active `Database` blocks: the argument beats the block, "
        "and the block beats the default database",
        "get_settings().pymongo_db",
        "get_settings().pymongo_collection",
        "DeprecationWarning",
        "pymongo_db is deprecated, use Model.beanie_model.pymongo_database(). It will be removed in a future release.",
    ],
)
def test_the_page_says(statement):
    assert statement in section()


def test_the_migration_guide_names_the_new_getter_and_the_warning():
    text = (DOCS / "project" / "migrating-from-2x.md").read_text(
        encoding="utf-8"
    )
    row = next(
        line
        for line in text.splitlines()
        if line.startswith("| `get_settings().pymongo_collection`")
    )
    assert "get_pymongo_database()" in row
    assert "DeprecationWarning" in row


class Product(Document):
    name: str = ""

    class Settings:
        name = "doc_md_products"


def example_of_the_section() -> str:
    block = re.search(r"```python\n(.*?)```", section(), re.S)
    assert block is not None
    return block.group(1)


async def test_the_example_runs_and_every_comment_names_the_database(cli):
    """The first example of the section runs as written, on a real server,
    and each line that gets a database or a collection says in its comment
    (the last word) the database it is in."""
    thrown = await init(Product)
    names = {
        "main": thrown.name,
        "customer_a": unique_database_name("doc_md_a"),
    }
    client = types.SimpleNamespace(
        main=thrown.database, customer_a=cli[names["customer_a"]]
    )
    try:
        await add_database(client.customer_a, document_models=[Product])

        source = example_of_the_section()
        tree = ast.parse(source)
        recorded: dict[int, str] = {}

        def record(line: int, value):
            database = (
                value.database if isinstance(value, AsyncCollection) else value
            )
            recorded[line] = database.name
            return value

        class Recorder(ast.NodeTransformer):
            def visit_Expr(self, node: ast.Expr):
                if isinstance(node.value, ast.Call):
                    node.value = ast.Call(
                        func=ast.Name(id="__record", ctx=ast.Load()),
                        args=[
                            ast.Constant(node.end_lineno or node.lineno),
                            node.value,
                        ],
                        keywords=[],
                    )
                return node

        # the lines of the example become the body of an async function, so
        # that its `async with` runs; nothing else of the example is changed
        function = ast.AsyncFunctionDef(
            name="example",
            args=ast.arguments(
                posonlyargs=[],
                args=[],
                kwonlyargs=[],
                kw_defaults=[],
                defaults=[],
            ),
            body=Recorder().visit(tree).body,
            decorator_list=[],
            returns=None,
            type_params=[],
        )
        module = ast.fix_missing_locations(
            ast.Module(body=[function], type_ignores=[])
        )
        module_code = compile(module, "multiple-databases.md", "exec")
        function_code = next(
            item
            for item in module_code.co_consts
            if isinstance(item, types.CodeType) and item.co_name == "example"
        )
        scope = {
            "Product": Product,
            "client": client,
            "Database": Database,
            "__record": record,
        }
        await types.FunctionType(function_code, scope)()

        lines = source.splitlines()
        shown = {
            number: lines[number - 1].split("#")[-1].split()[-1]
            for number in recorded
            if "#" in lines[number - 1]
        }
        assert len(shown) == 4
        assert {n: recorded[n] for n in shown} == {
            n: names[word] for n, word in shown.items()
        }
    finally:
        await thrown.close()
        await cli.drop_database(names["customer_a"])
