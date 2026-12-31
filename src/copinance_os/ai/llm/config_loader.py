"""Load LLM configuration from environment variables.

Convenience for CLI and other entry points that read config from the environment.
Library integrators should pass LLMConfig directly when creating the container.
"""

import os
from typing import Any

from copinance_os.ai.llm.config import LLMConfig
from copinance_os.ai.llm.defaults import (
    DEFAULT_ANTHROPIC_MODEL,
    DEFAULT_GEMINI_MODEL,
    DEFAULT_OLLAMA_MODEL,
    DEFAULT_OPENAI_MODEL,
)


def _provider_settings_from_env(provider: str) -> dict[str, Any]:
    """Read the key, model and URL that belong to one provider (lowercase name)."""
    if provider == "gemini":
        return {
            "api_key": os.getenv("COPINANCEOS_GEMINI_API_KEY"),
            "model": os.getenv("COPINANCEOS_GEMINI_MODEL", DEFAULT_GEMINI_MODEL),
        }
    if provider == "openai":
        base_url = os.getenv("COPINANCEOS_OPENAI_BASE_URL")
        return {
            "api_key": os.getenv("COPINANCEOS_OPENAI_API_KEY"),
            "model": os.getenv("COPINANCEOS_OPENAI_MODEL", DEFAULT_OPENAI_MODEL),
            "base_url": base_url,
            "provider_config": {"base_url": base_url} if base_url else {},
        }
    if provider == "ollama":
        return {
            "base_url": os.getenv("COPINANCEOS_OLLAMA_BASE_URL", "http://localhost:11434"),
            "model": os.getenv("COPINANCEOS_OLLAMA_MODEL", DEFAULT_OLLAMA_MODEL),
        }
    if provider == "anthropic":
        return {
            "api_key": os.getenv("COPINANCEOS_ANTHROPIC_API_KEY"),
            "model": os.getenv("COPINANCEOS_ANTHROPIC_MODEL", DEFAULT_ANTHROPIC_MODEL),
        }
    return {}


def load_llm_config_from_env() -> LLMConfig | None:
    """Load LLM configuration from environment variables.

    Intended for CLI; integrators should pass LLMConfig directly to the container.

    Environment variables:
        COPINANCEOS_LLM_PROVIDER: Provider name (e.g., "gemini", "ollama")
        COPINANCEOS_GEMINI_API_KEY: Gemini API key
        COPINANCEOS_GEMINI_MODEL: Gemini model name
        COPINANCEOS_OPENAI_API_KEY: OpenAI API key
        COPINANCEOS_OPENAI_MODEL: OpenAI model name
        COPINANCEOS_OPENAI_BASE_URL: OpenAI base URL
        COPINANCEOS_OLLAMA_BASE_URL: Ollama base URL
        COPINANCEOS_OLLAMA_MODEL: Ollama model name
        COPINANCEOS_ANTHROPIC_API_KEY: Anthropic API key
        COPINANCEOS_ANTHROPIC_MODEL: Anthropic model name
        COPINANCEOS_LLM_TEMPERATURE: Temperature (default: 0.7)
        COPINANCEOS_LLM_MAX_TOKENS: Max tokens
        COPINANCEOS_LLM_PROVIDERS: Comma-separated execution_type:provider mappings

    Returns:
        LLMConfig if any LLM-related environment variables are set, None otherwise
    """
    provider = os.getenv("COPINANCEOS_LLM_PROVIDER", "gemini")
    provider_lower = provider.lower()

    # Check if any LLM-related env vars are set
    has_llm_config = any(
        os.getenv(key) is not None
        for key in [
            "COPINANCEOS_LLM_PROVIDER",
            "COPINANCEOS_GEMINI_API_KEY",
            "COPINANCEOS_OPENAI_API_KEY",
            "COPINANCEOS_OLLAMA_BASE_URL",
            "COPINANCEOS_OLLAMA_MODEL",
            "COPINANCEOS_ANTHROPIC_API_KEY",
        ]
    )

    if not has_llm_config:
        return None

    # Parse execution_type:provider mapping
    execution_type_providers: dict[str, str] = {}
    mapping_str = os.getenv("COPINANCEOS_LLM_PROVIDERS")
    if mapping_str:
        for pair in mapping_str.split(","):
            pair = pair.strip()
            if ":" in pair:
                execution_type, provider_name = pair.split(":", 1)
                execution_type_providers[execution_type.strip()] = provider_name.strip()

    # Get temperature and max_tokens
    temperature_str = os.getenv("COPINANCEOS_LLM_TEMPERATURE", "0.7")
    try:
        temperature = float(temperature_str)
    except ValueError:
        temperature = 0.7

    max_tokens_str = os.getenv("COPINANCEOS_LLM_MAX_TOKENS")
    max_tokens: int | None = None
    if max_tokens_str:
        try:
            max_tokens = int(max_tokens_str)
        except ValueError:
            max_tokens = None

    additional_providers = {
        name: LLMConfig(
            provider=name,
            temperature=temperature,
            max_tokens=max_tokens,
            **_provider_settings_from_env(name),
        )
        for name in {n.lower() for n in execution_type_providers.values()} - {provider_lower}
    }

    return LLMConfig(
        provider=provider,
        temperature=temperature,
        max_tokens=max_tokens,
        execution_type_providers=execution_type_providers,
        additional_providers=additional_providers,
        **_provider_settings_from_env(provider_lower),
    )
