"""LLM configuration model for integrators to provide LLM settings."""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from typing import Any, Literal


@dataclass
class LLMConfig:
    """Configuration for LLM providers.

    This class is used by integrators to provide LLM configuration
    (API keys, provider, model, etc.) instead of reading from environment variables.

    Attributes:
        provider: LLM provider name (e.g., "gemini", "ollama", "openai")
        api_key: API key for the provider (required for cloud providers like Gemini, OpenAI)
        model: Model name to use (e.g., "gemini-3.5-flash-lite", "gpt-6-luna", "llama3.2")
        base_url: Base URL for the provider (optional, for custom endpoints or local providers like Ollama)
        temperature: Default temperature for generation (0.0 to 1.0)
        max_tokens: Default maximum tokens for generation
        execution_type_providers: Optional mapping of execution types to provider names
                                  (e.g., {"question_driven_analysis": "gemini"})
        additional_providers: Settings of the other providers named in `execution_type_providers`,
                              by provider name. `api_key`, `model`, `base_url` and
                              `provider_config` above belong to `provider` alone.
        provider_config: Additional provider-specific configuration
        text_streaming_mode: How `generate_text_stream` chooses native vs buffered I/O:
            - "auto": use native streaming when supported, otherwise buffered
              `generate_text` fallback (also used if native fails in auto).
            - "native": require provider-native streaming; raises if unsupported or fails.
            - "buffered": always one-shot `generate_text` then emit chunks (works for all models).
        provider_config may include:
            disable_native_text_stream (bool): force buffered path even for auto mode.
    """

    provider: str
    api_key: str | None = None
    model: str | None = None
    base_url: str | None = None
    temperature: float = 0.7
    max_tokens: int | None = None
    text_streaming_mode: Literal["auto", "native", "buffered"] = "auto"
    execution_type_providers: dict[str, str] = field(default_factory=dict)
    provider_config: dict[str, Any] = field(default_factory=dict)
    additional_providers: dict[str, LLMConfig] = field(default_factory=dict)

    def get_provider_for_execution_type(self, execution_type: str) -> str:
        """Get the provider name for an execution type (e.g. question_driven_analysis)."""
        return self.execution_type_providers.get(execution_type, self.provider)

    def for_provider(self, provider_name: str) -> LLMConfig:
        """Get the settings to use for a provider, which may not be the main one.

        A provider without settings of its own gets only the shared generation options, never
        the main provider's key, model or URL.
        """
        name = provider_name.lower()
        if name == self.provider.lower():
            return self
        for key, config in self.additional_providers.items():
            if key.lower() == name:
                return config
        return replace(
            self,
            provider=name,
            api_key=None,
            model=None,
            base_url=None,
            provider_config={},
            additional_providers={},
        )
