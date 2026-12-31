"""Ollama local LLM provider implementation."""

import json
from collections.abc import AsyncGenerator, Awaitable, Callable
from typing import TYPE_CHECKING, Any

import structlog
from typing_extensions import override

if TYPE_CHECKING:
    import httpx  # noqa: F401

try:
    import httpx

    HTTPX_AVAILABLE = True
    HTTPStatusError: type[httpx.HTTPStatusError] | None = httpx.HTTPStatusError
except ImportError:
    HTTPX_AVAILABLE = False
    httpx = None  # type: ignore[assignment]
    HTTPStatusError = None

from copinance_os.ai.llm.defaults import DEFAULT_OLLAMA_MODEL
from copinance_os.ai.llm.providers.base import LLMProvider
from copinance_os.ai.llm.streaming import LLMTextStreamEvent, TextStreamingMode
from copinance_os.ai.llm.tool_loop_streaming import (
    generate_turn_text_with_stream,
    maybe_emit_tool_round_rollback,
)
from copinance_os.ai.llm.tool_repeat_tracking import REPEAT_NOTICE, ToolRepeatTracker
from copinance_os.ai.llm.tool_result_serialization import (
    budget_tool_result,
    compact_json_with_toon,
    per_call_max_chars,
)
from copinance_os.core.execution_engine.question_driven_tool_summary import (
    build_partial_synthesis_message,
    is_tool_call_json_text,
)
from copinance_os.core.pipeline.tools.tool_runtime import ToolCallRequest, ToolRuntime
from copinance_os.core.progress.emit import maybe_emit_progress
from copinance_os.domain.models.pipeline.agent_progress import IterationStartedEvent
from copinance_os.domain.models.pipeline.llm_conversation import LLMConversationTurn
from copinance_os.domain.models.pipeline.tool_results import ToolResult
from copinance_os.domain.ports.progress import ProgressSink
from copinance_os.domain.ports.tool_spec import ToolSpec
from copinance_os.domain.ports.tools import Tool

logger = structlog.get_logger(__name__)


class OllamaProvider(LLMProvider):
    """Ollama local LLM provider implementation.

    This provider uses Ollama for running LLMs locally.

    For CLI usage, configure using COPINANCEOS_OLLAMA_BASE_URL and COPINANCEOS_OLLAMA_MODEL
    environment variables. For library integration, provide LLMConfig with base_url and model.

    Example:
        ```python
        from copinance_os.ai.llm.providers import OllamaProvider

        # Direct instantiation
        provider = OllamaProvider(base_url="http://localhost:11434", model_name="llama3.2")
        response = await provider.generate_text("Analyze this instrument...")

        # Using LLMConfig (recommended for library integration)
        from copinance_os.ai.llm.config import LLMConfig
        from copinance_os.ai.llm.providers.factory import LLMProviderFactory

        llm_config = LLMConfig(
            provider="ollama",
            base_url="http://localhost:11434",
            model="llama3.2"
        )
        provider = LLMProviderFactory.create_provider("ollama", llm_config=llm_config)
        ```
    """

    def __init__(
        self,
        base_url: str = "http://localhost:11434",
        model_name: str = DEFAULT_OLLAMA_MODEL,
        temperature: float = 0.7,
        max_output_tokens: int | None = None,
        *,
        text_streaming_mode: TextStreamingMode = "auto",
        disable_native_text_stream: bool = False,
    ) -> None:
        """Initialize Ollama provider.

        Args:
            base_url: Ollama API base URL (default: "http://localhost:11434")
            model_name: Ollama model to use (default: ``DEFAULT_OLLAMA_MODEL``)
            temperature: Default temperature for generation
            max_output_tokens: Default max output tokens
            text_streaming_mode: Default mode for :meth:`generate_text_stream`
            disable_native_text_stream: If True, API streaming is disabled (buffered only).
        """
        self._base_url = base_url.rstrip("/")
        self._model_name = model_name
        self._default_temperature = temperature
        self._default_max_output_tokens = max_output_tokens
        self._text_streaming_mode: TextStreamingMode = text_streaming_mode
        self._disable_native_text_stream = disable_native_text_stream
        self._client: httpx.AsyncClient | None = None

        if HTTPX_AVAILABLE and httpx is not None:
            try:
                self._client = httpx.AsyncClient(base_url=self._base_url, timeout=300.0)
                logger.info("Initialized Ollama provider", model=model_name, base_url=base_url)
            except Exception as e:
                logger.warning("Failed to initialize Ollama client", error=str(e))
        else:
            logger.warning("httpx package is not installed, Ollama provider will not work")

    @override
    def supports_native_text_stream(self) -> bool:
        return bool(HTTPX_AVAILABLE and self._client is not None) and (
            not self._disable_native_text_stream
        )

    def _build_ollama_payload(
        self,
        full_prompt: str,
        *,
        stream: bool,
        temperature: float | None,
        max_tokens: int | None,
        extra_options: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Shared request body for /api/generate."""
        payload: dict[str, Any] = {
            "model": self._model_name,
            "prompt": full_prompt,
            "stream": stream,
        }
        if temperature is not None:
            payload["options"] = {"temperature": temperature}
        elif self._default_temperature is not None:
            payload["options"] = {"temperature": self._default_temperature}

        if max_tokens is not None:
            if "options" not in payload:
                payload["options"] = {}
            payload["options"]["num_predict"] = max_tokens
        elif self._default_max_output_tokens is not None:
            if "options" not in payload:
                payload["options"] = {}
            payload["options"]["num_predict"] = self._default_max_output_tokens

        if extra_options:
            if "options" not in payload:
                payload["options"] = {}
            payload["options"].update(extra_options)

        return payload

    @override
    async def generate_text(
        self,
        prompt: str,
        system_prompt: str | None = None,
        temperature: float | None = None,
        max_tokens: int | None = None,
        **kwargs: Any,
    ) -> str:
        """Generate text using Ollama.

        Args:
            prompt: The user prompt/query
            system_prompt: Optional system prompt (prepended to prompt)
            temperature: Sampling temperature (uses default if not provided)
            max_tokens: Maximum tokens to generate (uses default if not provided)
            **kwargs: Additional parameters (e.g., top_p, top_k)

        Returns:
            Generated text response

        Raises:
            RuntimeError: If httpx is not available or Ollama is not configured
            Exception: If the API call fails
        """
        if not HTTPX_AVAILABLE:
            raise RuntimeError("httpx package is not installed")

        if self._client is None:
            raise RuntimeError("Ollama client is not initialized")

        # Combine system prompt and user prompt
        full_prompt = prompt
        if system_prompt:
            full_prompt = f"{system_prompt}\n\n{prompt}"

        payload = self._build_ollama_payload(
            full_prompt,
            stream=False,
            temperature=temperature,
            max_tokens=max_tokens,
            extra_options=dict(kwargs) if kwargs else None,
        )

        try:
            logger.debug(
                "Generating text with Ollama",
                model=self._model_name,
                prompt_length=len(full_prompt),
            )

            response = await self._client.post("/api/generate", json=payload)

            # Check for errors before raising status
            if response.status_code != 200:
                try:
                    error_result = response.json()
                    if "error" in error_result:
                        error_msg = error_result["error"]
                        # Check if it's a model not found error
                        if "not found" in error_msg.lower() or "model" in error_msg.lower():
                            # Try to get list of available models for better error message
                            available_models = []
                            try:
                                tags_response = await self._client.get("/api/tags")
                                if tags_response.status_code == 200:
                                    tags_data = tags_response.json()
                                    available_models = [
                                        model.get("name", "")
                                        for model in tags_data.get("models", [])
                                    ]
                            except Exception:
                                pass  # Ignore errors when fetching available models

                            models_hint = ""
                            if available_models:
                                models_hint = (
                                    f"\nAvailable models: {', '.join(available_models[:5])}"
                                )
                                if len(available_models) > 5:
                                    models_hint += f" (and {len(available_models) - 5} more)"

                            raise RuntimeError(
                                f"Ollama model '{self._model_name}' not found.{models_hint}\n"
                                f"To install this model, run: ollama pull {self._model_name}\n"
                                f"To list all available models: ollama list\n"
                                f"Ollama error: {error_msg}"
                            )
                except (json.JSONDecodeError, KeyError):
                    pass  # Fall through to raise_for_status
                except RuntimeError:
                    raise  # Re-raise RuntimeError from model not found

            response.raise_for_status()
            result = response.json()

            # Extract response text
            if "response" in result:
                return str(result["response"])
            elif "text" in result:
                return str(result["text"])
            else:
                logger.warning("Unexpected Ollama response format", response=result)
                return str(result)

        except Exception as e:
            # Check if it's an httpx error (only if httpx is available)
            if HTTPX_AVAILABLE and httpx is not None and isinstance(e, httpx.HTTPError):
                error_msg = str(e)
                # Provide helpful error messages for common issues
                if (
                    HTTPStatusError is not None
                    and isinstance(e, HTTPStatusError)
                    and e.response.status_code == 404
                ):
                    error_msg = (
                        f"Ollama API endpoint not found (404). "
                        f"This usually means:\n"
                        f"  1. Ollama is not running - start it with: ollama serve\n"
                        f"  2. The base URL is incorrect - check your LLMConfig base_url setting\n"
                        f"  3. The model '{self._model_name}' doesn't exist - pull it with: ollama pull {self._model_name}\n"
                        f"Original error: {str(e)}"
                    )
                logger.error(
                    "Ollama API call failed",
                    error=error_msg,
                    base_url=self._base_url,
                    model=self._model_name,
                )
                raise RuntimeError(f"Ollama API call failed: {error_msg}") from e
            logger.error("Unexpected error in Ollama provider", error=str(e))
            raise

    @override
    async def is_available(self) -> bool:
        """Check if Ollama provider is available and configured.

        Returns:
            True if Ollama is available and configured, False otherwise
        """
        if not HTTPX_AVAILABLE:
            return False

        if self._client is None:
            return False

        # Try a simple test call
        try:
            test_response = await self._client.get("/api/tags")
            test_response.raise_for_status()
            return True
        except Exception as e:
            logger.debug("Ollama availability check failed", error=str(e))
            return False

    @override
    def get_provider_name(self) -> str:
        """Get the name of the LLM provider.

        Returns:
            "ollama"
        """
        return "ollama"

    @override
    def get_model_name(self) -> str | None:
        """Get the model name being used by this provider.

        Returns:
            Model name (e.g., "llama3.2") or None if not configured
        """
        return self._model_name

    async def _iter_native_text_stream(
        self,
        prompt: str,
        system_prompt: str | None,
        temperature: float | None,
        max_tokens: int | None,
        **kwargs: Any,
    ) -> AsyncGenerator[LLMTextStreamEvent, None]:
        if not HTTPX_AVAILABLE or self._client is None:
            raise RuntimeError("Ollama client is not initialized")

        full_prompt = prompt
        if system_prompt:
            full_prompt = f"{system_prompt}\n\n{prompt}"

        extra = dict(kwargs) if kwargs else None
        payload = self._build_ollama_payload(
            full_prompt,
            stream=True,
            temperature=temperature,
            max_tokens=max_tokens,
            extra_options=extra,
        )

        async with self._client.stream("POST", "/api/generate", json=payload) as response:
            if response.status_code != 200:
                try:
                    err_body = await response.aread()
                    raise RuntimeError(
                        f"Ollama streaming failed ({response.status_code}): "
                        f"{err_body.decode(errors='replace')[:500]}"
                    )
                except RuntimeError:
                    raise
                except Exception:
                    response.raise_for_status()

            async for line in response.aiter_lines():
                if not line.strip():
                    continue
                try:
                    data = json.loads(line)
                except json.JSONDecodeError:
                    continue
                fragment = data.get("response")
                if fragment:
                    yield LLMTextStreamEvent(
                        kind="text_delta",
                        text_delta=str(fragment),
                        native_streaming=True,
                    )
                if data.get("done") is True:
                    usage = None
                    if "prompt_eval_count" in data or "eval_count" in data:
                        usage = {
                            "input_tokens": int(data.get("prompt_eval_count") or 0),
                            "output_tokens": int(data.get("eval_count") or 0),
                            "total_tokens": int(
                                (data.get("prompt_eval_count") or 0) + (data.get("eval_count") or 0)
                            ),
                        }
                    yield LLMTextStreamEvent(
                        kind="done",
                        native_streaming=True,
                        usage=usage,
                    )
                    return

        yield LLMTextStreamEvent(kind="done", native_streaming=True)

    def _ollama_build_chat_messages(
        self,
        system_prompt: str | None,
        prior: list[LLMConversationTurn] | None,
        user_task: str,
    ) -> list[dict[str, str]]:
        """Ollama /api/chat message list: system, prior turns, then current user task."""
        messages: list[dict[str, str]] = []
        if system_prompt:
            messages.append({"role": "system", "content": system_prompt})
        for t in prior or []:
            orole = "user" if t.role == "user" else "assistant"
            messages.append({"role": orole, "content": t.content})
        messages.append({"role": "user", "content": user_task})
        return messages

    async def _ollama_chat_turn(
        self,
        messages: list[dict[str, str]],
        *,
        stream: bool,
        temperature: float | None,
        max_tokens: int | None,
        on_stream_event: Callable[[LLMTextStreamEvent], Awaitable[None]] | None,
        **kwargs: Any,
    ) -> str:
        """One model turn via Ollama POST /api/chat (buffered or streamed)."""
        if not HTTPX_AVAILABLE or self._client is None:
            raise RuntimeError("Ollama client is not initialized")

        extra = dict(kwargs) if kwargs else None
        opts: dict[str, Any] = {}
        if temperature is not None:
            opts["temperature"] = temperature
        elif self._default_temperature is not None:
            opts["temperature"] = self._default_temperature
        if max_tokens is not None:
            opts["num_predict"] = max_tokens
        elif self._default_max_output_tokens is not None:
            opts["num_predict"] = self._default_max_output_tokens
        if extra:
            opts.update(extra)

        payload: dict[str, Any] = {
            "model": self._model_name,
            "messages": messages,
            "stream": stream,
        }
        if opts:
            payload["options"] = opts

        if not stream or on_stream_event is None:
            response = await self._client.post("/api/chat", json=payload)
            if response.status_code != 200:
                try:
                    err_body = response.text[:500]
                    raise RuntimeError(f"Ollama chat failed ({response.status_code}): {err_body}")
                except RuntimeError:
                    raise
                except Exception:
                    response.raise_for_status()
            response.raise_for_status()
            result = response.json()
            msg = result.get("message") or {}
            return str(msg.get("content") or "")

        parts: list[str] = []
        async with self._client.stream("POST", "/api/chat", json=payload) as response:
            if response.status_code != 200:
                try:
                    err_raw: bytes = await response.aread()
                    err_snip = err_raw.decode(errors="replace")[:500]
                    raise RuntimeError(
                        f"Ollama chat stream failed ({response.status_code}): {err_snip}"
                    )
                except RuntimeError:
                    raise
                except Exception:
                    response.raise_for_status()

            async for line in response.aiter_lines():
                if not line.strip():
                    continue
                try:
                    data = json.loads(line)
                except json.JSONDecodeError:
                    continue
                msg = data.get("message") or {}
                fragment = msg.get("content")
                if fragment:
                    parts.append(str(fragment))
                    await on_stream_event(
                        LLMTextStreamEvent(
                            kind="text_delta",
                            text_delta=str(fragment),
                            native_streaming=True,
                        )
                    )
                if data.get("done") is True:
                    break

        return "".join(parts)

    @override
    async def generate_with_tools(
        self,
        prompt: str,
        tools: list[Tool] | None = None,
        system_prompt: str | None = None,
        temperature: float = 0.7,
        max_tokens: int | None = None,
        max_iterations: int = 5,
        *,
        stream: bool = False,
        on_stream_event: Callable[[LLMTextStreamEvent], Awaitable[None]] | None = None,
        prior_conversation: list[LLMConversationTurn] | None = None,
        progress_sink: ProgressSink | None = None,
        run_id: str | None = None,
        **kwargs: Any,
    ) -> dict[str, Any]:
        """Generate text with optional tool usage using Ollama.

        Note: Ollama's function calling support varies by model. This implementation
        uses a ReAct-style approach where the caller manages prompt content (including
        tool descriptions and instructions). The LLM generates JSON tool calls that
        are parsed and executed.

        Args:
            prompt: The user prompt/query (caller manages prompt content)
            tools: Optional list of tools available to the LLM
            system_prompt: Optional system prompt for context (caller manages prompt content)
            temperature: Sampling temperature (0.0 to 1.0)
            max_tokens: Maximum tokens to generate
            max_iterations: Maximum number of tool call iterations
            **kwargs: Additional parameters

        Returns:
            Dictionary with text, tool_calls, and iterations

        Raises:
            RuntimeError: If Ollama is not available
        """
        if not HTTPX_AVAILABLE or self._client is None:
            raise RuntimeError("Ollama client is not initialized")

        # If no tools, fallback to regular generation
        if tools is None or len(tools) == 0:
            text = await generate_turn_text_with_stream(
                self,
                prompt=prompt,
                system_prompt=system_prompt,
                temperature=temperature,
                max_tokens=max_tokens,
                stream=stream,
                on_stream_event=on_stream_event,
                **kwargs,
            )
            return {
                "text": text,
                "tool_calls": [],
                "iterations": 1,
                "synthesis_status": "complete",
                "llm_synthesis_error": None,
            }

        runtime = ToolRuntime(
            [ToolSpec.from_legacy(t) for t in tools], progress_sink=progress_sink, run_id=run_id
        )

        # Provider-native multi-turn: Ollama /api/chat messages
        tool_calls_made: list[dict[str, Any]] = []
        messages: list[dict[str, str]] = self._ollama_build_chat_messages(
            system_prompt,
            prior_conversation,
            prompt,
        )
        response_text = ""
        repeat_tracker: ToolRepeatTracker[ToolResult[Any]] = ToolRepeatTracker()
        iteration_error: Exception | None = None

        for iteration in range(max_iterations):
            try:
                if progress_sink is not None and run_id is not None:
                    await maybe_emit_progress(
                        progress_sink,
                        IterationStartedEvent(
                            run_id=run_id,
                            iteration=iteration + 1,
                            max_iterations=max_iterations,
                        ),
                    )
                logger.debug(
                    "Ollama tool calling iteration",
                    iteration=iteration + 1,
                    max_iterations=max_iterations,
                )

                use_stream = stream and on_stream_event is not None
                response_text = await self._ollama_chat_turn(
                    messages,
                    stream=use_stream,
                    temperature=temperature,
                    max_tokens=max_tokens,
                    on_stream_event=on_stream_event,
                    **kwargs,
                )

                # Try to parse tool call from response
                # Look for JSON tool call in response (support multiple formats)
                # Format 1: {"action": "tool_name", "parameters": {...}}
                # Format 2: {"tool": "tool_name", "args": {...}}

                # Helper function to extract JSON objects from text
                def extract_json_objects(text: str) -> list[dict[str, Any]]:
                    """Extract JSON objects from text, handling nested braces."""
                    objects = []
                    # Find all potential JSON object starts
                    start_positions = []
                    for i, char in enumerate(text):
                        if char == "{":
                            start_positions.append(i)

                    # Try to parse JSON starting from each {
                    for start in start_positions:
                        # Try to find matching closing brace
                        brace_count = 0
                        for i in range(start, len(text)):
                            if text[i] == "{":
                                brace_count += 1
                            elif text[i] == "}":
                                brace_count -= 1
                                if brace_count == 0:
                                    # Found complete JSON object
                                    try:
                                        json_str = text[start : i + 1]
                                        parsed = json.loads(json_str)
                                        if isinstance(parsed, dict):
                                            objects.append(parsed)
                                    except json.JSONDecodeError:
                                        pass
                                    break
                    return objects

                # Helper function to make objects JSON serializable
                def make_json_serializable(obj: Any) -> Any:
                    """Recursively convert objects to JSON-serializable format."""
                    if isinstance(obj, dict):
                        return {k: make_json_serializable(v) for k, v in obj.items()}
                    elif isinstance(obj, list):
                        return [make_json_serializable(item) for item in obj]
                    elif hasattr(obj, "model_dump"):  # Pydantic models
                        return obj.model_dump()
                    elif hasattr(obj, "__dict__"):  # Other objects with __dict__
                        return make_json_serializable(obj.__dict__)
                    elif isinstance(obj, (int, float, str, bool, type(None))):
                        return obj
                    else:
                        # Convert to string for other types (e.g., Decimal)
                        try:
                            return float(obj) if hasattr(obj, "__float__") else str(obj)
                        except (ValueError, TypeError):
                            return str(obj)

                # Extract all JSON objects from response
                json_objects = extract_json_objects(response_text)

                # Parse tool calls from response
                function_calls: list[dict[str, Any]] = []
                for obj in json_objects:
                    tool_name = obj.get("tool") or obj.get("action")
                    tool_params = obj.get("args") or obj.get("parameters")

                    if tool_name and tool_params is not None and tool_name in runtime.list_tools():
                        function_calls.append({"name": tool_name, "args": tool_params})
                        logger.debug("Found tool call in response", tool=tool_name)

                await maybe_emit_tool_round_rollback(
                    stream=stream,
                    on_stream_event=on_stream_event,
                    had_tool_calls=bool(function_calls),
                )

                # If no function calls found, we're done
                if not function_calls:
                    break

                # Track occurrences up front — the count decides whether a call
                # executes, reuses a remembered result, or stops the loop
                # (design doc §6: the second identical call reuses the cached
                # prior result plus a nudge; only a third ends the round).
                occurrences = [
                    repeat_tracker.record(fc["name"], fc.get("args", {})) for fc in function_calls
                ]
                if any(
                    repeat_tracker.should_stop(fc["name"], fc.get("args", {}))
                    for fc in function_calls
                ):
                    logger.warning(
                        "Stopping iteration due to detected loop",
                        iteration=iteration + 1,
                    )
                    break

                # Execute function calls as one batch — parallel-safe calls run
                # concurrently (see ToolRuntime.run_batch) instead of the strict
                # one-at-a-time loop this replaced. Only first-occurrence calls
                # actually execute; a repeat is served from the tracker's
                # remembered result instead of re-running the tool.
                to_execute = [
                    (call_idx, func_call)
                    for call_idx, func_call in enumerate(function_calls)
                    if occurrences[call_idx] == 1
                ]
                executed = (
                    await runtime.run_batch(
                        [
                            ToolCallRequest(
                                name=func_call["name"],
                                args=func_call.get("args", {}),
                                call_index=call_idx,
                                iteration=iteration + 1,
                            )
                            for call_idx, func_call in to_execute
                        ]
                    )
                    if to_execute
                    else []
                )
                batch_results: list[ToolResult[Any]] = [None] * len(function_calls)  # type: ignore[list-item]
                for (call_idx, executed_call), executed_result in zip(
                    to_execute, executed, strict=True
                ):
                    repeat_tracker.remember(
                        executed_call["name"], executed_call.get("args", {}), executed_result
                    )
                    batch_results[call_idx] = executed_result
                for call_idx, func_call in enumerate(function_calls):
                    if occurrences[call_idx] == 1:
                        continue
                    cached_result = repeat_tracker.cached(
                        func_call["name"], func_call.get("args", {})
                    )
                    assert cached_result is not None, "occurrence 2 must have a remembered result"
                    batch_results[call_idx] = cached_result

                # Execute function calls; append assistant + user(tool feedback) for next chat turn
                tool_feedback_parts: list[str] = []
                stop_suffix: str | None = None
                # A per-turn budget, not per-call: N parallel-safe calls in one
                # iteration must not return N x DEFAULT_MAX_RESULT_CHARS combined
                # (see per_call_max_chars) — the old serial loop made a per-call
                # constant self-limiting; parallel execution does not.
                per_call_budget = per_call_max_chars(len(function_calls))
                for call_idx, (func_call, tool_result) in enumerate(
                    zip(function_calls, batch_results, strict=True)
                ):
                    tool_name = func_call["name"]
                    tool_args = func_call.get("args", {})

                    # Serialize response data for storage, with a real size budget —
                    # applied here so it also reaches the model-facing result_data
                    # below, not just this recorded copy (see tool_result_serialization).
                    response_data = None
                    if tool_result.success and tool_result.data is not None:
                        response_data = budget_tool_result(
                            make_json_serializable(tool_result.data),
                            tool_name=tool_name,
                            max_chars=per_call_budget,
                        )

                    tool_calls_made.append(
                        {
                            "tool": tool_name,
                            "args": tool_args,
                            "success": tool_result.success,
                            "error": tool_result.error,
                            "response": response_data,
                            "metadata": (
                                make_json_serializable(tool_result.metadata)
                                if tool_result.metadata
                                else None
                            ),
                        }
                    )

                    # Check for empty results or invalid parameters that might indicate the LLM is stuck
                    is_empty_result = False
                    has_invalid_params = False

                    if tool_result.success:
                        # Check for obviously invalid parameters
                        invalid_symbols = [
                            "UNKNOWN",
                            "UNKNOWN_COMPANY",
                            "UNKNOWN_SYMBOL",
                            "N/A",
                            "NULL",
                        ]
                        if any(
                            str(v).upper() in invalid_symbols
                            for v in tool_args.values()
                            if isinstance(v, str)
                        ):
                            has_invalid_params = True
                            logger.warning(
                                "Tool called with invalid parameters",
                                tool_name=tool_name,
                                args=tool_args,
                            )

                        # Check if result is empty
                        if (
                            tool_result.data is None
                            or tool_result.data == []
                            or tool_result.data == {}
                        ):
                            is_empty_result = True
                        elif isinstance(tool_result.data, dict):
                            # Check if dict has no meaningful data
                            has_data = any(
                                v not in ([], {}, None, "", 0) for v in tool_result.data.values()
                            )
                            if not has_data:
                                is_empty_result = True

                    # Prepare result data for next iteration (generic JSON format)
                    if not tool_result.success:
                        error_msg = tool_result.error or "Unknown error"
                        result_data = {
                            "tool": tool_name,
                            "success": False,
                            "error": error_msg,
                        }
                    else:
                        result_data = {
                            "tool": tool_name,
                            "success": True,
                            "data": response_data,
                        }
                        # Add warning if result is empty or has invalid params
                        if is_empty_result or has_invalid_params:
                            warning_msg = ""
                            if has_invalid_params:
                                warning_msg = (
                                    "Tool was called with invalid parameters (e.g., UNKNOWN_COMPANY_SYMBOL). "
                                    "Please use the correct instrument symbol from the original question. "
                                )
                            if is_empty_result:
                                warning_msg += (
                                    "Tool returned empty result. "
                                    "This may indicate invalid parameters or no data available. "
                                )
                                # Use suggestion from tool metadata if available
                                if tool_result.metadata and "suggestion" in tool_result.metadata:
                                    warning_msg += tool_result.metadata["suggestion"]
                            # Suggest stopping after multiple attempts unless metadata indicates otherwise
                            should_suggest_stop = True
                            if tool_result.metadata and tool_result.metadata.get(
                                "allow_retry", False
                            ):
                                should_suggest_stop = False
                            if should_suggest_stop:
                                warning_msg += "Consider stopping and providing a final answer based on available information."
                            result_data["warning"] = warning_msg
                            logger.warning(
                                "Tool issue detected",
                                tool_name=tool_name,
                                args=tool_args,
                                empty_result=is_empty_result,
                                invalid_params=has_invalid_params,
                            )

                    if occurrences[call_idx] == 2:
                        result_data["warning"] = (
                            f"{result_data.get('warning', '')} {REPEAT_NOTICE}".strip()
                        )

                    serializable_data = make_json_serializable(result_data)
                    tool_result_json = compact_json_with_toon(serializable_data)
                    tool_feedback_parts.append(f"Tool execution result:\n{tool_result_json}")

                    should_stop = (is_empty_result or has_invalid_params) and iteration >= 1
                    if should_stop:
                        allow_retry = tool_result.metadata and tool_result.metadata.get(
                            "allow_retry", False
                        )
                        if not allow_retry:
                            logger.info(
                                "Issue detected - suggesting LLM should stop",
                                tool_name=tool_name,
                                empty_result=is_empty_result,
                                invalid_params=has_invalid_params,
                            )
                            stop_suffix = (
                                "IMPORTANT: Stop making tool calls now. "
                                "The tool returned empty results or was called with invalid parameters. "
                                "Provide your final answer based on any data you have received, "
                                "or explain that you cannot answer the question with the available tools."
                            )

                if tool_feedback_parts:
                    messages.append({"role": "assistant", "content": response_text})
                    user_blob = "\n\n".join(tool_feedback_parts)
                    if stop_suffix:
                        user_blob = f"{user_blob}\n\n{stop_suffix}"
                    messages.append({"role": "user", "content": user_blob})

            except RuntimeError as e:
                iteration_error = e
                # If it's a RuntimeError from generate_text (e.g., Ollama not available),
                # provide helpful message and stop iterating
                error_msg = str(e)
                if "404" in error_msg or "not found" in error_msg.lower():
                    logger.error(
                        "Ollama service unavailable - stopping tool calling",
                        error=error_msg,
                        iteration=iteration + 1,
                        hint="Make sure Ollama is running: ollama serve",
                    )
                else:
                    logger.error(
                        "Error in tool calling iteration",
                        error=error_msg,
                        iteration=iteration + 1,
                    )
                break
            except Exception as e:
                iteration_error = e
                logger.error(
                    "Error in tool calling iteration", error=str(e), iteration=iteration + 1
                )
                break

        text_out = response_text
        synthesis_status = "complete"
        llm_synthesis_error: str | None = None
        partial_reason: str | None = None

        if tool_calls_made:
            if iteration_error is not None:
                synthesis_status = "partial"
                llm_synthesis_error = str(iteration_error)
                partial_reason = "LLM request failed after tools ran"
            elif is_tool_call_json_text(response_text):
                synthesis_status = "partial"
                partial_reason = (
                    "Tool-calling loop ended before a natural-language answer "
                    "(output still looked like a tool call, or the loop stopped early)."
                )
            elif not (response_text or "").strip():
                synthesis_status = "partial"
                partial_reason = (
                    "No final natural-language answer after tool calls (empty assistant text). "
                    "The loop may have stopped after repeated identical tool calls, or the last "
                    "model turn only requested tools."
                )

        if synthesis_status == "partial" and partial_reason:
            text_out = build_partial_synthesis_message(
                reason=partial_reason,
                error_detail=llm_synthesis_error,
                tool_calls=tool_calls_made,
            )
            logger.warning(
                "Question-driven synthesis incomplete; substituted deterministic tool summary",
                synthesis_status=synthesis_status,
                tool_calls_count=len(tool_calls_made),
            )

        return {
            "text": text_out,
            "tool_calls": tool_calls_made,
            "iterations": iteration + 1,
            "synthesis_status": synthesis_status,
            "llm_synthesis_error": llm_synthesis_error,
        }
