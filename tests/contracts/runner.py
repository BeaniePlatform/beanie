"""Consolidated runner for Beanie behavior contracts and embedded contract suites.

One module owns contract directory resolution, markdown block discovery, and
isolated execution (including top-level `await` and real MongoDB `Document`/
`View` suites). Missing contracts directories, files, or runnable blocks fail
loudly with `ContractsMissingError` (`UsageError`) and an actionable hint.
"""

from __future__ import annotations

import ast
import inspect
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from pymongo import AsyncMongoClient
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document, View
from beanie.exceptions import UsageError
from tests.support.database import init, server_dsn, unique_database_name
from tests.support.process import REPOSITORY
from tests.support.process_state import temporary_module

BlockMode = Literal["run", "db", "sync", "async"]

CONTRACTS_ENV_VAR = "BEANIE_CONTRACTS_DIR"
_FENCE_OPEN_RE = re.compile(r"^```([^\n]*)$")
_FENCE_CLOSE_RE = re.compile(r"^```\s*$")
_STANDALONE_MODEL_RE = re.compile(r"class \w+\((Document)\)")


class ContractsMissingError(UsageError):
    """Raised when a required contracts directory, file, or runnable block is absent."""


@dataclass(frozen=True)
class ContractBlock:
    """One runnable Python block extracted from a contract markdown file."""

    block_id: str
    path: Path
    index: int
    mode: BlockMode
    code: str


@dataclass(frozen=True)
class ContractSuite:
    """Parsed contents of a single contract markdown file."""

    path: Path
    models: str
    seed: str
    blocks: tuple[ContractBlock, ...]


def resolve_contracts_dir(
    *,
    contracts_dir: Path | str | None = None,
    subdir: str | None = None,
) -> Path:
    """Resolve and validate the contracts directory (never silently skipping).

    Uses explicit `contracts_dir` when given, otherwise `BEANIE_CONTRACTS_DIR`
    when set in the environment, otherwise `<repo>/contracts/`.
    """
    from_env = False
    if contracts_dir is not None:
        root = Path(contracts_dir)
    elif CONTRACTS_ENV_VAR in os.environ:
        from_env = True
        raw = os.environ[CONTRACTS_ENV_VAR].strip()
        if not raw:
            raise ContractsMissingError(
                f"{CONTRACTS_ENV_VAR} is set but empty.",
                hint=(
                    f"Set {CONTRACTS_ENV_VAR} to a directory containing contract "
                    "markdown files, or unset it to use contracts/."
                ),
            )
        root = Path(raw)
    else:
        root = REPOSITORY / "contracts"

    if not root.exists():
        raise ContractsMissingError(
            f"Contracts directory does not exist: {root}",
            hint=(
                f"Create contracts/ in the repository or set {CONTRACTS_ENV_VAR} "
                "to an existing contracts directory."
            ),
        )
    if not root.is_dir():
        source_hint = (
            f"Point {CONTRACTS_ENV_VAR} to a directory containing contract .md files."
            if from_env
            else "Pass a directory path containing contract .md files."
        )
        raise ContractsMissingError(
            f"Contracts path is not a directory: {root}",
            hint=source_hint,
        )

    if subdir is None:
        return root

    target = root / subdir
    if not target.exists() or not target.is_dir():
        raise ContractsMissingError(
            f"Contracts subdirectory does not exist: {target}",
            hint=(
                f"Ensure contracts/{subdir} exists in the repository or set "
                f"{CONTRACTS_ENV_VAR} to a contracts root containing {subdir}/."
            ),
        )
    return target


def discover_contract_files(
    *,
    contracts_dir: Path | str | None = None,
    subdir: str | None = None,
) -> tuple[Path, ...]:
    """Return all `.md` files under the contracts directory in sorted order."""
    root = resolve_contracts_dir(contracts_dir=contracts_dir, subdir=subdir)
    files = tuple(sorted(p for p in root.rglob("*.md") if p.is_file()))
    if not files:
        raise ContractsMissingError(
            f"No contract .md files found in {root}.",
            hint=(
                "Add contract .md files under contracts/ or set "
                f"{CONTRACTS_ENV_VAR} to a populated contracts directory."
            ),
        )
    return files


def _classify_runnable_block(
    fence_tag: str | None, body: str
) -> BlockMode | None:
    first_non_empty = next(
        (line.strip() for line in body.splitlines() if line.strip()),
        "",
    )
    if first_non_empty == "# not run":
        return None
    if first_non_empty == "# run db":
        return "db"
    if first_non_empty == "# run async":
        return "async"
    if first_non_empty == "# run":
        return "sync"
    if fence_tag == "run":
        return "run"
    return None


def parse_contract_markdown(path: Path) -> ContractSuite:
    """Parse `models`, `seed`, and runnable blocks from one contract `.md` file."""
    if not path.is_file():
        raise ContractsMissingError(
            f"Contract markdown file does not exist: {path}",
            hint=(
                "Provide an existing contract .md file under contracts/ or "
                f"check {CONTRACTS_ENV_VAR}."
            ),
        )

    lines = path.read_text(encoding="utf-8").splitlines()
    models_parts: list[str] = []
    seed_parts: list[str] = []
    blocks: list[ContractBlock] = []

    in_fence = False
    fence_lang = ""
    fence_tag: str | None = None
    buf: list[str] = []

    for line in lines:
        if not in_fence:
            match = _FENCE_OPEN_RE.match(line)
            if match is not None:
                tokens = match.group(1).strip().split()
                fence_lang = tokens[0].lower() if tokens else ""
                fence_tag = tokens[1].lower() if len(tokens) > 1 else None
                buf = []
                in_fence = True
            continue

        if _FENCE_CLOSE_RE.match(line) is not None:
            body = "\n".join(buf) + "\n" if buf else ""
            if fence_lang in {"python", "py"}:
                if fence_tag == "models":
                    models_parts.append(body)
                elif fence_tag == "seed":
                    seed_parts.append(body)
                else:
                    mode = _classify_runnable_block(fence_tag, body)
                    if mode is not None:
                        index = len(blocks)
                        blocks.append(
                            ContractBlock(
                                block_id=f"{path.name}#{index}",
                                path=path,
                                index=index,
                                mode=mode,
                                code=body,
                            )
                        )
            in_fence = False
            fence_lang = ""
            fence_tag = None
            buf = []
        else:
            buf.append(line)

    return ContractSuite(
        path=path,
        models="\n".join(models_parts),
        seed="\n".join(seed_parts),
        blocks=tuple(blocks),
    )


def discover_contract_blocks(
    *,
    contracts_dir: Path | str | None = None,
    subdir: str | None = None,
) -> tuple[ContractBlock, ...]:
    """Discover every runnable block across all `.md` files in sorted order."""
    root = resolve_contracts_dir(contracts_dir=contracts_dir, subdir=subdir)
    files = discover_contract_files(contracts_dir=root)
    blocks: list[ContractBlock] = []
    for md_path in files:
        blocks.extend(parse_contract_markdown(md_path).blocks)
    if not blocks:
        raise ContractsMissingError(
            f"No runnable contract blocks found in {root}.",
            hint=(
                "Mark runnable Python blocks with a ```python run fence or a "
                "'# run' / '# run db' / '# run async' comment."
            ),
        )
    return tuple(blocks)


async def exec_top_level_await(
    code: str,
    namespace: dict[str, Any],
    *,
    filename: str = "<contract>",
) -> None:
    """Compile and execute Python code supporting top-level `await`."""
    compiled = compile(
        code, filename, "exec", flags=ast.PyCF_ALLOW_TOP_LEVEL_AWAIT
    )
    result = eval(compiled, namespace)
    if inspect.isawaitable(result):
        await result


def _discover_module_models(
    namespace: dict[str, Any], module_name: str
) -> list[type[Document] | type[View]]:
    return [
        value
        for value in namespace.values()
        if isinstance(value, type)
        and issubclass(value, (Document, View))
        and value not in (Document, View)
        and value.__module__ == module_name
    ]


async def run_example_code(
    code: str,
    *,
    database: AsyncDatabase[Any] | None = None,
    models_code: str = "",
    seed_code: str = "",
    module_prefix: str = "contract",
    filename: str = "<contract>",
) -> None:
    """Run one contract or docs example in an isolated temporary module."""
    with temporary_module(module_prefix) as module:
        namespace = module.__dict__
        is_standalone_init = (
            "init_beanie(database=db" in code
            and _STANDALONE_MODEL_RE.search(code) is not None
        )

        if not models_code.strip() or is_standalone_init:
            if database is not None:
                namespace["db"] = database
                await exec_top_level_await(code, namespace, filename=filename)
                return
            if is_standalone_init:
                db_name = unique_database_name(module_prefix)
                client: AsyncMongoClient[Any] = AsyncMongoClient(server_dsn())
                async with client:
                    namespace["db"] = client[db_name]
                    try:
                        await exec_top_level_await(
                            code, namespace, filename=filename
                        )
                    finally:
                        await client.drop_database(db_name)
                return
            await exec_top_level_await(code, namespace, filename=filename)
            return

        exec(compile(models_code, "<models>", "exec"), namespace)
        classes = _discover_module_models(namespace, module.__name__)
        async with init(*classes) as thrown:
            namespace["db"] = thrown.database
            if seed_code.strip():
                await exec_top_level_await(
                    seed_code, namespace, filename="<seed>"
                )
            await exec_top_level_await(code, namespace, filename=filename)


async def run_contract_block(
    block: ContractBlock,
    *,
    models_code: str = "",
    seed_code: str = "",
    database: AsyncDatabase[Any] | None = None,
) -> None:
    """Execute one parsed `ContractBlock` with optional models/seed setup."""
    await run_example_code(
        block.code,
        database=database,
        models_code=models_code,
        seed_code=seed_code,
        module_prefix="contract",
        filename=block.block_id,
    )
