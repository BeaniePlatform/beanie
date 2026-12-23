"""docs/odm/vector-search.md: the parts of the page about `auto_embed`, the
options of the embedding worker, the messages of its command, and the two
errors of a vector search (`VectorFilterNotAllowedError`,
`VectorIndexNotFoundError`). The page names each behavior; the tests below
run it (with a toy embedder, no Atlas, no provider) or read it where it needs
a server."""

import inspect
import re
import sys
from dataclasses import dataclass

import pytest
from click.testing import CliRunner

from beanie import Document
from beanie.embedding_worker import run_embedding_worker
from beanie.exceptions import (
    EmbeddingDimensionError,
    NotFoundError,
    SearchDefinitionError,
    UsageError,
    VectorFilterNotAllowedError,
    VectorIndexNotFoundError,
)
from beanie.executors._embedding_worker import embedding_worker_command
from beanie.fields import VectorIndex
from tests.support.database import init
from tests.support.process import REPOSITORY

PAGE = REPOSITORY / "docs" / "odm" / "vector-search.md"
TEXT = PAGE.read_text(encoding="utf8")


def section(heading: str) -> str:
    """The text under `heading` up to the next heading of the same or a
    higher level (a `#` line inside a code block is not a heading)."""
    level = len(heading.split(" ", 1)[0])
    lines = TEXT.splitlines()
    start = lines.index(heading)
    fenced = False
    taken = [heading]
    for line in lines[start + 1 :]:
        if line.startswith("```"):
            fenced = not fenced
        elif not fenced:
            match = re.match(r"(#+) ", line)
            if match and len(match.group(1)) <= level:
                break
        taken.append(line)
    return "\n".join(taken)


@dataclass
class Result:
    embeddings: list[list[float]]


class CountEmbedder:
    calls = 0

    async def embed_documents(self, documents, *, settings=None):
        type(self).calls += 1
        return Result([[float(len(text)), 1.0, 0.0] for text in documents])

    async def embed_query(self, query, *, settings=None):
        type(self).calls += 1
        return Result([[float(len(query)), 1.0, 0.0]])


class ManualProduct(Document):
    title: str
    embedding: list[float] | None = None

    class Settings:
        name = "doc_gap_manual_product"
        auto_embed = False
        search_indexes = [
            VectorIndex(
                name="embedding_index",
                path="embedding",
                dimensions=3,
                similarity="cosine",
                source="title",
                embedder=CountEmbedder(),
                max_chars=100,
                filters=["category"],
            )
        ]


class AutoProduct(Document):
    title: str
    category: str = ""
    embedding: list[float] | None = None

    class Settings:
        name = "doc_gap_auto_product"
        use_state_management = True
        search_indexes = [
            VectorIndex(
                name="embedding_index",
                path="embedding",
                dimensions=3,
                similarity="cosine",
                source="title",
                embedder=CountEmbedder(),
                max_chars=100,
                filters=["category"],
            )
        ]


class PlainProduct(Document):
    title: str

    class Settings:
        name = "doc_gap_plain_product"


@pytest.fixture
async def models():
    CountEmbedder.calls = 0
    async with init(
        ManualProduct, AutoProduct, PlainProduct, skip_search_indexes=True
    ):
        yield


# -- auto_embed ---------------------------------------------------------------


def test_the_page_has_a_section_on_switching_automatic_embedding_off():
    text = section("### Switch automatic embedding off")
    assert "auto_embed = False" in text
    assert "`embed()`" in text
    assert "`reembed()`" in text


async def test_auto_embed_is_on_by_default_and_off_never_calls_the_embedder(
    models,
):
    assert AutoProduct.beanie_model.settings.auto_embed is True
    await AutoProduct(title="cat").insert()
    assert CountEmbedder.calls == 1
    CountEmbedder.calls = 0
    document = await ManualProduct(title="cat").insert()
    assert CountEmbedder.calls == 0
    assert document.embedding is None


async def test_embed_and_reembed_work_whatever_auto_embed_says(models):
    document = await ManualProduct(title="cat").insert()
    await document.embed()
    assert document.embedding == [3.0, 1.0, 0.0]
    await document.save()
    assert await ManualProduct.reembed() == 1


# -- the options of the worker -----------------------------------------------


def test_the_page_lists_the_options_of_the_worker():
    text = section("### The options of the worker")
    defaults = {
        name: parameter.default
        for name, parameter in inspect.signature(
            run_embedding_worker
        ).parameters.items()
        if parameter.default is not inspect.Parameter.empty
    }
    assert set(defaults) == {
        "batch_size",
        "max_wait",
        "retries",
        "started",
        "lease_seconds",
    }
    for name, default in defaults.items():
        assert f"`{name}`" in text, name
        row = next(
            line
            for line in text.splitlines()
            if line.startswith(f"| `{name}` |")
        )
        shown = row.split("|")[2].strip()
        if default is None:
            assert shown == "none", name
        else:
            assert float(shown) == float(default), (name, shown)
    assert "UsageError" in text
    assert "one year" in text


@pytest.mark.parametrize(
    "option, value",
    [
        ("batch_size", 0),
        ("max_wait", -1),
        ("retries", -1),
        ("lease_seconds", 0.5),
        ("lease_seconds", 366 * 24 * 3600.0),
    ],
)
async def test_an_option_out_of_range_is_refused_before_anything_runs(
    option, value
):
    with pytest.raises(UsageError):
        await run_embedding_worker(AutoProduct, **{option: value})


async def test_a_model_without_an_embedding_index_is_refused(models):
    with pytest.raises(UsageError) as caught:
        await run_embedding_worker(PlainProduct)
    assert isinstance(caught.value, SearchDefinitionError)


# -- the command ---------------------------------------------------------------


def test_the_page_names_the_messages_of_the_command():
    text = section("### The command and a missing package")
    assert "module:Class" in text
    assert "cannot import the module" in text
    assert "is not a Beanie Document" in text
    assert "a package the worker needs is missing" in text
    assert "pydantic-ai" in text


@pytest.mark.parametrize(
    "spec, message",
    [
        ("nothing_here", "the model must be given as module:Class"),
        (
            "no_such_module_for_beanie:Doc",
            "cannot import the module 'no_such_module_for_beanie'",
        ),
        ("beanie:no_such_name", "the module 'beanie' has no 'no_such_name'"),
        ("beanie:init_beanie", "beanie:init_beanie is not a Beanie Document"),
    ],
)
def test_the_command_says_what_is_wrong_with_the_model_it_is_given(
    spec, message
):
    done = CliRunner().invoke(embedding_worker_command, [spec])
    assert done.exit_code != 0
    assert message in done.output


def test_the_message_of_a_missing_package_is_in_the_command():
    """It needs a running server and a missing library to be seen: read, not
    run."""
    source = inspect.getsource(
        sys.modules[embedding_worker_command.callback.__module__]
    )
    assert "a package the worker needs is missing" in source


def test_the_page_states_connection_string_flags_are_mutually_exclusive():
    text = section("### Changes that Beanie does not see")
    paragraph = next(
        part
        for part in text.split("\n\n")
        if "--connection-string-env" in part and "BEANIE_URI" in part
    )
    lower = paragraph.lower()
    assert "in that order" not in lower
    assert "`--connection-string`" in paragraph
    assert "`--connection-string-env NAME`" in paragraph
    assert "`--connection-string-file PATH`" in paragraph
    assert "`BEANIE_URI`" in paragraph
    assert "only one" in lower
    assert "usage error" in lower


@pytest.mark.parametrize(
    "flags, expected_flags",
    [
        (
            ("uri", "env"),
            ("--connection-string", "--connection-string-env"),
        ),
        (
            ("uri", "file"),
            ("--connection-string", "--connection-string-file"),
        ),
        (
            ("env", "file"),
            ("--connection-string-file", "--connection-string-env"),
        ),
        (
            ("uri", "env", "file"),
            (
                "--connection-string",
                "--connection-string-file",
                "--connection-string-env",
            ),
        ),
    ],
)
def test_the_command_refuses_conflicting_connection_string_flags(
    tmp_path,
    flags: tuple[str, ...],
    expected_flags: tuple[str, ...],
):
    uri = "://".join(("mongodb", "host/"))
    uri_file = tmp_path / "uri.txt"
    uri_file.write_text(f"{uri}\n", encoding="utf8")
    uri_file.chmod(0o600)
    flag_args = {
        "uri": ["--connection-string", uri],
        "env": ["--connection-string-env", "MONGODB_URI"],
        "file": ["--connection-string-file", str(uri_file)],
    }
    extra_args = [arg for key in flags for arg in flag_args[key]]
    done = CliRunner().invoke(
        embedding_worker_command,
        ["tests.docs_odm.test_embedding_gaps_page:AutoProduct", *extra_args],
    )
    assert done.exit_code == 2
    assert (
        f"conflicting connection string options: {', '.join(expected_flags)}."
        in done.output
    )
    assert (
        "Pass only one of --connection-string, --connection-string-file, "
        "or --connection-string-env." in done.output
    )


# -- the two errors of a vector search ---------------------------------------


def test_the_page_names_the_two_errors_of_a_vector_search(models):
    text = section("### Errors of a vector search")
    assert "VectorFilterNotAllowedError" in text
    assert "VectorIndexNotFoundError" in text
    assert "EmbeddingDimensionError" in text
    assert "UsageError" in text
    assert "filters=" in text
    assert "NotFoundError" in text
    with pytest.raises(EmbeddingDimensionError) as caught:
        AutoProduct.vector_search([1.0], path=AutoProduct.embedding, limit=5)
    assert isinstance(caught.value, UsageError)
    assert "1 numbers" in str(caught.value)
    assert "3 dimensions" in str(caught.value)
    assert "3 numbers" in (caught.value.beanie_hint or "")


def test_the_page_names_settings_auto_embed_default_true():
    text = section("### Switch automatic embedding off")
    assert "Settings.auto_embed = True" in text


def test_a_filter_on_a_field_the_index_does_not_list_is_refused(models):
    with pytest.raises(VectorFilterNotAllowedError) as caught:
        AutoProduct.find(AutoProduct.title == "cat").vector_search(
            [0.1, 0.2, 0.3], path=AutoProduct.embedding, limit=5
        )
    assert isinstance(caught.value, UsageError)
    AutoProduct.find(AutoProduct.category == "shoes").vector_search(
        [0.1, 0.2, 0.3], path=AutoProduct.embedding, limit=5
    )


def test_a_path_without_an_index_is_refused_in_both_calls(models):
    with pytest.raises(VectorIndexNotFoundError) as caught:
        AutoProduct.find_all().vector_search(
            [0.1, 0.2, 0.3], path="nope", limit=5
        )
    assert isinstance(caught.value, NotFoundError)
    document = AutoProduct(title="cat", embedding=[0.1, 0.2, 0.3])
    with pytest.raises(VectorIndexNotFoundError):
        document.find_similar(path="nope", limit=3)


def test_the_errors_page_covers_a_query_that_names_no_index():
    errors = (PAGE.parent / "errors.md").read_text(encoding="utf8")
    row = next(
        line
        for line in errors.splitlines()
        if "`SearchIndexNotFoundError`" in line
    )
    assert "several" in row
    assert "`default`" in row
