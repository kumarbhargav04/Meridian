"""NIM client tests against a stub transport (no network) and a local slow server for timeout."""

from __future__ import annotations

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import httpx
import pytest
from meridian.ai import prompts
from meridian.ai.errors import (
    LLMError,
    LLMFormatError,
    LLMHTTPError,
    LLMNotConfigured,
    LLMTimeoutError,
)
from meridian.ai.json_utils import (
    JsonExtractionError,
    LLMResponseFormatError,
    extract_json,
    parse_model,
)
from meridian.ai.nim_client import NimClient
from meridian.ai.schemas import StrictModel
from meridian.core.config import Settings
from tests.fakes import TEST_API_KEY, NimStub


class Intent(StrictModel):
    intent: str
    refined_question: str
    key_questions: list[str]


def make_client(
    handler: Any,
    **overrides: Any,
) -> NimClient:
    values: dict[str, Any] = {
        "nvidia_api_key": TEST_API_KEY,
        "nvidia_backoff_base_seconds": 0.0,
        "nvidia_max_attempts": 3,
    }
    values.update(overrides)
    settings = Settings(_env_file=None, data_dir=".", **values)  # type: ignore[arg-type,call-arg]
    return NimClient(settings, transport=httpx.MockTransport(handler), sleep=_noop)


def ok_response(content: str, model: str = "served-model") -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "id": "cmpl-1",
            "model": model,
            "choices": [{"message": {"role": "assistant", "content": content}}],
            "usage": {"prompt_tokens": 5, "completion_tokens": 3, "total_tokens": 8},
        },
    )


MESSAGES = prompts.intent_messages("What is the fixture topic?")
VALID = json.dumps({"intent": "research", "refined_question": "What?", "key_questions": ["Q1"]})


async def _noop(_seconds: float) -> None:
    return None


# --------------------------------------------------------------------------- JSON utils
def test_extract_json_plain_and_fenced() -> None:
    assert extract_json('{"a": 1}') == {"a": 1}
    assert extract_json('```json\n{"a": 2}\n```') == {"a": 2}
    assert extract_json('Here is the answer:\n```\n{"a": 3}\n```\nThanks') == {"a": 3}


def test_extract_json_repairs_trailing_commas_and_smart_quotes() -> None:
    assert extract_json('{"a": 1, "b": [1, 2,],}') == {"a": 1, "b": [1, 2]}
    assert extract_json('{\u201ca\u201d: \u201chello\u201d}') == {"a": "hello"}


def test_extract_json_balanced_object_with_surrounding_prose() -> None:
    text = 'Sure! {"a": {"b": "x}y"}, "c": 2} done.'
    assert extract_json(text) == {"a": {"b": "x}y"}, "c": 2}


def test_extract_json_errors() -> None:
    with pytest.raises(JsonExtractionError):
        extract_json("not json at all")
    with pytest.raises(JsonExtractionError):
        extract_json("")
    with pytest.raises(LLMResponseFormatError):
        parse_model("not json at all", Intent)
    with pytest.raises(LLMResponseFormatError):
        parse_model("[1, 2, 3]", Intent)


def test_parse_model_rejects_missing_or_extra_fields() -> None:
    missing = json.dumps({"intent": "research"})
    with pytest.raises(LLMResponseFormatError) as exc:
        parse_model(missing, Intent)
    assert "refined_question" in str(exc.value)
    extra = json.dumps(
        {"intent": "research", "refined_question": "x", "key_questions": ["q"], "extra": 1}
    )
    with pytest.raises(LLMResponseFormatError) as exc2:
        parse_model(extra, Intent)
    assert "extra" in str(exc2.value)
    with pytest.raises(LLMResponseFormatError):
        parse_model(json.dumps({"intent": "a", "refined_question": 5, "key_questions": "q"}), Intent)


# --------------------------------------------------------------------------- not configured
async def test_not_configured_makes_no_request_and_logs_error() -> None:
    requests: list[Any] = []

    def handler(request: httpx.Request) -> httpx.Response:  # pragma: no cover - must not run
        requests.append(request)
        return ok_response(VALID)

    rows: list[dict[str, Any]] = []
    client = make_client(handler, nvidia_api_key=None)
    client._on_call = rows.append  # type: ignore[assignment]
    assert client.configured is False
    with pytest.raises(LLMNotConfigured) as exc:
        await client.complete("task-1", "intent", MESSAGES)
    assert exc.value.code == "not_configured"
    assert requests == []
    assert rows[0]["status"] == "error"
    assert rows[0]["error_code"] == "not_configured"
    assert rows[0]["attempts"] == 0
    assert rows[0]["requested_model"] == client.models[0]


async def test_blank_key_is_not_configured() -> None:
    settings = Settings(
        _env_file=None,  # type: ignore[call-arg]
        data_dir=".",  # type: ignore[arg-type]
        nvidia_api_key="   ",
    )
    assert settings.nvidia_configured is False
    assert NimClient(settings).configured is False


async def test_empty_model_list_raises_not_configured_instead_of_index_error() -> None:
    requests: list[httpx.Request] = []
    rows: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:  # pragma: no cover - must not run
        requests.append(request)
        return ok_response(VALID)

    client = make_client(handler, nvidia_model="", nvidia_model_fallbacks="")
    client._on_call = rows.append  # type: ignore[assignment]
    assert client.models == []
    with pytest.raises(LLMNotConfigured) as exc:
        await client.complete("task-1", "intent", MESSAGES)
    assert "no model is configured" in exc.value.message
    assert requests == []
    assert rows[0]["requested_model"] == ""
    assert rows[0]["error_code"] == "not_configured"


# --------------------------------------------------------------------------- success / request shape
async def test_success_returns_content_and_metadata_and_sends_bearer_key() -> None:
    seen: list[httpx.Request] = []
    rows: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return ok_response(VALID)

    client = make_client(handler)
    client._on_call = rows.append  # type: ignore[assignment]
    result = await client.complete("task-9", "intent", MESSAGES, temperature=0.2, max_tokens=100)
    assert result.content == VALID
    assert result.model == "served-model"
    assert result.requested_model == "nvidia/nemotron-3.5-lightning-30b-a3b"
    assert result.attempts == 1
    assert result.fallback_used is False
    assert result.usage == {"prompt_tokens": 5, "completion_tokens": 3, "total_tokens": 8}
    request = seen[0]
    assert str(request.url) == "https://integrate.api.nvidia.com/v1/chat/completions"
    assert request.headers["authorization"] == f"Bearer {TEST_API_KEY}"
    body = json.loads(request.content)
    assert body["model"] == "nvidia/nemotron-3.5-lightning-30b-a3b"
    assert body["messages"] == MESSAGES
    assert body["temperature"] == 0.2
    assert body["max_tokens"] == 100
    assert body["stream"] is False
    assert rows[0]["status"] == "ok"
    assert rows[0]["model"] == "served-model"
    assert rows[0]["prompt_tokens"] == 5
    # the record carries metadata only - no prompt/completion/key material
    serialized = json.dumps(rows[0])
    assert "hello" not in serialized and TEST_API_KEY not in serialized and "research" not in serialized


# --------------------------------------------------------------------------- retries
async def test_429_then_success_retries_with_backoff() -> None:
    sleeps: list[float] = []
    responses = [
        httpx.Response(429, headers={"Retry-After": "0.25"}, json={"error": {"message": "slow down"}}),
        ok_response(VALID),
    ]

    def handler(request: httpx.Request) -> httpx.Response:
        return responses.pop(0)

    async def fake_sleep(seconds: float) -> None:
        sleeps.append(seconds)

    settings = Settings(
        _env_file=None,  # type: ignore[call-arg]
        data_dir=".",  # type: ignore[arg-type]
        nvidia_api_key=TEST_API_KEY,
        nvidia_backoff_base_seconds=0.5,
        nvidia_max_attempts=3,
    )
    rows: list[dict[str, Any]] = []
    client = NimClient(settings, transport=httpx.MockTransport(handler), sleep=fake_sleep, on_call=rows.append)
    result = await client.complete("t", "intent", MESSAGES)
    assert result.attempts == 2
    assert sleeps == [0.25]  # Retry-After honoured (and capped)
    assert rows[0]["status"] == "ok"
    assert rows[0]["attempts"] == 2


async def test_500_exhausts_retries_with_exponential_backoff_without_fallback() -> None:
    sleeps: list[float] = []

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(503, json={"error": {"message": "upstream boom"}})

    async def fake_sleep(seconds: float) -> None:
        sleeps.append(seconds)

    settings = Settings(
        _env_file=None,  # type: ignore[call-arg]
        data_dir=".",  # type: ignore[arg-type]
        nvidia_api_key=TEST_API_KEY,
        nvidia_backoff_base_seconds=0.5,
        nvidia_max_attempts=3,
    )
    rows: list[dict[str, Any]] = []
    client = NimClient(settings, transport=httpx.MockTransport(handler), sleep=fake_sleep, on_call=rows.append)
    with pytest.raises(LLMHTTPError) as exc:
        await client.complete("t", "intent", MESSAGES)
    assert exc.value.code == "server_error"
    assert exc.value.status_code == 503
    assert exc.value.retryable is True
    assert sleeps == [0.5, 1.0]  # exponential: base * 2^(attempt-1)
    assert rows[0]["status"] == "error"
    assert rows[0]["error_code"] == "server_error"
    assert rows[0]["attempts"] == 3
    assert rows[0]["fallback_used"] is False


async def test_retry_after_is_capped() -> None:
    sleeps: list[float] = []

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(429, headers={"Retry-After": "999"}, json={})

    async def fake_sleep(seconds: float) -> None:
        sleeps.append(seconds)

    settings = Settings(
        _env_file=None,  # type: ignore[call-arg]
        data_dir=".",  # type: ignore[arg-type]
        nvidia_api_key=TEST_API_KEY,
        nvidia_max_attempts=2,
    )
    client = NimClient(settings, transport=httpx.MockTransport(handler), sleep=fake_sleep)
    with pytest.raises(LLMHTTPError):
        await client.complete("t", "intent", MESSAGES)
    assert sleeps == [5.0]  # MAX_BACKOFF_SECONDS


async def test_network_error_is_retried_then_reported() -> None:
    attempts = {"n": 0}
    sleeps: list[float] = []

    def handler(request: httpx.Request) -> httpx.Response:
        attempts["n"] += 1
        raise httpx.ConnectError("connection refused", request=request)

    async def fake_sleep(seconds: float) -> None:
        sleeps.append(seconds)

    client = make_client(handler)
    client._sleep = fake_sleep  # type: ignore[assignment]
    rows: list[dict[str, Any]] = []
    client._on_call = rows.append  # type: ignore[assignment]
    with pytest.raises(LLMHTTPError) as exc:
        await client.complete("t", "intent", MESSAGES)
    assert exc.value.code == "network_error"
    assert attempts["n"] == 3
    assert len(sleeps) == 2
    assert rows[0]["error_code"] == "network_error"
    assert rows[0]["attempts"] == 3


# --------------------------------------------------------------------------- timeouts
class _SlowHandler(BaseHTTPRequestHandler):
    delay = 2.0

    def do_POST(self) -> None:  # noqa: N802 - http.server API
        length = int(self.headers.get("content-length", "0"))
        self.rfile.read(length)
        time.sleep(self.delay)
        try:
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(b"{}")
        except OSError:  # client gave up (expected for the timeout test)
            pass

    def log_message(self, *args: Any) -> None:  # silence test server logging
        return


async def test_timeout_against_real_slow_local_server() -> None:
    server = ThreadingHTTPServer(("127.0.0.1", 0), _SlowHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        settings = Settings(
            _env_file=None,  # type: ignore[call-arg]
            data_dir=".",  # type: ignore[arg-type]
            nvidia_api_key=TEST_API_KEY,
            nvidia_base_url=f"http://127.0.0.1:{server.server_address[1]}/v1",
            nvidia_timeout_seconds=0.3,
            nvidia_max_attempts=3,
        )
        rows: list[dict[str, Any]] = []
        client = NimClient(settings, on_call=rows.append)
        started = time.perf_counter()
        with pytest.raises(LLMTimeoutError) as exc:
            await client.complete("t", "intent", MESSAGES)
        elapsed = time.perf_counter() - started
        assert exc.value.code == "timeout"
        assert exc.value.retryable is True
        # Returned at the configured timeout (with generous CI/Windows scheduling jitter),
        # well before the 2.0 s server delay.
        assert elapsed < 1.2, elapsed
        assert rows[0]["status"] == "error"
        assert rows[0]["error_code"] == "timeout"
        assert rows[0]["attempts"] == 1  # timeouts are not retried on the same model
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


# --------------------------------------------------------------------------- explicit fallback policy
async def test_404_without_configured_fallback_raises_model_not_found() -> None:
    rows: list[dict[str, Any]] = []
    client = make_client(lambda request: httpx.Response(404, json={"error": {"message": "no such model"}}))
    client._on_call = rows.append  # type: ignore[assignment]
    with pytest.raises(LLMHTTPError) as exc:
        await client.complete("t", "intent", MESSAGES)
    assert exc.value.code == "model_not_found"
    assert rows[0]["attempts"] == 1
    assert rows[0]["fallback_used"] is False
    assert client.models == ["nvidia/nemotron-3.5-lightning-30b-a3b"]


async def test_explicit_fallback_model_is_used_after_primary_failure() -> None:
    seen_models: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        seen_models.append(body["model"])
        if body["model"] == "primary/model":
            return httpx.Response(404, json={"error": {"message": "not found"}})
        return ok_response(VALID, model="fallback/model")

    rows: list[dict[str, Any]] = []
    client = make_client(
        handler, nvidia_model="primary/model", nvidia_model_fallbacks="fallback/model, backup/model"
    )
    client._on_call = rows.append  # type: ignore[assignment]
    assert client.models == ["primary/model", "fallback/model", "backup/model"]
    result = await client.complete("t", "intent", MESSAGES)
    assert result.fallback_used is True
    assert result.model == "fallback/model"
    assert result.requested_model == "primary/model"
    assert seen_models == ["primary/model", "fallback/model"]
    assert rows[0]["fallback_used"] is True
    assert rows[0]["model"] == "fallback/model"


async def test_fallback_after_exhausted_rate_limits_then_success() -> None:
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        model = json.loads(request.content)["model"]
        seen.append(model)
        if model == "primary/model":
            return httpx.Response(429, json={"error": {"message": "rate limited"}})
        return ok_response(VALID, model="fallback/model")

    settings = Settings(
        _env_file=None,  # type: ignore[call-arg]
        data_dir=".",  # type: ignore[arg-type]
        nvidia_api_key=TEST_API_KEY,
        nvidia_model="primary/model",
        nvidia_model_fallbacks="fallback/model",
        nvidia_max_attempts=2,
        nvidia_backoff_base_seconds=0.0,
    )

    async def noop(_: float) -> None:
        return None

    rows: list[dict[str, Any]] = []
    client = NimClient(settings, transport=httpx.MockTransport(handler), sleep=noop, on_call=rows.append)
    result = await client.complete("t", "intent", MESSAGES)
    assert result.attempts == 3  # 2 attempts primary + 1 fallback
    assert result.fallback_used is True
    assert seen == ["primary/model", "primary/model", "fallback/model"]
    assert rows[0]["attempts"] == 3


async def test_auth_error_does_not_retry_or_fall_back() -> None:
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        return httpx.Response(401, json={"error": {"message": "invalid key"}})

    client = make_client(
        handler, nvidia_model="primary/model", nvidia_model_fallbacks="fallback/model"
    )
    with pytest.raises(LLMHTTPError) as exc:
        await client.complete("t", "intent", MESSAGES)
    assert exc.value.code == "auth_error"
    assert exc.value.status_code == 401
    assert calls["n"] == 1


async def test_upstream_error_echoing_key_is_redacted() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            400, json={"error": {"message": f"bad request with key {TEST_API_KEY}"}}
        )

    rows: list[dict[str, Any]] = []
    client = make_client(handler)
    client._on_call = rows.append  # type: ignore[assignment]
    with pytest.raises(LLMHTTPError) as exc:
        await client.complete("t", "intent", MESSAGES)
    assert TEST_API_KEY not in str(exc.value)
    assert "***REDACTED***" in str(exc.value)
    assert TEST_API_KEY not in json.dumps(rows[0])


async def test_rate_limit_error_message_is_generic_and_safe() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(429, json={"error": {"message": "slow down"}})

    client = make_client(handler, nvidia_max_attempts=1)
    with pytest.raises(LLMHTTPError) as exc:
        await client.complete("t", "intent", MESSAGES)
    assert exc.value.code == "rate_limited"
    assert TEST_API_KEY not in str(exc.value)


# --------------------------------------------------------------------------- malformed envelopes
async def test_malformed_envelope_is_a_format_error_and_not_retried() -> None:
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        return httpx.Response(200, json={"choices": []})

    rows: list[dict[str, Any]] = []
    client = make_client(handler)
    client._on_call = rows.append  # type: ignore[assignment]
    with pytest.raises(LLMFormatError):
        await client.complete("t", "intent", MESSAGES)
    assert calls["n"] == 1
    assert rows[0]["status"] == "error"
    assert rows[0]["error_code"] == "invalid_response"


async def test_empty_content_is_a_format_error() -> None:
    client = make_client(lambda request: ok_response("   "))
    with pytest.raises(LLMFormatError):
        await client.complete("t", "intent", MESSAGES)


async def test_non_json_200_is_a_format_error() -> None:
    client = make_client(lambda request: httpx.Response(200, text="<html>oops</html>"))
    with pytest.raises(LLMFormatError):
        await client.complete("t", "intent", MESSAGES)


# --------------------------------------------------------------------------- complete_json
async def test_complete_json_parses_fenced_json() -> None:
    stub = NimStub()
    stub.set("intent", 'Sure, here you go:\n```json\n' + VALID + "\n```")
    client = stub.client()
    data, result = await client.complete_json("t", "intent", MESSAGES, Intent)
    assert isinstance(data, Intent)
    assert data.intent == "research"
    assert result.model == "stub-model"
    assert len(stub.calls) == 1


async def test_complete_json_repairs_malformed_output_with_one_retry() -> None:
    stub = NimStub()
    stub.set("intent", ["this is not json", VALID])
    rows: list[dict[str, Any]] = []
    client = stub.client(record=rows.append)
    data, result = await client.complete_json("t", "intent", MESSAGES, Intent)
    assert data.refined_question == "What?"
    assert result.content == VALID
    purposes = [c["purpose"] for c in stub.calls]
    assert purposes == ["intent", "intent.repair"]
    repair_messages = stub.calls[1]["messages"]
    assert repair_messages[-2] == {"role": "assistant", "content": "this is not json"}
    assert "ONLY the corrected JSON object" in repair_messages[-1]["content"]
    assert [r["purpose"] for r in rows] == ["intent", "intent.repair"]


async def test_complete_json_incomplete_arguments_triggers_repair_then_error() -> None:
    stub = NimStub()
    stub.set("intent", [json.dumps({"intent": "research"}), json.dumps({"intent": "still incomplete"})])
    client = stub.client()
    with pytest.raises(LLMFormatError) as exc:
        await client.complete_json("t", "intent", MESSAGES, Intent)
    assert "invalid structured output" in str(exc.value)
    assert [c["purpose"] for c in stub.calls] == ["intent", "intent.repair"]


async def test_complete_json_repair_succeeds_after_schema_violation() -> None:
    stub = NimStub()
    stub.set(
        "intent",
        [
            json.dumps({"intent": "research", "refined_question": "x"}),
            VALID,
        ],
    )
    client = stub.client()
    data, _ = await client.complete_json("t", "intent", MESSAGES, Intent)
    assert data.key_questions == ["Q1"]
    assert [c["purpose"] for c in stub.calls] == ["intent", "intent.repair"]


async def test_call_logger_failure_never_breaks_the_call() -> None:
    def broken(_record: dict[str, Any]) -> None:
        raise RuntimeError("db down")

    stub = NimStub()
    client = stub.client(record=broken)
    result = await client.complete("t", "intent", MESSAGES)
    assert result.content


async def test_error_codes_are_safe_strings() -> None:
    # every LLM error exposes a stable machine code
    assert LLMError("x").code == "llm_error"
    assert LLMNotConfigured("x").code == "not_configured"
    assert LLMTimeoutError("x").retryable is True
    assert LLMFormatError("x").code == "invalid_response"
