"""docs/odm/inspect-generate-diff.md: the examples and the promises of the
page (inspect, generate, diff) on a real MongoDB."""

import json
import re
import textwrap
from types import SimpleNamespace

import pytest
from click.testing import CliRunner
from pymongo import MongoClient

from beanie.executors.cli import cli
from tests.support.database import server_dsn, unique_database_name
from tests.support.process import REPOSITORY, run_python_json

REPO = REPOSITORY
MODELS = "docs_igd_shop.models"
PAGE = REPO / "docs" / "odm" / "inspect-generate-diff.md"


def _text() -> str:
    return PAGE.read_text(encoding="utf8")


def _connect(name):
    return [
        "--connection-string",
        server_dsn(),
        "--database",
        name,
    ]


def _run(*args):
    return CliRunner().invoke(cli, list(args))


RUN_IN_FOLDER = """
import json, sys
sys.path.insert(0, ".")
from click.testing import CliRunner
from beanie.executors.cli import cli
result = CliRunner().invoke(cli, json.loads(sys.argv_json))
print(json.dumps({"exit_code": result.exit_code, "output": result.output}))
"""


def _run_in(folder, *args):
    """The command in a child process that starts in `folder`, so the
    package of the models there can be imported."""
    code = RUN_IN_FOLDER.replace("sys.argv_json", repr(json.dumps(list(args))))
    return SimpleNamespace(**run_python_json(code, cwd=folder))


@pytest.fixture
def database():
    client = MongoClient(server_dsn())
    name = unique_database_name("igd")
    yield client[name]
    client.drop_database(name)
    client.close()


@pytest.fixture
def models(tmp_path):
    package = tmp_path / "docs_igd_shop"
    package.mkdir()
    (package / "__init__.py").write_text("")
    (package / "models.py").write_text(
        textwrap.dedent(
            """
            from beanie import Document

            class Product(Document):
                name: str
                price: float

                class Settings:
                    name = "products"
            """
        )
    )
    return tmp_path


def _seed(database, collection="product"):
    database[collection].insert_many(
        [
            {"name": "a", "price": 1.5},
            {"name": "b", "price": "x"},
            {"name": "c"},
        ]
    )


def test_the_diff_example_of_the_page_is_the_real_output(models, database):
    _seed(database, "products")
    shown = re.search(r"```text[^\n]*\n(products\n.*?)```", _text(), re.S)
    assert shown
    expected = re.sub(r"  # \(\d+\)!", "", shown.group(1))
    result = _run_in(
        models, "diff", *_connect(database.name), "--models", MODELS
    )
    assert result.exit_code == 1
    assert result.output == expected


def test_diff_prints_no_differences_when_nothing_differs(models, database):
    database.products.insert_one({"name": "a", "price": 1.0})
    result = _run_in(
        models, "diff", *_connect(database.name), "--models", MODELS
    )
    assert result.exit_code == 0
    assert result.output == "No differences found.\n"
    assert "`No differences found.`" in _text()


def test_the_json_report_has_the_keys_the_page_names(models, database):
    _seed(database, "products")
    result = _run_in(
        models,
        "diff",
        *_connect(database.name),
        "--models",
        MODELS,
        "--format",
        "json",
    )
    report = json.loads(result.output)
    assert set(report) == {"summary", "items"}
    assert set(report["summary"]) == {"error", "warning", "info"}
    assert set(report["items"][0]) == {
        "collection",
        "path",
        "kind",
        "severity",
        "message",
    }


def test_the_kinds_and_severities_of_the_table_are_those_of_the_code():
    source = (
        REPO / "beanie" / "platform" / "introspection" / "_diff.py"
    ).read_text(encoding="utf8")
    in_code = {
        kind: severity.lower()
        for kind, severity in re.findall(
            r'"([a-z]+_[a-z_]+)",\s*Severity\.(ERROR|WARNING|INFO)', source
        )
    }
    in_code["field_missing"] = (
        "error when the model requires the field, otherwise info"
    )
    in_page = {}
    for kind, severity in re.findall(
        r"^\| `([a-z_]+)` \| ([^|]+?) \|", _text(), re.M
    ):
        in_page[kind] = severity
    in_page.pop("beanie", None)
    assert in_page == in_code


def test_inspect_prints_a_schema_and_refuses_to_replace_a_file(
    database, tmp_path
):
    _seed(database)
    out = tmp_path / "shop.schema.json"
    first = _run("inspect", *_connect(database.name), "--out", str(out))
    assert first.exit_code == 0
    assert f"wrote {out}" in first.output
    schema = json.loads(out.read_text(encoding="utf8"))
    assert [c["name"] for c in schema["collections"]] == ["product"]
    again = _run("inspect", *_connect(database.name), "--out", str(out))
    assert again.exit_code == 1
    assert "--force" in again.output
    assert (
        _run(
            "inspect", *_connect(database.name), "--out", str(out), "--force"
        ).exit_code
        == 0
    )


def test_generate_needs_a_collection_or_all_and_one_target(database, tmp_path):
    _seed(database)
    none = _run("generate", "models", *_connect(database.name))
    assert none.exit_code == 2
    assert (
        "give at least one --collection or --collection-prefix, or use --all"
        in none.output
    )
    both = _run(
        "generate",
        "models",
        *_connect(database.name),
        "--all",
        "--stdout",
        "--out",
        str(tmp_path / "m.py"),
    )
    assert both.exit_code == 2
    assert "choose one of --models, --out and --stdout" in both.output


def test_generate_creates_then_extends_and_leaves_your_code_alone(
    database, tmp_path
):
    _seed(database)
    database.customer.insert_one({"email": "a@example.com"})
    target = tmp_path / "shop_models.py"
    first = _run(
        "generate",
        "models",
        *_connect(database.name),
        "-c",
        "product",
        "--out",
        str(target),
    )
    assert first.exit_code == 0
    assert f"{target}: created" in first.output
    code = target.read_text(encoding="utf8")
    assert "class Product" in code
    target.write_text(code.replace("class Product", "# mine\nclass Product"))
    second = _run(
        "generate",
        "models",
        *_connect(database.name),
        "--all",
        "--out",
        str(target),
    )
    assert second.exit_code == 0
    assert (
        "added Customer; already defined, left alone: Product" in second.output
    )
    final = target.read_text(encoding="utf8")
    assert "# mine\nclass Product" in final
    assert "class Customer" in final


def test_generate_dry_run_writes_nothing_and_a_broken_file_is_not_touched(
    database, tmp_path
):
    _seed(database)
    target = tmp_path / "m.py"
    dry = _run(
        "generate",
        "models",
        *_connect(database.name),
        "--all",
        "--out",
        str(target),
        "--dry-run",
    )
    assert dry.exit_code == 0
    assert "class Product" in dry.output
    assert not target.exists()
    target.write_text("def broken(:\n")
    broken = _run(
        "generate",
        "models",
        *_connect(database.name),
        "--all",
        "--out",
        str(target),
    )
    assert broken.exit_code == 1
    assert "the existing module is not valid Python:" in broken.output
    assert "Nothing was changed." in broken.output
    assert target.read_text() == "def broken(:\n"


def test_generate_warns_about_an_empty_collection_and_stops_on_a_view(
    database,
):
    database.create_collection("empty")
    empty = _run(
        "generate", "models", *_connect(database.name), "-c", "empty", "--stdout"
    )
    assert empty.exit_code == 0
    assert "is empty, so its class has no fields" in empty.output
    database.product.insert_one({"name": "a"})
    database.command(
        "create", "product_view", viewOn="product", pipeline=[{"$match": {}}]
    )
    view = _run(
        "generate",
        "models",
        *_connect(database.name),
        "-c",
        "product_view",
        "--stdout",
    )
    assert view.exit_code == 1
    assert "views are not supported yet" in view.output
