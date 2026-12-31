"""A provider chosen for one kind of analysis never gets the main provider's settings."""

from typing import Any

import pytest

from copinance_os.ai.llm.analyzer_factory import LLMAnalyzerFactory
from copinance_os.ai.llm.config import LLMConfig
from copinance_os.ai.llm.config_loader import load_llm_config_from_env
from copinance_os.ai.llm.defaults import DEFAULT_OPENAI_MODEL

pytestmark = pytest.mark.unit


def _question_provider(config: LLMConfig | None) -> Any:
    analyzer = LLMAnalyzerFactory.create_for_execution_type("question_driven_analysis", config)
    return analyzer._llm_provider  # type: ignore[attr-defined]


@pytest.fixture
def gemini_env(monkeypatch: pytest.MonkeyPatch) -> pytest.MonkeyPatch:
    monkeypatch.setenv("COPINANCEOS_LLM_PROVIDER", "gemini")
    monkeypatch.setenv("COPINANCEOS_GEMINI_API_KEY", "gemini-key")
    monkeypatch.setenv("COPINANCEOS_GEMINI_MODEL", "gemini-model")
    return monkeypatch


def test_environment_gives_mapped_provider_its_own_settings(
    gemini_env: pytest.MonkeyPatch,
) -> None:
    gemini_env.setenv("COPINANCEOS_LLM_PROVIDERS", "question_driven_analysis:OpenAI")
    gemini_env.setenv("COPINANCEOS_OPENAI_API_KEY", "openai-key")
    gemini_env.setenv("COPINANCEOS_OPENAI_MODEL", "openai-model")
    gemini_env.setenv("COPINANCEOS_OPENAI_BASE_URL", "http://openai.test/v1")
    gemini_env.setenv("COPINANCEOS_LLM_TEMPERATURE", "0.2")

    provider = _question_provider(load_llm_config_from_env())

    assert provider.get_provider_name() == "openai"
    assert provider._api_key == "openai-key"
    assert provider._model_name == "openai-model"
    assert provider._base_url == "http://openai.test/v1"
    assert provider._default_temperature == 0.2


def test_environment_gives_mapped_ollama_its_own_model_and_url(
    gemini_env: pytest.MonkeyPatch,
) -> None:
    gemini_env.setenv("COPINANCEOS_LLM_PROVIDERS", "question_driven_analysis:ollama")
    gemini_env.setenv("COPINANCEOS_OLLAMA_BASE_URL", "http://ollama.test")
    gemini_env.setenv("COPINANCEOS_OLLAMA_MODEL", "local-model")

    provider = _question_provider(load_llm_config_from_env())

    assert provider._model_name == "local-model"
    assert provider._base_url == "http://ollama.test"


def test_mapped_provider_without_settings_never_gets_the_main_key() -> None:
    config = LLMConfig(
        provider="gemini",
        api_key="gemini-key",
        model="gemini-model",
        base_url="http://gemini.test",
        execution_type_providers={"question_driven_analysis": "openai"},
    )

    provider = _question_provider(config)

    assert provider._api_key is None
    assert provider._model_name == DEFAULT_OPENAI_MODEL
    assert provider._base_url is None
