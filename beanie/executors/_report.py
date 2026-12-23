"""`beanie sensitive`: the fields of the models marked `Sensitive[T]`."""

from __future__ import annotations

import click

from beanie.executors._common import load_models_or_stop
from beanie.platform.introspection._sensitive_fields import (
    ReportFormat,
    render_report,
    sensitive_fields,
)


@click.command(name="sensitive")
@click.option(
    "--models",
    "model_modules",
    multiple=True,
    required=True,
    help="Dotted path of a module with Beanie documents, for example "
    "myapp.models. Repeatable.",
)
@click.option(
    "--format",
    "output_format",
    type=click.Choice([f.value for f in ReportFormat]),
    default="table",
    show_default=True,
)
def sensitive_command(
    model_modules: tuple[str, ...], output_format: str
) -> None:
    """List the fields marked Sensitive[T] (model, field, label,
    encrypted). No value is read: the report comes from the models."""
    models = load_models_or_stop(model_modules)
    click.echo(
        render_report(sensitive_fields(models), ReportFormat(output_format)),
        nl=False,
    )
