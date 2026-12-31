"""Request parameters the OpenAI provider sends for each kind of model."""

from collections.abc import AsyncIterator
from types import SimpleNamespace
from typing import Any

import pytest

from copinance_os.ai.llm.defaults import DEFAULT_OPENAI_MODEL
from copinance_os.ai.llm.providers.openai import OpenAIProvider

pytestmark = pytest.mark.unit

GENERATION_KEYS = {"temperature", "max_tokens", "max_completion_tokens", "reasoning_effort"}


async def _empty_stream() -> AsyncIterator[Any]:
    for chunk in ():
        yield chunk


def _provider(model: str) -> tuple[OpenAIProvider, list[dict[str, Any]]]:
    provider = OpenAIProvider(api_key=None, model_name=model)
    sent: list[dict[str, Any]] = []

    async def _create(**kwargs: Any) -> Any:
        sent.append(kwargs)
        if kwargs.get("stream"):
            return _empty_stream()
        message = SimpleNamespace(content="ok", tool_calls=None)
        return SimpleNamespace(choices=[SimpleNamespace(message=message)], usage=None)

    provider._api_key = "test-key"
    provider._client = SimpleNamespace(
        chat=SimpleNamespace(completions=SimpleNamespace(create=_create))
    )
    return provider, sent


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("model", "expected"),
    [
        (DEFAULT_OPENAI_MODEL, {"reasoning_effort": "none", "max_completion_tokens": 50}),
        ("local-model", {"temperature": 0.2, "max_tokens": 50}),
    ],
)
async def test_every_request_uses_parameters_the_model_accepts(
    model: str, expected: dict[str, Any]
) -> None:
    provider, sent = _provider(model)

    await provider.generate_text("hi", temperature=0.2, max_tokens=50)
    async for _ in provider._iter_native_text_stream("hi", None, 0.2, 50):
        pass
    await provider._chat_turn_non_stream([], temperature=0.2, max_tokens=50, tools=[])

    assert len(sent) == 3
    for request in sent:
        assert {k: v for k, v in request.items() if k in GENERATION_KEYS} == expected
