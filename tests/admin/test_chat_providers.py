"""Unit tests for the chat provider table, pydantic-ai resolution, extras, and assistant docs."""

from __future__ import annotations

import contextlib
import os
import pkgutil
import re
import subprocess
import sys
import tomllib
from importlib.metadata import metadata
from importlib.util import find_spec
from pathlib import Path
from typing import Any, get_args

import pytest

from beanie.exceptions import (
    AssistantError,
    AssistantKeyNotFoundError,
    AssistantProviderNotFoundError,
)
from beanie.platform.admin import _assistant, _keys, _providers
from beanie.platform.admin._assistant import (
    _not_installed,
    default_model_factory,
)
from beanie.platform.admin._key_vault import MemoryKeyVault
from beanie.platform.admin._keys import ProviderKeys, Secret
from tests.support.process import REPOSITORY

pytestmark = pytest.mark.unit

PAGE = REPOSITORY / "docs" / "batteries" / "admin-assistant.md"
KEY = Secret("sk-test-0123456789abcdef")
ANN = ("ann", "session-1")
CORE_PROVIDERS = {"anthropic", "openai", "google", "mistral", "cohere", "groq"}
INFRASTRUCTURE = {"gateway", "openai-compatible"}


def rows() -> list[Any]:
    return list(_providers.TABLE)


def keyed() -> list[Any]:
    return [row for row in rows() if row.env]


def keyless() -> list[Any]:
    return [row for row in rows() if not row.env]


# ------------------------------------------------------------ the table itself


def test_the_names_are_unique_plain_words() -> None:
    names = [row.name for row in rows()]
    assert len(names) == len(set(names))
    assert all(re.fullmatch(r"[a-z][a-z0-9-]*", name) for name in names)


def test_the_core_providers_are_in_the_table() -> None:
    assert CORE_PROVIDERS | {"ollama"} <= {row.name for row in rows()}


def test_far_more_than_the_core_six_are_offered() -> None:
    assert len(rows()) >= 20


def test_ollama_is_the_one_row_without_a_key() -> None:
    assert [row.name for row in keyless()] == ["ollama"]


def test_a_key_variable_is_an_upper_case_name_and_a_row_has_a_default_model() -> (
    None
):
    for row in rows():
        assert row.default_model.strip(), row.name
        for variable in row.env:
            assert re.fullmatch(r"[A-Z][A-Z0-9_]*", variable), row.name


def test_the_core_variables_and_their_order_stay() -> None:
    by_name = {row.name: row.env for row in rows()}
    assert by_name["anthropic"] == ("ANTHROPIC_API_KEY",)
    assert by_name["openai"] == ("OPENAI_API_KEY",)
    assert by_name["google"] == ("GEMINI_API_KEY", "GOOGLE_API_KEY")
    assert by_name["mistral"] == ("MISTRAL_API_KEY",)
    assert by_name["cohere"] == ("CO_API_KEY", "COHERE_API_KEY")
    assert by_name["groq"] == ("GROQ_API_KEY",)


# ------------------------------------------- the table against pydantic-ai


def test_every_row_is_a_provider_that_pydantic_ai_knows() -> None:
    from pydantic_ai.providers import infer_provider_class

    for row in rows():
        # the package may be missing here: the name is known all the same;
        # an unknown name raises ValueError and fails the test
        with contextlib.suppress(ImportError):
            infer_provider_class(row.name)


def test_every_variable_of_a_row_is_read_by_the_provider_of_pydantic_ai() -> (
    None
):
    """The variable that the panel shows is the one that the provider would
    read itself: a variable that pydantic-ai does not know would mislead.
    The source of the provider is read as text (its package may be missing)."""
    for row in keyed():
        spec = find_spec(f"pydantic_ai.providers.{row.name.replace('-', '_')}")
        if spec is None or spec.origin is None:
            spec = find_spec("pydantic_ai.providers.openai_compatible")
        assert spec is not None, row.name
        assert spec.origin is not None, row.name
        source = Path(spec.origin).read_text("utf-8")
        assert f"'{row.env[0]}'" in source, (row.name, row.env)


def _listed_models() -> dict[str, list[str]]:
    """The prefixes of `KnownModelName`, each with the models it lists."""
    from pydantic_ai.models import KnownModelName

    found: dict[str, list[str]] = {}

    def walk(tp: Any) -> None:
        for arg in get_args(tp):
            if isinstance(arg, str):
                if ":" in arg:
                    prefix, model = arg.split(":", 1)
                    found.setdefault(prefix, []).append(model)
            else:
                walk(arg)

    walk(getattr(KnownModelName, "__value__", KnownModelName))
    return found


def _known_prefixes() -> set[str]:
    """The names of the providers of the installed pydantic-ai."""
    import pydantic_ai.providers as package

    modules = {
        module.name.replace("_", "-")
        for module in pkgutil.iter_modules(package.__path__)
        if not module.name.startswith("_")
    }
    names = set(_listed_models()) | modules
    return {n for n in names if not n.startswith("gateway/")} - INFRASTRUCTURE


def test_every_provider_of_pydantic_ai_is_offered_or_left_out_with_a_reason() -> (
    None
):
    left_out = _providers.NOT_OFFERED
    offered = {row.name for row in rows()}
    known = _known_prefixes()
    unknown = known - offered - set(left_out)
    assert unknown == set()


def test_a_name_is_offered_or_left_out_not_both() -> None:
    assert {row.name for row in rows()} & set(_providers.NOT_OFFERED) == set()


def test_every_reason_is_a_sentence_and_names_a_provider_that_still_exists() -> (
    None
):
    from pydantic_ai.providers import infer_provider_class

    known = _known_prefixes()
    for name, reason in _providers.NOT_OFFERED.items():
        assert len(reason.split()) >= 3, name
        if name in known:
            with contextlib.suppress(ImportError):
                infer_provider_class(name)


def test_the_default_model_is_one_that_pydantic_ai_lists_for_the_provider() -> (
    None
):
    kept: set[str] = set()
    listed = _listed_models()
    checked = 0
    for row in rows():
        if row.name in listed and row.name not in kept:
            assert row.default_model in listed[row.name], row.name
            checked += 1
    assert checked >= 8


def test_openai_and_openrouter_default_to_gpt_6_1_sol() -> None:
    assert _providers.BY_NAME["openai"].default_model == "gpt-6.1-sol"
    assert (
        _providers.BY_NAME["openrouter"].default_model == "openai/gpt-6.1-sol"
    )


def test_google_defaults_to_gemini_3_8_flash() -> None:
    assert _providers.BY_NAME["google"].default_model == "gemini-3.8-flash"


def test_a_gateway_name_is_never_offered() -> None:
    assert not [row for row in rows() if row.name.startswith("gateway/")]


def test_the_default_model_of_every_row_is_made_by_pydantic_ai() -> None:
    from pydantic_ai.models import infer_model
    from pydantic_ai.providers import infer_provider_class

    def make_provider(name: str) -> Any:
        provider_cls: Any = infer_provider_class(name)
        return provider_cls(api_key="sk-test-0123456789abcdef")

    made = 0
    for row in keyed():
        try:
            model = infer_model(
                f"{row.name}:{row.default_model}",
                provider_factory=make_provider,
            )
        except ImportError:
            continue
        assert model.model_name == row.default_model, row.name
        made += 1
    assert made >= 3


# ------------------------------------------ the extras (the install column)


def test_the_extra_of_a_row_is_an_extra_of_pydantic_ai_slim() -> None:
    extras = set(metadata("pydantic-ai-slim").get_all("Provides-Extra") or ())
    for row in rows():
        assert row.extra in extras, (row.name, row.extra)


def test_the_extra_admin_chat_installs_what_the_rows_marked_for_it_need() -> (
    None
):
    declared = tomllib.loads(
        (REPOSITORY / "pyproject.toml").read_text("utf-8")
    )["project"]["optional-dependencies"]["admin-chat"]
    assert len(declared) == 1
    match = re.fullmatch(r"pydantic-ai-slim\[([^\]]*)\]>=[0-9.]+", declared[0])
    assert match is not None, declared
    installed = set(match.group(1).split(","))
    wanted = {row.extra for row in rows() if row.in_admin_chat}
    assert installed == wanted
    assert {"anthropic", "openai", "google"} <= wanted


def test_a_provider_that_the_extra_does_not_install_is_marked() -> None:
    outside = {row.name for row in rows() if not row.in_admin_chat}
    assert {"mistral", "cohere", "groq"} <= outside


# --------------------------------------------- one table, two users (no copy)


def test_the_keys_page_lists_exactly_the_rows_with_a_key() -> None:
    assert set(_keys.PROVIDERS) == {row.name for row in keyed()}
    for row in keyed():
        assert _keys.PROVIDERS[row.name] == row.env


async def test_the_keys_page_rows_are_the_table() -> None:
    keys = ProviderKeys(MemoryKeyVault(), env={})
    shown = {row.provider for row in await keys.rows(ANN)}
    assert shown == {row.name for row in keyed()}


async def test_a_key_of_a_new_provider_is_read_from_its_variable() -> None:
    row = next(r for r in keyed() if r.name not in CORE_PROVIDERS)
    found = ProviderKeys(
        MemoryKeyVault(), env={row.env[0]: "sk-env-0123456789abcd"}
    )
    resolved = await found.resolve(ANN, row.name)
    assert resolved is not None
    assert resolved.reveal() == "sk-env-0123456789abcd"
    shown = {r.provider: r for r in await found.rows(ANN)}[row.name]
    assert shown.env_name == row.env[0]
    assert shown.active == "env"


def test_the_chat_lists_exactly_the_rows_of_the_table() -> None:
    assert tuple(_assistant.CHAT_PROVIDERS) == tuple(
        row.name for row in rows()
    )
    assert {
        row.name: row.default_model for row in rows()
    } == _assistant.DEFAULT_MODELS
    assert set(_assistant.KEYLESS) == {row.name for row in keyless()}


def test_the_keys_page_needs_no_pydantic_ai() -> None:
    code = (
        "import sys; sys.modules['pydantic_ai'] = None; "
        "import beanie.platform.admin._providers, beanie.platform.admin._keys"
    )
    done = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        env={
            **os.environ,
            "PYTHONPATH": f"{REPOSITORY}{os.pathsep}{REPOSITORY / 'notebook'}",
        },
    )
    assert done.returncode == 0, done.stderr[-500:]


# -------------------------------------------------------------- the chat model


def _installed(row: Any) -> bool:
    from pydantic_ai.providers import infer_provider_class

    try:
        infer_provider_class(row.name)
    except ImportError:
        return False
    return True


def _model(provider: str, key: Secret | None = KEY) -> Any:
    model = "openai/some-model" if provider == "openrouter" else "some-model"
    return default_model_factory(provider, model, key)


def test_a_model_is_made_for_every_provider_whose_package_is_installed() -> (
    None
):
    made = [
        row.name for row in keyed() if _installed(row) and _model(row.name)
    ]
    assert len(made) >= 4


@pytest.mark.parametrize("provider", ["anthropic", "openai", "deepseek"])
def test_the_key_of_the_person_reaches_the_client_of_the_provider(
    provider: str,
) -> None:
    model = _model(provider)
    assert model.model_name == "some-model"
    assert model.client.api_key == KEY.reveal()


def test_every_provider_with_a_key_refuses_to_start_without_one() -> None:
    refused = 0
    for row in keyed():
        if not _installed(row):
            continue
        with pytest.raises(AssistantKeyNotFoundError) as caught:
            _model(row.name, None)
        assert caught.value.beanie_hint
        refused += 1
    assert refused >= 4


def test_a_provider_that_is_not_in_the_table_is_refused_with_the_list() -> (
    None
):
    with pytest.raises(AssistantProviderNotFoundError) as caught:
        default_model_factory("not-a-provider", "m", KEY)
    assert (
        caught.value.beanie_hint
        == "Choose one of the providers the assistant lists."
    )


def test_a_name_that_pydantic_ai_knows_but_the_table_leaves_out_is_refused() -> (
    None
):
    left_out = next(iter(_providers.NOT_OFFERED))
    with pytest.raises(AssistantProviderNotFoundError) as caught:
        default_model_factory(left_out, "m", KEY)
    assert caught.value.beanie_hint


def test_the_address_of_ollama_comes_from_its_variable(
    monkeypatch: Any,
) -> None:
    monkeypatch.setenv("OLLAMA_BASE_URL", "http://ollama.example:1234/v1")
    model: Any = default_model_factory("ollama", "llama", None)
    assert "ollama.example" in str(model.client.base_url)
    monkeypatch.delenv("OLLAMA_BASE_URL")
    model = default_model_factory("ollama", "llama", None)
    assert ":11434" in str(model.client.base_url)


def test_a_missing_package_names_the_command_and_the_key_variable() -> None:
    missing = [row for row in rows() if not _installed(row)]
    for row in missing:
        with pytest.raises(AssistantError) as caught:
            default_model_factory(row.name, "m", KEY)
        said = f"{caught.value} {caught.value.beanie_hint}"
        assert f"pip install 'pydantic-ai-slim[{row.extra}]'" in said, row.name
        if row.env:
            assert row.env[0] in said, row.name


def test_the_message_of_a_missing_package_is_built_from_the_row() -> None:
    for row in rows():
        error = _not_installed(row, ModuleNotFoundError("x"))
        said = f"{error} {error.beanie_hint}"
        command = (
            "pip install 'beanie[admin-chat]'"
            if row.in_admin_chat
            else f"pip install 'pydantic-ai-slim[{row.extra}]'"
        )
        assert command in said, row.name
        if row.env:
            assert row.env[0] in said, row.name


# ------------------------------------------------------------------ the page


def _page_rows() -> dict[str, list[str]]:
    found: dict[str, list[str]] = {}
    for line in PAGE.read_text("utf-8").splitlines():
        cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
        if line.startswith("|") and len(cells) >= 4:
            found[cells[0].strip("`")] = cells
    return found


def test_the_page_has_one_table_row_for_every_provider() -> None:
    page = _page_rows()
    for row in rows():
        assert row.name in page, row.name


def test_the_page_row_names_the_variables_the_default_model_and_the_install() -> (
    None
):
    page = _page_rows()
    for row in rows():
        cells = " ".join(page[row.name])
        for variable in row.env:
            assert variable in cells, (row.name, variable)
        assert row.default_model in cells, row.name
        if row.in_admin_chat:
            assert "beanie[admin,admin-chat]" in cells, row.name
        else:
            assert f"pydantic-ai-slim[{row.extra}]" in cells, row.name


def test_the_page_no_longer_lists_six_variables_by_hand() -> None:
    text = PAGE.read_text("utf-8")
    assert "`MISTRAL_API_KEY`, `CO_API_KEY`, `GROQ_API_KEY`." not in text
    assert "Anthropic, OpenAI, Google, and local models" not in text
