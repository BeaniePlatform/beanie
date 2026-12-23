"""
`beanie auth keys new`: make a signing key for the JWTs of `beanie.auth`.

The library never makes or stores a private key on its own, so the key is
yours to keep outside the database (a secret store, a Docker secret, a file
with the mode 600). The key goes to stdout (or to `--out`), what you need to
know about it goes to stderr, so that `beanie auth keys new > jwt.pem` is clean.
"""

from __future__ import annotations

import contextlib
import os
import tempfile
from datetime import UTC, datetime
from typing import Any

import click

from beanie._odm.utils.error_text import with_hint
from beanie.exceptions import BeanieError, MissingDependencyError


def _key_code() -> Any:
    """`beanie.auth.keys`, imported when a command needs it, so that
    `beanie --help` imports no key code. The one list of algorithms is
    `beanie.auth.keys.ALGORITHMS`."""
    try:
        import beanie.auth.keys as keys
    except MissingDependencyError as error:
        raise click.ClickException(error.message) from error
    return keys


class _Algorithm(click.ParamType):
    """An algorithm of `beanie.auth.keys.ALGORITHMS`, checked when the value
    is read (a `click.Choice` needs the list when the option is declared)."""

    name = "alg"

    def convert(
        self,
        value: Any,
        param: click.Parameter | None,
        ctx: click.Context | None,
    ) -> Any:
        choice = click.Choice(_key_code().ALGORITHMS)
        return choice.convert(value, param, ctx)


@click.group("auth")
def auth_group() -> None:
    """Tools for beanie.auth."""


@auth_group.group("keys")
def keys_group() -> None:
    """Signing keys for JWTs."""


def _write(path: str, text: str, *, force: bool) -> None:
    """Write `text` to `path` with the mode 600, whatever the file was before:
    a new file is made with the mode, a file that is replaced (`--force`) is
    replaced by a new one made beside it, so an old mode (644) is not kept.
    A folder that is missing or refuses is a message, not a traceback."""
    try:
        if force:
            _replace(path, text)
        else:
            _create(path, text)
    except FileExistsError as error:
        raise click.ClickException(
            f"{path} exists, it was not touched (use --force to replace it)"
        ) from error
    except OSError as error:
        raise click.ClickException(
            f"cannot write {path}: {error.strerror or error}"
        ) from error


def _create(path: str, text: str) -> None:
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    descriptor = os.open(path, flags, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
        handle.write(text)


def _replace(path: str, text: str) -> None:
    folder = os.path.dirname(os.path.abspath(path))
    descriptor, temporary = tempfile.mkstemp(
        dir=folder, prefix=".beanie-key-"
    )  # made with the mode 600
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            handle.write(text)
        os.replace(temporary, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(temporary)
        raise


@keys_group.command("new")
@click.option(
    "--alg",
    type=_Algorithm(),
    default="ES256",
    show_default=True,
    help="ES256 is understood by almost every library and gateway.",
)
@click.option(
    "--kid",
    default=None,
    help="The key id, 1 to 64 characters. Default: the current year and month.",
)
@click.option(
    "--out",
    type=click.Path(dir_okay=False),
    default=None,
    help="Write the key to this file (mode 600) instead of stdout.",
)
@click.option("--force", is_flag=True, help="Replace the --out file.")
def new_key(alg: str, kid: str | None, out: str | None, force: bool) -> None:
    """Make a new signing key and print it as PEM text."""
    signing_key = _key_code().SigningKey
    chosen = datetime.now(UTC).strftime("%Y-%m") if kid is None else kid
    try:
        key = signing_key.generate(alg, kid=chosen)
    except BeanieError as error:
        raise click.ClickException(with_hint(error)) from error
    pem = key.to_pem()
    if out is not None:
        _write(out, pem, force=force)
    else:
        click.echo(pem, nl=False)
    click.echo(f"kid: {chosen}", err=True)
    click.echo(f"alg: {alg}", err=True)
    click.echo(
        "Keep this key outside the database, in a secret store. Use it with\n"
        f"SigningKey.from_pem(pem, kid={chosen!r}) in a KeyRing.",
        err=True,
    )
