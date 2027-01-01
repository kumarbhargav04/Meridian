"""NVIDIA NIM (OpenAI-compatible) client with retries, explicit fallback and strict JSON.

Design points:
- API key comes from settings (`NVIDIA_API_KEY`, a `SecretStr`) and is only sent in the
  Authorization header. It is never logged, returned, or persisted.
- Retry with exponential backoff for HTTP 429, 5xx and network errors (configurable attempts).
- Timeouts are reported immediately as `LLMTimeoutError` (not silently retried forever).
- Fallback models are used ONLY when explicitly configured via `NVIDIA_MODEL_FALLBACKS`.
- Every call writes a metadata-only `llm_calls` record (no prompts, no completions, no key).
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any, TypeVar

import httpx
from pydantic import BaseModel

from meridian.ai.errors import (
    LLMError,
    LLMFormatError,
    LLMHTTPError,
    LLMNotConfigured,
    LLMTimeoutError,
)
from meridian.ai.json_utils import LLMResponseFormatError, parse_model
from meridian.ai.rate_limiter import AsyncRateLimiter
from meridian.core.config import Settings
from meridian.core.logging import get_logger, log_extra
from meridian.core.redaction import redact

logger = get_logger(__name__)

T = TypeVar("T", bound=BaseModel)
CallLogger = Callable[[dict[str, Any]], None]
Sleeper = Callable[[float], Awaitable[None]]

MAX_BACKOFF_SECONDS = 5.0
REPAIR_PROMPT = (
    "Your previous reply could not be parsed as the required JSON object. "
    "Reply again with ONLY the corrected JSON object matching the schema; no prose, no code fences."
)


@dataclass
class LLMResult:
    content: str
    model: str
    requested_model: str
    attempts: int
    fallback_used: bool
    latency_ms: int
    usage: dict[str, int] = field(default_factory=dict)


class NimClient:
    def __init__(
        self,
        settings: Settings,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        on_call: CallLogger | None = None,
        sleep: Sleeper | None = None,
        rate_limiter: AsyncRateLimiter | None = None,
    ) -> None:
        self._settings = settings
        self._transport = transport
        self._on_call = on_call
        self._sleep: Sleeper = sleep or asyncio.sleep
        self._rate_limiter = rate_limiter or AsyncRateLimiter(
            settings.nvidia_requests_per_minute,
            sleep=self._sleep,
        )

    @property
    def configured(self) -> bool:
        return self._settings.nvidia_configured

    @property
    def models(self) -> list[str]:
        ordered = [self._settings.nvidia_model, *self._settings.nvidia_fallbacks]
        seen: list[str] = []
        for model in ordered:
            if model and model not in seen:
                seen.append(model)
        return seen

    @property
    def decision_model(self) -> str:
        return (self._settings.nvidia_decision_model or "").strip()

    @property
    def decision_url(self) -> str:
        base = self._settings.nvidia_base_url.rstrip("/")
        path = (self._settings.nvidia_decision_endpoint or "/systemone").strip()
        if not path.startswith("/"):
            path = "/" + path
        return f"{base}{path}"

    def _record(self, record: dict[str, Any]) -> None:
        if self._on_call is None:
            return
        try:
            self._on_call(record)
        except Exception:  # noqa: BLE001 - call logging must never break the LLM call
            logger.warning("llm_call_log_failed")

    async def complete(
        self,
        task_id: str | None,
        purpose: str,
        messages: list[dict[str, str]],
        *,
        temperature: float = 0.1,
        max_tokens: int = 1200,
        timeout: float | None = None,
    ) -> LLMResult:
        started = time.perf_counter()
        models = self.models
        requested_model = models[0] if models else ""
        if not self.configured or not models:
            reason = (
                "NVIDIA_API_KEY is not configured; live LLM calls are unavailable"
                if not self.configured
                else "NVIDIA_MODEL is empty; no model is configured"
            )
            self._record(
                self._log_row(task_id, purpose, requested_model, None, "error", "not_configured",
                              started, 0, False, {})
            )
            raise LLMNotConfigured(reason)

        api_key = self._settings.nvidia_api_key.get_secret_value().strip()  # type: ignore[union-attr]
        url = f"{self._settings.nvidia_base_url.rstrip('/')}/chat/completions"
        headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
        max_attempts = max(1, self._settings.nvidia_max_attempts)
        total_attempts = 0
        fallback_used = False
        last_error: LLMError | None = None
        used_model: str | None = None

        for index, model in enumerate(models):
            if index > 0:
                fallback_used = True
            used_model = model
            attempts_for_model = 0
            while attempts_for_model < max_attempts:
                attempts_for_model += 1
                total_attempts += 1
                payload = {
                    "model": model,
                    "messages": messages,
                    "temperature": temperature,
                    "max_tokens": max_tokens,
                    "stream": False,
                }
                retry_after: float | None = None
                await self._rate_limiter.acquire()
                try:
                    async with httpx.AsyncClient(
                        timeout=timeout or self._settings.nvidia_timeout_seconds,
                        transport=self._transport,
                    ) as client:
                        response = await client.post(url, headers=headers, json=payload)
                except httpx.TimeoutException:
                    last_error = LLMTimeoutError(
                        f"NVIDIA NIM request timed out after {timeout or self._settings.nvidia_timeout_seconds:g}s"
                    )
                    break  # no retry on timeout; try explicit fallback model if configured
                except httpx.HTTPError as exc:
                    last_error = LLMHTTPError(
                        f"NVIDIA NIM network error: {exc.__class__.__name__}",
                        code="network_error",
                        retryable=True,
                    )
                    if attempts_for_model < max_attempts:
                        await self._sleep(self._delay(attempts_for_model, None))
                        continue
                    break

                if response.status_code == 200:
                    try:
                        data = response.json()
                        content = data["choices"][0]["message"]["content"]
                        if not isinstance(content, str) or not content.strip():
                            raise ValueError("empty content")
                    except (ValueError, KeyError, IndexError, TypeError):
                        last_error = LLMFormatError("NVIDIA NIM returned a malformed response envelope")
                        break  # format errors are not retried automatically
                    usage_raw = data.get("usage") or {}
                    usage = {
                        key: int(usage_raw[key])
                        for key in ("prompt_tokens", "completion_tokens", "total_tokens")
                        if isinstance(usage_raw, dict) and isinstance(usage_raw.get(key), int)
                    }
                    served_model = str(data.get("model") or model)
                    latency_ms = int((time.perf_counter() - started) * 1000)
                    self._record(
                        self._log_row(task_id, purpose, requested_model, served_model, "ok", None,
                                      started, total_attempts, fallback_used, usage)
                    )
                    return LLMResult(
                        content=content,
                        model=served_model,
                        requested_model=requested_model,
                        attempts=total_attempts,
                        fallback_used=fallback_used,
                        latency_ms=latency_ms,
                        usage=usage,
                    )

                status = response.status_code
                body_message = self._error_message(response)
                if status == 429 or status >= 500:
                    last_error = LLMHTTPError(
                        f"NVIDIA NIM returned HTTP {status}: {body_message}",
                        status_code=status,
                        code="rate_limited" if status == 429 else "server_error",
                        retryable=True,
                    )
                    if attempts_for_model < max_attempts:
                        retry_after = self._retry_after(response)
                        await self._sleep(self._delay(attempts_for_model, retry_after))
                        continue
                    break  # retries exhausted for this model → explicit fallback if configured
                if status in (401, 403):
                    last_error = LLMHTTPError(
                        "NVIDIA NIM rejected the credentials (HTTP 401/403); check NVIDIA_API_KEY",
                        status_code=status,
                        code="auth_error",
                    )
                    break
                if status == 404:
                    last_error = LLMHTTPError(
                        f"NVIDIA NIM model '{model}' was not found (HTTP 404)",
                        status_code=status,
                        code="model_not_found",
                    )
                    break  # try fallback model if one is explicitly configured
                last_error = LLMHTTPError(
                    f"NVIDIA NIM rejected the request (HTTP {status}): {body_message}",
                    status_code=status,
                    code="request_rejected",
                )
                break
            # Non-retryable auth errors must not try other models with the same key.
            if last_error is not None and last_error.code == "auth_error":
                break

        assert last_error is not None
        self._record(
            self._log_row(task_id, purpose, requested_model, used_model, "error", last_error.code,
                          started, total_attempts, fallback_used, {})
        )
        raise last_error

    async def complete_json(
        self,
        task_id: str | None,
        purpose: str,
        messages: list[dict[str, str]],
        schema: type[T],
        *,
        temperature: float = 0.1,
        max_tokens: int = 1200,
        timeout: float | None = None,
    ) -> tuple[T, LLMResult]:
        """Call the model and validate its JSON output; one repair retry on bad JSON."""
        result = await self.complete(
            task_id, purpose, messages, temperature=temperature, max_tokens=max_tokens, timeout=timeout
        )
        try:
            return parse_model(result.content, schema), result
        except LLMResponseFormatError as first_error:
            logger.warning(
                "llm_json_invalid",
                extra=log_extra(task_id=task_id, purpose=purpose, error=str(first_error)[:200]),
            )
            repair_messages = [
                *messages,
                {"role": "assistant", "content": result.content[:4000]},
                {"role": "user", "content": REPAIR_PROMPT},
            ]
            second = await self.complete(
                task_id,
                f"{purpose}.repair",
                repair_messages,
                temperature=0.0,
                max_tokens=max_tokens,
                timeout=timeout,
            )
            try:
                return parse_model(second.content, schema), second
            except LLMResponseFormatError as second_error:
                raise LLMFormatError(
                    f"LLM returned invalid structured output for {purpose}: {second_error}"
                ) from second_error

    async def decide(
        self,
        task_id: str | None,
        purpose: str,
        state: str,
        questions: dict[str, dict[str, Any]],
        *,
        timeout: float | None = None,
    ) -> dict[str, Any]:
        """Call the dedicated non-chat NVIDIA NIM structured decision endpoint.

        Uses `{nvidia_base_url}{nvidia_decision_endpoint}` (e.g. `/v1/systemone` for
        `nvidia/nemotron-3.5-decision-8b` or `/v1/decisions` for `perplexity-ai/pplx-decider-v1.3`).
        """
        started = time.perf_counter()
        model = self.decision_model
        if not self.configured or not model:
            reason = (
                "NVIDIA_API_KEY is not configured; live decision calls are unavailable"
                if not self.configured
                else "NVIDIA_DECISION_MODEL is empty; no decision model is configured"
            )
            self._record(
                self._log_row(task_id, purpose, model, None, "error", "not_configured",
                              started, 0, False, {})
            )
            raise LLMNotConfiguredError(reason)

        api_key = self._settings.nvidia_api_key.get_secret_value().strip()  # type: ignore[union-attr]
        headers = {
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        }
        payload: dict[str, Any] = {
            "model": model,
            "state": state,
            "questions": questions,
        }
        url = self.decision_url
        req_timeout = float(timeout if timeout is not None else self._settings.nvidia_timeout_seconds)
        max_attempts = self._settings.nvidia_max_attempts

        last_error: LLMError | None = None
        total_attempts = 0
        async with httpx.AsyncClient(timeout=req_timeout, transport=self._transport) as client:
            for attempt in range(1, max_attempts + 1):
                total_attempts += 1
                await self._rate_limiter.acquire()
                try:
                    response = await client.post(url, headers=headers, json=payload)
                except httpx.TimeoutException:
                    last_error = LLMTimeoutError(
                        f"NVIDIA NIM decision endpoint timed out after {req_timeout:.0f}s"
                    )
                    break
                except httpx.HTTPError as exc:
                    last_error = LLMHTTPError(
                        f"NVIDIA NIM decision network error: {exc.__class__.__name__}",
                        code="network_error",
                        retryable=True,
                    )
                    if attempt < max_attempts:
                        await self._sleep(self._delay(attempt, None))
                        continue
                    break

                if response.status_code == 200:
                    try:
                        data = response.json()
                        answers = data["answers"]
                        if not isinstance(answers, dict):
                            raise ValueError("answers must be a JSON object")
                    except (ValueError, KeyError, TypeError):
                        last_error = LLMFormatError(
                            "NVIDIA NIM decision endpoint returned a malformed response envelope"
                        )
                        break
                    served_model = str(data.get("model") or model)
                    latency_ms = int((time.perf_counter() - started) * 1000)
                    self._record(
                        self._log_row(task_id, purpose, model, served_model, "ok", None,
                                      started, total_attempts, False, {})
                    )
                    return {
                        "model": served_model,
                        "answers": answers,
                        "latency_ms": latency_ms,
                    }

                status = response.status_code
                body_message = self._error_message(response)
                if status == 429 or status >= 500:
                    last_error = LLMHTTPError(
                        f"NVIDIA NIM decision returned HTTP {status}: {body_message}",
                        status_code=status,
                        code="rate_limited" if status == 429 else "server_error",
                        retryable=True,
                    )
                    if attempt < max_attempts:
                        retry_after = self._retry_after(response)
                        await self._sleep(self._delay(attempt, retry_after))
                        continue
                    break
                if status in (401, 403):
                    last_error = LLMHTTPError(
                        "NVIDIA NIM rejected the credentials (HTTP 401/403); check NVIDIA_API_KEY",
                        status_code=status,
                        code="auth_error",
                    )
                    break
                last_error = LLMHTTPError(
                    f"NVIDIA NIM decision rejected the request (HTTP {status}): {body_message}",
                    status_code=status,
                    code="request_rejected",
                )
                break

        assert last_error is not None
        self._record(
            self._log_row(task_id, purpose, model, None, "error", last_error.code,
                          started, total_attempts, False, {})
        )
        raise last_error

    # --- helpers ---
    def _delay(self, attempt: int, retry_after: float | None) -> float:
        if retry_after is not None:
            return max(0.0, min(retry_after, MAX_BACKOFF_SECONDS))
        base = self._settings.nvidia_backoff_base_seconds
        return min(base * (2 ** (attempt - 1)), MAX_BACKOFF_SECONDS)

    @staticmethod
    def _retry_after(response: httpx.Response) -> float | None:
        raw = response.headers.get("retry-after")
        if raw is None:
            return None
        try:
            return float(raw)
        except ValueError:
            return None

    @staticmethod
    def _error_message(response: httpx.Response) -> str:
        try:
            err = response.json().get("error", {})
            message = err.get("message") if isinstance(err, dict) else None
            if isinstance(message, str) and message:
                return redact(message)[:200]
        except Exception:  # noqa: BLE001 - non-JSON error body
            pass
        return "no error details"

    @staticmethod
    def _log_row(
        task_id: str | None,
        purpose: str,
        requested_model: str,
        model: str | None,
        status: str,
        error_code: str | None,
        started: float,
        attempts: int,
        fallback_used: bool,
        usage: dict[str, int],
    ) -> dict[str, Any]:
        return {
            "task_id": task_id,
            "purpose": purpose,
            "requested_model": requested_model,
            "model": model,
            "status": status,
            "error_code": error_code,
            "latency_ms": int((time.perf_counter() - started) * 1000),
            "attempts": attempts,
            "fallback_used": fallback_used,
            "prompt_tokens": usage.get("prompt_tokens"),
            "completion_tokens": usage.get("completion_tokens"),
            "total_tokens": usage.get("total_tokens"),
        }
