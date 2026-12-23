"""A real local OpenAI-compatible server for the assistant: scripted answers and a record of what it was sent."""

from __future__ import annotations

import json
from typing import Any

from tests.support.servers import Request


def completion_text(model: str, text: str) -> dict[str, Any]:
    return {
        "id": "chatcmpl-test",
        "object": "chat.completion",
        "created": 1700000000,
        "model": model,
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": text},
                "finish_reason": "stop",
            }
        ],
        "usage": {
            "prompt_tokens": 10,
            "completion_tokens": 5,
            "total_tokens": 15,
        },
    }


def completion_tools(
    model: str, calls: list[tuple[str, dict[str, Any]]], seq: int
) -> dict[str, Any]:
    return {
        "id": f"chatcmpl-tool-{seq}",
        "object": "chat.completion",
        "created": 1700000000,
        "model": model,
        "choices": [
            {
                "index": 0,
                "message": {
                    "role": "assistant",
                    "content": None,
                    "tool_calls": [
                        {
                            "id": f"call_{seq}_{idx}",
                            "type": "function",
                            "function": {
                                "name": name,
                                "arguments": json.dumps(args),
                            },
                        }
                        for idx, (name, args) in enumerate(calls)
                    ],
                },
                "finish_reason": "tool_calls",
            }
        ],
        "usage": {
            "prompt_tokens": 10,
            "completion_tokens": 5,
            "total_tokens": 15,
        },
    }


def call(tool: str, **arguments: Any) -> tuple[str, Any]:
    return ("tools", [(tool, arguments)])


def calls(*items: tuple[str, dict[str, Any]]) -> tuple[str, Any]:
    return ("tools", list(items))


def say(text: str) -> tuple[str, Any]:
    return ("text", text)


def http_error(status: int, message: str) -> tuple[str, Any]:
    return ("error", (status, message))


class ProviderScript:
    """Drives the real local OpenAI-compatible HTTP server and records every request."""

    def __init__(self, *steps: Any) -> None:
        self.steps = list(steps)
        self.seen: list[str] = []
        self.tools: list[list[str]] = []
        self.models: list[str] = []
        self.calls = 0

    def handle(self, request: Request) -> tuple[int, Any]:
        payload = json.loads(request.body.decode("utf-8"))
        messages = payload.get("messages", [])
        model = payload.get("model", "gpt-4o-mini")
        self.seen.append(json.dumps(messages))
        self.models.append(model)
        tool_defs = payload.get("tools") or []
        self.tools.append(
            [t["function"]["name"] for t in tool_defs if "function" in t]
        )
        self.calls += 1
        step: Any = self.steps[min(self.calls - 1, len(self.steps) - 1)]
        resolved: Any = step(messages) if callable(step) else step
        kind, value = resolved
        if kind == "error":
            status, message = value
            return (
                status,
                {"error": {"message": message, "type": "api_error"}},
            )
        if kind == "tools":
            return (200, completion_tools(model, value, self.calls))
        return (200, completion_text(model, value))

    @property
    def everything(self) -> str:
        return "\n".join(self.seen)
