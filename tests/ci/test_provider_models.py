"""CI invariant: default models in `beanie.platform.admin._providers.TABLE` must not be
marked deprecated in the installed `pydantic_ai` release."""

from __future__ import annotations

from typing import Any

import pytest

from beanie.platform.admin import _providers

pytestmark = pytest.mark.unit


def _make_provider(name: str) -> Any:
    from pydantic_ai.providers import infer_provider_class

    provider_cls: Any = infer_provider_class(name)
    if name == "ollama":
        return provider_cls(base_url="http://ollama.example/v1")
    return provider_cls(api_key="sk-test-0123456789abcdef")


def _model_deprecation(provider_name: str, model_name: str) -> Any:
    from pydantic_ai.models import infer_model

    model = infer_model(
        f"{provider_name}:{model_name}",
        provider_factory=_make_provider,
    )
    profile = model.profile
    if isinstance(profile, dict):
        return profile.get("deprecation")
    return getattr(profile, "deprecation", None)


def test_no_default_provider_model_is_deprecated_in_pydantic_ai() -> None:
    pytest.importorskip("pydantic_ai")

    kept: set[str] = set()
    deprecated: list[str] = []
    checked = 0
    for row in _providers.TABLE:
        if row.name in kept:
            continue
        try:
            info = _model_deprecation(row.name, row.default_model)
        except ImportError:
            continue
        checked += 1
        if info is not None:
            deprecated.append(
                f"{row.name}:{row.default_model} "
                f"(retirement={info.retirement_date}, "
                f"replacement={info.replacement!r})"
            )
    assert checked >= 3
    assert deprecated == [], (
        "Deprecated default models in beanie.platform.admin._providers.TABLE:\n  "
        + "\n  ".join(deprecated)
    )


def test_deprecated_model_check_catches_retired_gpt_5() -> None:
    pytest.importorskip("pydantic_ai")

    info = _model_deprecation("openai", "gpt-5")
    assert info is not None
    assert info.replacement == "gpt-6.1-sol"
