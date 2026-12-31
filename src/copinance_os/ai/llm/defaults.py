"""Model used for each LLM provider when the caller names none.

The only place a default model is set. Check a change against the provider's deprecations page.
"""

DEFAULT_GEMINI_MODEL = "gemini-3.5-flash-lite"
DEFAULT_OPENAI_MODEL = "gpt-6-luna"
DEFAULT_ANTHROPIC_MODEL = "claude-opus-5"
# Question-driven analysis needs a model that supports tools; llama2 does not.
DEFAULT_OLLAMA_MODEL = "llama3.2"
