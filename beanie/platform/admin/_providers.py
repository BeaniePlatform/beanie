"""The AI providers of the admin panel, in ONE table.

The Keys page and the chat read this table and nothing else: a provider is a
row here (its name, the variables that may hold its key, its default model
and the extra of `pydantic-ai-slim` that installs its package). The model is
made by pydantic-ai's own resolution (`infer_model`), so Beanie has no
builder for each provider.

The table imports nothing of pydantic-ai: the Keys page works without the
`admin-chat` extra, so the rows cannot be read from pydantic-ai at import.
What pydantic-ai gives is checked instead, by `tests/admin/
test_chat_providers_978.py`, against the installed version:
- the NAMES: every prefix of its `KnownModelName` and every module of
  `pydantic_ai.providers` must be a row here or a line of `NOT_OFFERED`, so
  a provider that pydantic-ai adds fails the test until it is sorted; every
  name here must be accepted by its `infer_provider_class`, so one that it
  removes fails too;
- the EXTRA: must be an extra of `pydantic-ai-slim`;
- the DEFAULT MODEL: where `KnownModelName` lists models of the provider, the
  default is one of them (openai and google keep the defaults of the chat
  from before this table);
- the KEY: the first variable is read by the provider's own source.
Only what pydantic-ai does not give is written by hand: the variables of the
key beyond the first, the default model of a provider that it lists no model
for, and the choice of which providers the panel offers.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class ChatProvider:
    name: str  # the prefix of the model id of pydantic-ai: "mistral:..."
    env: tuple[str, ...]  # variables of the key, first wins; () is keyless
    default_model: str
    extra: str  # the extra of pydantic-ai-slim that installs the package
    in_admin_chat: bool  # the extra beanie[admin-chat] installs it too


def _row(
    name: str,
    env: tuple[str, ...],
    default_model: str,
    extra: str | None = None,
    own_extra: bool = True,
) -> ChatProvider:
    """A row. A provider with an API like OpenAI's has no package of its
    own: it uses the one of `openai` (`own_extra=False`)."""
    package = extra or name
    return ChatProvider(
        name=name,
        env=env,
        default_model=default_model,
        extra=package if own_extra else "openai",
        in_admin_chat=package in ("anthropic", "openai", "google")
        or not own_extra,
    )


TABLE: tuple[ChatProvider, ...] = (
    _row("anthropic", ("ANTHROPIC_API_KEY",), "claude-sonnet-5-5"),
    _row("openai", ("OPENAI_API_KEY",), "gpt-6.1-sol"),
    _row("google", ("GEMINI_API_KEY", "GOOGLE_API_KEY"), "gemini-3.8-flash"),
    _row("mistral", ("MISTRAL_API_KEY",), "mistral-large-latest"),
    _row("cohere", ("CO_API_KEY", "COHERE_API_KEY"), "command-a-03-2025"),
    _row("groq", ("GROQ_API_KEY",), "openai/gpt-oss-120b"),
    _row("xai", ("XAI_API_KEY",), "grok-4.3"),
    _row("openrouter", ("OPENROUTER_API_KEY",), "openai/gpt-6.1-sol"),
    _row("huggingface", ("HF_TOKEN",), "Qwen/Qwen3.8-27B"),
    _row("cerebras", ("CEREBRAS_API_KEY",), "gpt-oss-120b"),
    _row("zai", ("ZAI_API_KEY",), "glm-5.3"),
    _row("crusoe", ("CRUSOE_API_KEY",), "openai/gpt-oss-120b"),
    _row("deepseek", ("DEEPSEEK_API_KEY",), "deepseek-flash", own_extra=False),
    _row(
        "together",
        ("TOGETHER_API_KEY",),
        "meta-llama/Llama-3.3-70B-Instruct-Turbo",
        own_extra=False,
    ),
    _row(
        "fireworks",
        ("FIREWORKS_API_KEY",),
        "accounts/fireworks/models/llama-v3p3-70b-instruct",
        own_extra=False,
    ),
    _row(
        "moonshotai",
        ("MOONSHOTAI_API_KEY",),
        "kimi-k3",
        own_extra=False,
    ),
    _row(
        "nebius",
        ("NEBIUS_API_KEY",),
        "meta-llama/Llama-3.3-70B-Instruct",
        own_extra=False,
    ),
    _row("ovhcloud", ("OVHCLOUD_API_KEY",), "gpt-oss-120b", own_extra=False),
    _row(
        "sambanova",
        ("SAMBANOVA_API_KEY",),
        "Meta-Llama-3.3-70B-Instruct",
        own_extra=False,
    ),
    _row(
        "alibaba",
        ("ALIBABA_API_KEY", "DASHSCOPE_API_KEY"),
        "qwen-max",
        own_extra=False,
    ),
    _row(
        "vercel",
        ("VERCEL_AI_GATEWAY_API_KEY",),
        "anthropic/claude-sonnet-4",
        own_extra=False,
    ),
    _row("ollama", (), "llama3.1", own_extra=False),
)

# The providers of pydantic-ai that the panel does not offer, each with the
# reason. A name here is a name of pydantic-ai today (a test checks it).
NOT_OFFERED: dict[str, str] = {
    "openai-chat": "the same provider as openai, a variant of its API",
    "openai-responses": "the same provider as openai, a variant of its API",
    "openai-decisions": "the same provider as openai, a variant of its API",
    "openai-codex": "signs in with an account, not with a key",
    "openai-chatgpt": "signs in with an account, not with a key",
    "azure": "needs an endpoint and a version besides the key",
    "azure-responses": "needs an endpoint and a version besides the key",
    "google-interactions": "the same provider as google, a variant of its API",
    "google-decisions": "the same provider as google, a variant of its API",
    "google-cloud": "uses the credentials of the machine, not a key",
    "bedrock": "uses the credentials of the machine (AWS), not a key",
    "bedrock-mantle": "uses the credentials of the machine (AWS), not a key",
    "cloudflare": "needs an account id besides the token",
    "cloudflare-decisions": "needs an account id besides the token",
    "snowflake": "needs an account and a token that is not an API key",
    "litellm": "needs the address of a LiteLLM server",
    "vllm": "needs the address of a server of your own",
    "github": "pydantic-ai deprecates it: GitHub Models was retired",
    "github-copilot": "signs in with an account, not with a key",
    "heroku": "needs the address of an add-on besides the key",
    "meta": "no default model that is stable",
    "typesafe": "no default model that is stable",
    "otari": "no default model that is stable",
    "stav": "no default model that is stable",
    "system-one": "no default model that is stable",
    "elevenlabs": "makes speech, not chat",
    "deepgram": "makes speech, not chat",
    "fishaudio": "makes speech, not chat",
    "claude-agent": "runs a local CLI agent, not a key-based chat API",
    "voyageai": "makes embeddings, not chat",
    "sentence-transformers": "makes embeddings, not chat",
}

BY_NAME: dict[str, ChatProvider] = {row.name: row for row in TABLE}
