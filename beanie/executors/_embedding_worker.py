"""`beanie embedding-worker`: keep the vectors of one model up to date."""

from __future__ import annotations

import asyncio
import contextlib
import importlib
import logging
from typing import Any

import click
from pymongo import AsyncMongoClient

from beanie._env_names import DB_ENV_NAMES
from beanie._odm.utils.error_text import with_hint
from beanie.documents import Document
from beanie.embedding_worker import (
    _LEASE_SECONDS,
    _check_options,
    run_embedding_worker,
)
from beanie.exceptions import BeanieError, UsageError
from beanie.executors._common import (
    connection_options,
    env_value,
    guarded,
    resolve_uri,
)
from beanie.platform.introspection._inspector import scrub


def _load_model(spec: str) -> type[Document]:
    """The Document class that `module:Class` names, or a clean error."""
    module_name, _, class_name = spec.partition(":")
    if not class_name:
        raise click.ClickException("the model must be given as module:Class")
    try:
        module = importlib.import_module(module_name)
    except ImportError as exc:
        raise click.ClickException(
            f"cannot import the module '{module_name}' of {spec}: {exc}"
        ) from exc
    model = getattr(module, class_name, None)
    if model is None:
        raise click.ClickException(
            f"the module '{module_name}' has no '{class_name}'"
        )
    if not (isinstance(model, type) and issubclass(model, Document)):
        raise click.ClickException(f"{spec} is not a Beanie Document")
    return model


async def _serve(
    model: type[Document],
    uri: str,
    database: str | None,
    timeout_ms: int,
    batch_size: int,
    max_wait: float,
    retries: int,
    lease_seconds: float,
) -> None:
    from beanie import init_beanie
    from beanie.platform.access._connect import pick_database

    client: AsyncMongoClient[Any]
    async with AsyncMongoClient(
        uri, serverSelectionTimeoutMS=timeout_ms
    ) as client:
        await init_beanie(
            database=pick_database(client, database),
            document_models=[model],
            skip_search_indexes=True,
        )
        await run_embedding_worker(
            model,
            batch_size=batch_size,
            max_wait=max_wait,
            retries=retries,
            lease_seconds=lease_seconds,
        )


@click.command(name="embedding-worker")
@click.argument("model")
@connection_options
@click.option("--batch-size", default=32, show_default=True, type=int)
@click.option("--max-wait", default=2.0, show_default=True, type=float)
@click.option("--retries", default=3, show_default=True, type=int)
@click.option(
    "--lease-seconds",
    default=_LEASE_SECONDS,
    show_default=True,
    type=float,
)
def embedding_worker_command(
    model: str,
    uri: str | None,
    uri_env: str | None,
    uri_file: str | None,
    database: str | None,
    connect_timeout_ms: int,
    batch_size: int,
    max_wait: float,
    retries: int,
    lease_seconds: float,
) -> None:
    """Keep the vectors of one Beanie model up to date.

    MODEL is the Document class as module:Class. Run exactly one worker per
    collection; it needs a replica set.
    """
    document = _load_model(model)
    try:
        _check_options(
            batch_size=batch_size,
            max_wait=max_wait,
            retries=retries,
            lease_seconds=lease_seconds,
        )
    except UsageError as error:
        raise click.ClickException(with_hint(error)) from error
    connection = resolve_uri(uri, uri_env, uri_file)
    logging.getLogger().setLevel(logging.INFO)

    def run() -> None:
        # the worker's own errors and a missing provider package are named
        # here, so `guarded` does not turn them into other messages
        try:
            asyncio.run(
                _serve(
                    document,
                    connection,
                    database or env_value(DB_ENV_NAMES),
                    connect_timeout_ms,
                    batch_size,
                    max_wait,
                    retries,
                    lease_seconds,
                )
            )
        except BeanieError as error:
            raise click.ClickException(scrub(with_hint(error))) from error
        except ImportError as error:
            raise click.ClickException(
                f"a package the worker needs is missing: {error}"
            ) from error

    with contextlib.suppress(KeyboardInterrupt):
        guarded(run)
