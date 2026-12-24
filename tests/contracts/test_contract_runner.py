"""Contract tests for the consolidated contract runner (tests/contracts/runner.py).

Verifies:
- Contracts directory resolution defaults to `<repo>/contracts`, supports
  `BEANIE_CONTRACTS_DIR`, and fails loudly with `ContractsMissingError`
  (`UsageError`) and an actionable `beanie_hint` on missing, empty, whitespace,
  or non-directory paths.
- Markdown parsing extracts `models`, `seed`, and runnable blocks (`python run`
  fence tag, `# run`, `# run db`, `# run async`) while ignoring plain `python`
  blocks without a run marker, `# not run` blocks, and non-Python blocks.
- Execution isolates module namespaces and cleans up `sys.modules`, supports
  sync/async top-level `await`, `Document` + `View` suites, standalone
  `init_beanie(database=db, ...)` blocks, and DB isolation across runs.
- `tests/docs_odm/` contract example files import and call
  `tests.contracts.runner` via AST without duplicating local `_run` or
  `PyCF_ALLOW_TOP_LEVEL_AWAIT` runners.
"""

from __future__ import annotations

import ast
import sys
from pathlib import Path

import pytest

from beanie.exceptions import BeanieError, UsageError
from tests.contracts.runner import (
    ContractsMissingError,
    discover_contract_blocks,
    discover_contract_files,
    parse_contract_markdown,
    resolve_contracts_dir,
    run_contract_block,
)
from tests.support.process import REPOSITORY

pytestmark = pytest.mark.contract


def _assert_loud_missing_error(
    err: ContractsMissingError,
    *,
    expected_in_message: str,
    expected_in_hint: str,
) -> None:
    assert isinstance(err, BeanieError)
    assert isinstance(err, UsageError)
    assert expected_in_message in str(err)
    assert isinstance(err.beanie_hint, str)
    assert err.beanie_hint.strip() != ""
    assert expected_in_hint in err.beanie_hint


def test_resolve_contracts_dir_defaults_to_repo_contracts(
    monkeypatch,
) -> None:
    monkeypatch.delenv("BEANIE_CONTRACTS_DIR", raising=False)
    default_dir = REPOSITORY / "contracts"
    if default_dir.is_dir():
        resolved = resolve_contracts_dir()
        assert resolved == default_dir
    else:
        with pytest.raises(ContractsMissingError) as exc_info:
            resolve_contracts_dir()
        _assert_loud_missing_error(
            exc_info.value,
            expected_in_message=str(default_dir),
            expected_in_hint="BEANIE_CONTRACTS_DIR",
        )


def test_resolve_contracts_dir_respects_env_override(
    monkeypatch,
    tmp_path: Path,
) -> None:
    custom = tmp_path / "my-contracts"
    custom.mkdir()
    monkeypatch.setenv("BEANIE_CONTRACTS_DIR", str(custom))
    assert resolve_contracts_dir() == custom


def test_resolve_contracts_dir_missing_env_path_fails_loudly_with_hint(
    monkeypatch,
    tmp_path: Path,
) -> None:
    missing = tmp_path / "does-not-exist"
    monkeypatch.setenv("BEANIE_CONTRACTS_DIR", str(missing))
    with pytest.raises(ContractsMissingError) as exc_info:
        resolve_contracts_dir()
    _assert_loud_missing_error(
        exc_info.value,
        expected_in_message=str(missing),
        expected_in_hint="BEANIE_CONTRACTS_DIR",
    )


@pytest.mark.parametrize("raw_value", ["", "   ", "\t\n"])
def test_resolve_contracts_dir_empty_or_whitespace_env_fails_loudly(
    monkeypatch,
    raw_value: str,
) -> None:
    monkeypatch.setenv("BEANIE_CONTRACTS_DIR", raw_value)
    with pytest.raises(ContractsMissingError) as exc_info:
        resolve_contracts_dir()
    _assert_loud_missing_error(
        exc_info.value,
        expected_in_message="BEANIE_CONTRACTS_DIR",
        expected_in_hint="BEANIE_CONTRACTS_DIR",
    )


def test_resolve_contracts_dir_file_path_instead_of_directory_fails_loudly(
    monkeypatch,
    tmp_path: Path,
) -> None:
    not_a_dir = tmp_path / "single.md"
    not_a_dir.write_text("# not a dir\n", encoding="utf-8")

    with pytest.raises(ContractsMissingError) as exc_explicit:
        resolve_contracts_dir(contracts_dir=not_a_dir)
    _assert_loud_missing_error(
        exc_explicit.value,
        expected_in_message=str(not_a_dir),
        expected_in_hint="directory",
    )

    monkeypatch.setenv("BEANIE_CONTRACTS_DIR", str(not_a_dir))
    with pytest.raises(ContractsMissingError) as exc_env:
        resolve_contracts_dir()
    _assert_loud_missing_error(
        exc_env.value,
        expected_in_message=str(not_a_dir),
        expected_in_hint="BEANIE_CONTRACTS_DIR",
    )


def test_resolve_contracts_dir_existing_subdir_returns_target(
    tmp_path: Path,
) -> None:
    root = tmp_path / "contracts"
    sub = root / "interface"
    sub.mkdir(parents=True)
    assert resolve_contracts_dir(contracts_dir=root, subdir="interface") == sub


def test_resolve_contracts_dir_missing_subdir_fails_loudly_with_hint(
    tmp_path: Path,
) -> None:
    root = tmp_path / "contracts"
    root.mkdir()
    with pytest.raises(ContractsMissingError) as exc_info:
        resolve_contracts_dir(contracts_dir=root, subdir="interface")
    _assert_loud_missing_error(
        exc_info.value,
        expected_in_message=str(root / "interface"),
        expected_in_hint="contracts/",
    )


def test_discover_contract_files_empty_directory_fails_loudly_with_hint(
    tmp_path: Path,
) -> None:
    empty = tmp_path / "empty-contracts"
    empty.mkdir()
    with pytest.raises(ContractsMissingError) as exc_info:
        discover_contract_files(contracts_dir=empty)
    _assert_loud_missing_error(
        exc_info.value,
        expected_in_message=str(empty),
        expected_in_hint=".md",
    )


def test_discover_contract_blocks_missing_directory_fails_loudly(
    tmp_path: Path,
) -> None:
    missing = tmp_path / "absent"
    with pytest.raises(ContractsMissingError) as exc_info:
        discover_contract_blocks(contracts_dir=missing)
    _assert_loud_missing_error(
        exc_info.value,
        expected_in_message=str(missing),
        expected_in_hint="BEANIE_CONTRACTS_DIR",
    )


def test_discover_contract_blocks_zero_runnable_blocks_fails_loudly(
    tmp_path: Path,
) -> None:
    no_run = tmp_path / "docs-only-contracts"
    no_run.mkdir()
    (no_run / "prose.md").write_text(
        "# Prose only\n\n```python\nx = 1\n```\n\n```python\n# not run\nassert False\n```\n",
        encoding="utf-8",
    )
    with pytest.raises(ContractsMissingError) as exc_info:
        discover_contract_blocks(contracts_dir=no_run)
    _assert_loud_missing_error(
        exc_info.value,
        expected_in_message=str(no_run),
        expected_in_hint="# run",
    )


def test_parse_contract_markdown_missing_file_fails_loudly(
    tmp_path: Path,
) -> None:
    missing_md = tmp_path / "missing.md"
    with pytest.raises(ContractsMissingError) as exc_info:
        parse_contract_markdown(missing_md)
    _assert_loud_missing_error(
        exc_info.value,
        expected_in_message=str(missing_md),
        expected_in_hint="contract",
    )


def test_parse_contract_markdown_extracts_models_seed_and_run_blocks(
    tmp_path: Path,
) -> None:
    md = tmp_path / "sample.md"
    md.write_text(
        """# Sample contract

```mermaid
flowchart LR
    A --> B
```

```python
# Plain illustrative python block with NO run marker
raise AssertionError("plain python block must never be collected")
```

```python models
from beanie import Document

class SampleWidget(Document):
    name: str
```

```python seed
await SampleWidget(name="alpha").insert()
```

```python run
assert 10 + 5 == 15
```

```python
# run db
found = await SampleWidget.find_one(SampleWidget.name == "alpha")
assert found is not None
```

```python
# run
assert 2 + 2 == 4
```

```python
# run async
import asyncio
await asyncio.sleep(0)
assert True
```

```python
```

```python
# not run
raise AssertionError("not-run block must never be collected")
```
""",
        encoding="utf-8",
    )

    suite = parse_contract_markdown(md)
    assert suite.path == md
    assert "class SampleWidget" in suite.models
    assert 'SampleWidget(name="alpha")' in suite.seed
    assert len(suite.blocks) == 4
    assert [block.mode for block in suite.blocks] == [
        "run",
        "db",
        "sync",
        "async",
    ]
    assert "10 + 5 == 15" in suite.blocks[0].code
    assert all(
        "plain python block must never be collected" not in b.code
        and "not-run block must never be collected" not in b.code
        for b in suite.blocks
    )


def test_discover_contract_blocks_across_directory_is_deterministic(
    tmp_path: Path,
) -> None:
    root = tmp_path / "contracts"
    root.mkdir()
    (root / "b.md").write_text(
        "```python\n# run\nassert 2 == 2\n```\n", encoding="utf-8"
    )
    (root / "a.md").write_text(
        "```python\n# run\nassert 1 == 1\n```\n", encoding="utf-8"
    )

    discovered = discover_contract_blocks(contracts_dir=root)
    assert len(discovered) == 2
    assert discovered[0].block_id.startswith("a.md#")
    assert discovered[1].block_id.startswith("b.md#")


async def test_run_contract_block_executes_sync_and_async_with_isolation(
    tmp_path: Path,
) -> None:
    marker_file = tmp_path / "recorded_module_name.txt"
    md = tmp_path / "exec.md"
    md.write_text(
        f"""```python
# run
leaked_secret = "must-not-escape"
from pathlib import Path
Path({str(marker_file)!r}).write_text(__name__, encoding="utf-8")
assert 3 * 7 == 21
```

```python
# run async
import asyncio
await asyncio.sleep(0)
assert "leaked_secret" not in globals()
```

```python
# run
assert 1 == 2
```
""",
        encoding="utf-8",
    )
    suite = parse_contract_markdown(md)
    modules_before = set(sys.modules)
    await run_contract_block(suite.blocks[0])
    recorded_name = marker_file.read_text(encoding="utf-8")
    assert recorded_name not in sys.modules
    assert set(sys.modules) == modules_before

    await run_contract_block(suite.blocks[1])
    with pytest.raises(AssertionError):
        await run_contract_block(suite.blocks[2])


async def test_run_contract_block_supports_document_view_and_db_isolation(
    tmp_path: Path,
) -> None:
    md = tmp_path / "db_contract.md"
    md.write_text(
        """```python models
from beanie import Document, View

class ContractBook(Document):
    title: str
    pages: int = 0

    class Settings:
        name = "contract_books"

class LongBook(View):
    title: str

    class Settings:
        source = ContractBook
        name = "contract_long_books"
        pipeline = [{"$match": {"pages": {"$gte": 40}}}]
```

```python seed
await ContractBook(title="Beanie Guide", pages=42).insert()
```

```python run
await ContractBook(title="Run 1 Only", pages=100).insert()
assert await ContractBook.count() == 2
assert await LongBook.count() == 2
```

```python run
assert await ContractBook.find_one(ContractBook.title == "Run 1 Only") is None
assert await ContractBook.count() == 1
long_books = await LongBook.find_all().to_list()
assert [book.title for book in long_books] == ["Beanie Guide"]
```
""",
        encoding="utf-8",
    )
    suite = parse_contract_markdown(md)
    assert len(suite.blocks) == 2
    await run_contract_block(
        suite.blocks[0],
        models_code=suite.models,
        seed_code=suite.seed,
    )
    await run_contract_block(
        suite.blocks[1],
        models_code=suite.models,
        seed_code=suite.seed,
    )


async def test_run_contract_block_supports_models_without_seed(
    tmp_path: Path,
) -> None:
    md = tmp_path / "models_no_seed.md"
    md.write_text(
        """```python models
from beanie import Document

class SimpleTag(Document):
    label: str

    class Settings:
        name = "simple_tags"
```

```python run
await SimpleTag(label="v3").insert()
assert await SimpleTag.count() == 1
```
""",
        encoding="utf-8",
    )
    suite = parse_contract_markdown(md)
    assert suite.seed == ""
    await run_contract_block(suite.blocks[0], models_code=suite.models)


async def test_run_contract_block_with_explicit_database_arg(
    db,
    tmp_path: Path,
) -> None:
    md = tmp_path / "explicit_db.md"
    md.write_text(
        """```python run
assert db is not None
assert isinstance(db.name, str) and db.name != ""
```
""",
        encoding="utf-8",
    )
    suite = parse_contract_markdown(md)
    await run_contract_block(suite.blocks[0], database=db)


async def test_run_contract_block_supports_standalone_init_beanie_block(
    tmp_path: Path,
) -> None:
    md = tmp_path / "standalone.md"
    md.write_text(
        """```python run
from beanie import Document, init_beanie

class StandaloneNote(Document):
    body: str

    class Settings:
        name = "standalone_notes"

await init_beanie(database=db, document_models=[StandaloneNote])
await StandaloneNote(body="hello").insert()
found = await StandaloneNote.find_one(StandaloneNote.body == "hello")
assert found is not None
assert found.body == "hello"
```
""",
        encoding="utf-8",
    )
    suite = parse_contract_markdown(md)
    assert len(suite.blocks) == 1
    await run_contract_block(suite.blocks[0])


def test_docs_odm_contract_runners_reuse_shared_runner_via_ast() -> None:
    docs_odm = REPOSITORY / "tests" / "docs_odm"
    assert (REPOSITORY / "tests" / "contracts" / "runner.py").is_file()
    for filename in (
        "test_contract_odm_examples_read.py",
        "test_reference_odm_read.py",
        "test_interface_odm_read.py",
    ):
        source = (docs_odm / filename).read_text(encoding="utf-8")
        tree = ast.parse(source, filename=filename)

        imported_names: set[str] = set()
        called_names: set[str] = set()
        local_run_defs: list[str] = []
        top_level_await_refs: list[int] = []

        for node in ast.walk(tree):
            if (
                isinstance(node, ast.ImportFrom)
                and node.module == "tests.contracts.runner"
            ):
                for alias in node.names:
                    imported_names.add(alias.asname or alias.name)
            elif isinstance(node, ast.Call):
                if isinstance(node.func, ast.Name):
                    called_names.add(node.func.id)
                elif isinstance(node.func, ast.Attribute):
                    called_names.add(node.func.attr)
            elif (
                isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
                and node.name == "_run"
            ):
                local_run_defs.append(node.name)
            elif (
                isinstance(node, ast.Attribute)
                and node.attr == "PyCF_ALLOW_TOP_LEVEL_AWAIT"
            ):
                top_level_await_refs.append(node.lineno)

        assert imported_names, (
            f"{filename} must import from tests.contracts.runner"
        )
        assert imported_names & called_names, (
            f"{filename} imports {sorted(imported_names)} from "
            "tests.contracts.runner but never calls them"
        )
        assert not local_run_defs, f"{filename} still defines local _run()"
        assert not top_level_await_refs, (
            f"{filename} still duplicates PyCF_ALLOW_TOP_LEVEL_AWAIT at lines "
            f"{top_level_await_refs}"
        )
