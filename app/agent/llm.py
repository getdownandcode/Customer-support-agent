import time
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any, Protocol
from urllib.parse import urlparse

import httpx
from pydantic import SecretStr

from app.config import get_settings

DEFAULT_TIMEOUT_SECONDS = 30.0
DEFAULT_CONNECT_TIMEOUT_SECONDS = 10.0
DEFAULT_MAX_RETRIES = 1
MAX_ALLOWED_RETRIES = 3
RETRYABLE_STATUS_CODES = frozenset({429, 502, 503, 504})


class LLMError(RuntimeError):
    """Base error for hosted LLM configuration, transport, or response failures."""


class LLMConfigurationError(LLMError):
    """Raised when required LLM_* settings are missing or invalid."""


class LLMRequestError(LLMError):
    """Raised when the hosted LLM HTTP request fails or times out."""

    def __init__(
        self, message: str, *, status_code: int | None = None, retry_after: int | None = None
    ):
        super().__init__(message)
        self.status_code = status_code
        self.retry_after = retry_after


class LLMResponseError(LLMError):
    """Raised when the hosted LLM returns an invalid response payload."""


class LLMClient(Protocol):
    def complete(
        self, messages: list[dict[str, Any]], tools: list[dict[str, Any]]
    ) -> dict[str, Any]:
        """Return one OpenAI-compatible assistant message, including optional tool_calls."""
        ...


def _redact_secret(text: str, secret: str) -> str:
    if not secret:
        return text
    return text.replace(secret, "[REDACTED]")


def _validate_base_url(raw_url: str) -> str:
    cleaned = raw_url.strip().rstrip("/")
    if not cleaned:
        raise LLMConfigurationError("LLM_BASE_URL must be configured.")
    parsed = urlparse(cleaned)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise LLMConfigurationError("LLM_BASE_URL must be a valid http or https URL.")
    return cleaned


def _validate_api_key(raw_key: SecretStr | str) -> SecretStr:
    value = raw_key.get_secret_value() if isinstance(raw_key, SecretStr) else raw_key
    cleaned = value.strip()
    if not cleaned:
        raise LLMConfigurationError("LLM_API_KEY must be configured.")
    return SecretStr(cleaned)


def _validate_model(raw_model: str) -> str:
    cleaned = raw_model.strip()
    if not cleaned:
        raise LLMConfigurationError("LLM_MODEL must be configured.")
    return cleaned


def _extract_assistant_message(payload: Any) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise LLMResponseError("LLM response body must be a JSON object.")
    choices = payload.get("choices")
    if not isinstance(choices, list) or not choices:
        raise LLMResponseError("LLM response must contain at least one choice.")
    first = choices[0]
    if not isinstance(first, dict):
        raise LLMResponseError("LLM response choice must be an object.")
    message = first.get("message")
    if not isinstance(message, dict):
        raise LLMResponseError("LLM response choice must contain a message object.")

    content = message.get("content")
    if content is not None and not isinstance(content, str):
        raise LLMResponseError("LLM assistant message content must be a string or null.")

    result: dict[str, Any] = {"role": "assistant", "content": content}
    tool_calls = message.get("tool_calls")
    if tool_calls is not None:
        if not isinstance(tool_calls, list):
            raise LLMResponseError("LLM assistant tool_calls must be a list.")
        result["tool_calls"] = tool_calls
    return result


class OpenAICompatibleClient:
    """Minimal HTTPX client using only LLM_BASE_URL, LLM_API_KEY and LLM_MODEL."""

    def __init__(
        self,
        *,
        base_url: str | None = None,
        api_key: SecretStr | str | None = None,
        model: str | None = None,
        timeout: float | httpx.Timeout | None = None,
        max_retries: int | None = None,
        http_client: httpx.Client | None = None,
    ) -> None:
        settings = get_settings()
        if timeout is None:
            timeout = 15.0 if settings.vercel else DEFAULT_TIMEOUT_SECONDS
        if max_retries is None:
            max_retries = 0 if settings.vercel else DEFAULT_MAX_RETRIES
        self._base_url = _validate_base_url(
            base_url if base_url is not None else settings.llm_base_url
        )
        self._api_key = _validate_api_key(api_key if api_key is not None else settings.llm_api_key)
        self._model = _validate_model(model if model is not None else settings.llm_model)
        if not isinstance(max_retries, int) or isinstance(max_retries, bool):
            raise LLMConfigurationError("max_retries must be an integer.")
        if max_retries < 0 or max_retries > MAX_ALLOWED_RETRIES:
            raise LLMConfigurationError(f"max_retries must be between 0 and {MAX_ALLOWED_RETRIES}.")
        if isinstance(timeout, httpx.Timeout):
            self._timeout = timeout
        else:
            if isinstance(timeout, bool) or not isinstance(timeout, int | float) or timeout <= 0:
                raise LLMConfigurationError("timeout must be a positive number.")
            connect_timeout = min(float(timeout), DEFAULT_CONNECT_TIMEOUT_SECONDS)
            self._timeout = httpx.Timeout(float(timeout), connect=connect_timeout)

        self._max_retries = max_retries
        self._http_client = http_client

    def __repr__(self) -> str:
        return (
            f"OpenAICompatibleClient(base_url={self._base_url!r}, "
            f"model={self._model!r}, max_retries={self._max_retries})"
        )

    def complete(
        self, messages: list[dict[str, Any]], tools: list[dict[str, Any]]
    ) -> dict[str, Any]:
        """Call /chat/completions and return one OpenAI-compatible assistant message."""
        endpoint = f"{self._base_url}/chat/completions"
        secret = self._api_key.get_secret_value()
        headers = {
            "Authorization": f"Bearer {secret}",
            "Content-Type": "application/json",
        }
        payload: dict[str, Any] = {
            "model": self._model,
            "messages": messages,
        }
        if tools:
            payload["tools"] = tools
            payload["tool_choice"] = "auto"

        response = self._send_with_bounded_retries(endpoint, headers, payload, secret)
        try:
            body = response.json()
        except ValueError as exc:
            raise LLMResponseError("LLM API returned invalid JSON.") from exc
        return _extract_assistant_message(body)

    def _send_with_bounded_retries(
        self,
        endpoint: str,
        headers: dict[str, str],
        payload: dict[str, Any],
        secret: str,
    ) -> httpx.Response:
        attempts = 1 + self._max_retries
        client = self._http_client or httpx.Client(timeout=self._timeout)
        owns_client = self._http_client is None
        try:
            for attempt in range(attempts):
                try:
                    response = client.post(
                        endpoint,
                        headers=headers,
                        json=payload,
                        timeout=self._timeout,
                    )
                except httpx.TimeoutException as exc:
                    if attempt + 1 < attempts:
                        continue
                    message = _redact_secret("LLM API request timed out.", secret)
                    raise LLMRequestError(message) from exc
                except httpx.HTTPError as exc:
                    if attempt + 1 < attempts:
                        continue
                    message = _redact_secret("LLM API connection failed.", secret)
                    raise LLMRequestError(message) from exc

                header = response.headers.get("Retry-After", "").strip()
                retry_after = int(header) if header.isascii() and header.isdigit() else None
                if (
                    response.status_code in RETRYABLE_STATUS_CODES
                    and attempt + 1 < attempts
                    and (not header or retry_after is not None)
                ):
                    delay = retry_after if retry_after is not None else 2**attempt
                    # Longer waits belong to the caller; never retry earlier than requested.
                    if delay <= 5:
                        time.sleep(delay)
                        continue
                if response.is_error:
                    raise LLMRequestError(
                        f"LLM API request failed with status {response.status_code}.",
                        status_code=response.status_code,
                        retry_after=retry_after,
                    )
                return response
            raise LLMRequestError("LLM API request failed after bounded retries.")
        finally:
            if owns_client:
                client.close()


@contextmanager
def reuse_connections(client: LLMClient) -> Iterator[LLMClient]:
    """Reuse one pool for an owned agent turn; custom or injected clients keep ownership."""
    if not isinstance(client, OpenAICompatibleClient) or client._http_client is not None:
        yield client
        return
    with httpx.Client(timeout=client._timeout) as http_client:
        client._http_client = http_client
        try:
            yield client
        finally:
            client._http_client = None
