from typing import Any, Protocol


class LLMClient(Protocol):
    def complete(
        self, messages: list[dict[str, Any]], tools: list[dict[str, Any]]
    ) -> dict[str, Any]:
        """Return one OpenAI-compatible assistant message, including optional tool_calls."""
        ...


class OpenAICompatibleClient:
    def complete(
        self, messages: list[dict[str, Any]], tools: list[dict[str, Any]]
    ) -> dict[str, Any]:
        """Use only configured LLM_BASE_URL, LLM_API_KEY and LLM_MODEL."""
        raise NotImplementedError("Phase 1 task C")
