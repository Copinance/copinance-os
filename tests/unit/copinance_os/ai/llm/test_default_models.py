"""The default model is the same whether config comes from the environment or is absent."""

import pytest

from copinance_os.ai.llm import defaults
from copinance_os.ai.llm.config_loader import load_llm_config_from_env
from copinance_os.ai.llm.providers.factory import LLMProviderFactory

pytestmark = pytest.mark.unit


@pytest.mark.parametrize(
    ("provider", "expected"),
    [
        ("gemini", defaults.DEFAULT_GEMINI_MODEL),
        ("openai", defaults.DEFAULT_OPENAI_MODEL),
        ("anthropic", defaults.DEFAULT_ANTHROPIC_MODEL),
        ("ollama", defaults.DEFAULT_OLLAMA_MODEL),
    ],
)
def test_loader_and_factory_use_the_same_default(
    monkeypatch: pytest.MonkeyPatch, provider: str, expected: str
) -> None:
    monkeypatch.setenv("COPINANCEOS_LLM_PROVIDER", provider)
    monkeypatch.delenv(f"COPINANCEOS_{provider.upper()}_MODEL", raising=False)

    config = load_llm_config_from_env()

    assert config is not None
    assert config.model == expected
    assert LLMProviderFactory.create_provider(provider).get_model_name() == expected
