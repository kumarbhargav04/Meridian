"""Shared test doubles: stub NVIDIA NIM transport (httpx.MockTransport) and fake browser.

Nothing here touches the network (except a local fixture server where a test asks for it).
"""

from __future__ import annotations

import asyncio
import json
import re
import threading
from collections.abc import Callable
from typing import Any

import httpx

from meridian.ai.nim_client import NimClient
from meridian.core.config import Settings

TEST_API_KEY = "nvapi-test-only-key-0000000000000000"

_PURPOSE_MARKERS = (
    ("intent analysis node", "intent"),
    ("planning node", "plan"),
    ("risk assessment node", "risk"),
    ("website selection node", "sites"),
    ("schema generation node", "schema"),
    ("extraction node", "extract"),
    ("recovery node", "recovery"),
)

_PAGE_URL_RE = re.compile(r"^Page URL: (.+)$", re.MULTILINE)
_TARGET_SEL_RE = re.compile(r'^const sel = (".*");$', re.MULTILINE)


def purpose_of(messages: list[dict[str, str]]) -> str:
    system = messages[0]["content"] if messages else ""
    for marker, name in _PURPOSE_MARKERS:
        if marker in system:
            return name
    return "unknown"


def page_url_of(messages: list[dict[str, str]]) -> str | None:
    for message in messages:
        if message["role"] == "user":
            match = _PAGE_URL_RE.search(message["content"])
            if match:
                return match.group(1).strip()
    return None


class NimStub:
    """OpenAI-compatible NIM stub wired into `NimClient` through httpx.MockTransport."""

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        self.keys: list[str] = []
        self.gates: dict[str, threading.Event] = {}
        self.overrides: dict[str, Any] = {}
        self.status_overrides: dict[str, list[int]] = {}
        self.default_model = "stub-model"

    # --- gating (threading.Event is fine: tests poll it with asyncio.sleep) ---
    def block(self, purpose: str) -> None:
        self.gates[purpose] = threading.Event()

    def release(self, purpose: str) -> None:
        event = self.gates.pop(purpose, None)
        if event is not None:
            event.set()

    def release_all(self) -> None:
        for key in list(self.gates):
            self.release(key)

    def calls_for(self, purpose: str) -> list[dict[str, Any]]:
        return [c for c in self.calls if c["purpose"] == purpose]

    def set(self, purpose: str, content: Any) -> None:
        """Set the content for a purpose: a string, dict, list (sequence of replies) or callable."""
        self.overrides[purpose] = content

    def _content_for(
        self, purpose: str, base_purpose: str, messages: list[dict[str, str]], index: int
    ) -> str:
        override = self.overrides.get(purpose) if purpose in self.overrides else self.overrides.get(base_purpose)
        if override is None:
            return json.dumps(self._default(base_purpose, messages))
        if callable(override):
            value = override(messages)
        elif isinstance(override, list):
            value = override[min(index, len(override) - 1)]
        else:
            value = override
        return value if isinstance(value, str) else json.dumps(value)

    @staticmethod
    def _default(purpose: str, messages: list[dict[str, str]]) -> dict[str, Any]:
        if purpose == "intent":
            return {
                "intent": "research",
                "refined_question": "What is the fixture topic?",
                "key_questions": ["What does the fixture page say?"],
            }
        if purpose == "plan":
            return {
                "steps": [
                    {"step": "Find primary sources", "purpose": "Identify pages to read"},
                    {"step": "Read and verify", "purpose": "Extract and verify claims"},
                ]
            }
        if purpose == "risk":
            return {"risk_level": "low", "reasons": ["Read-only public research"], "requires_approval": False}
        if purpose == "sites":
            return {
                "sites": [
                    {"url": "https://fixture.example/page-1", "reason": "Primary source page one"},
                ]
            }
        if purpose == "schema":
            return {
                "name": "fixture_finding",
                "description": "A factual finding extracted from a fixture page",
                "identifier_field": "finding",
                "fields": [
                    {
                        "name": "finding",
                        "description": "A factual statement found on the page",
                        "type": "string",
                        "required": True,
                    }
                ],
            }
        if purpose == "extract":
            return {"records": []}
        if purpose == "recovery":
            return {"next_url": None, "reason": "No further page available in the stub"}
        return {"unexpected": True}

    async def handle(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        messages = body["messages"]
        purpose = purpose_of(messages)
        is_repair = bool(messages) and "could not be parsed" in messages[-1].get("content", "")
        key_name = f"{purpose}.repair" if is_repair else purpose
        self.calls.append(
            {
                "purpose": key_name,
                "base_purpose": purpose,
                "model": body.get("model"),
                "messages": messages,
                "temperature": body.get("temperature"),
                "max_tokens": body.get("max_tokens"),
                "url": str(request.url),
            }
        )
        self.keys.append(request.headers.get("authorization", ""))
        gate = self.gates.get(key_name) or self.gates.get(purpose)
        if gate is not None:
            for _ in range(1000):  # up to ~20 s in tests; keeps the loop responsive
                if gate.is_set():
                    break
                await asyncio.sleep(0.02)
            else:  # pragma: no cover - test hygiene guard
                return httpx.Response(504, json={"error": {"message": "stub gate timed out"}})
        queue = self.status_overrides.get(key_name) or self.status_overrides.get(purpose)
        if queue:
            status = queue.pop(0) if len(queue) > 1 else queue[0]
            if status != 200:
                if status == 429:
                    return httpx.Response(
                        429,
                        headers={"Retry-After": "0"},
                        json={"error": {"message": "stub rate limited"}},
                    )
                return httpx.Response(status, json={"error": {"message": f"stub HTTP {status}"}})
        call_index = sum(1 for c in self.calls if c["base_purpose"] == purpose) - 1
        content = self._content_for(key_name, purpose, messages, call_index)
        return httpx.Response(
            200,
            json={
                "id": "stub-completion",
                "model": self.default_model,
                "choices": [{"index": 0, "message": {"role": "assistant", "content": content}}],
                "usage": {"prompt_tokens": 11, "completion_tokens": 7, "total_tokens": 18},
            },
        )

    def client(self, *, sleep: Callable[[float], Any] | None = None, record: Callable[[dict], None] | None = None) -> NimClient:
        settings = Settings(
            _env_file=None,  # type: ignore[call-arg]
            data_dir=".",  # type: ignore[arg-type]
            nvidia_api_key=TEST_API_KEY,
            nvidia_backoff_base_seconds=0.0,
            nvidia_max_attempts=3,
        )
        return NimClient(
            settings,
            transport=httpx.MockTransport(self.handle),
            on_call=record,
            sleep=sleep or _noop_sleep,
        )


async def _noop_sleep(_seconds: float) -> None:
    return None


_TINY_PNG_BASE64 = (
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+/p9sAAAAASUVORK5CYII="
)


class FakeBrowser:
    """In-memory stand-in for `EngineClient` used by graph/API tests.

    `pages` maps a URL to a dict describing the page:
    `{"title", "text", "html"?, "challenge_dom"?, "final_url"?}`. An Exception instance as a
    page value makes navigation fail with that exception.
    """

    def __init__(self, pages: dict[str, Any] | None = None) -> None:
        self.pages = pages or {}
        self.calls: list[tuple[str, Any]] = []
        self.sessions: dict[str, dict[str, Any]] = {}
        self.open_pages: dict[str, dict[str, Any]] = {}
        self.on_new_page: Callable[[str], None] | None = None
        self.action_calls: list[dict[str, Any]] = []
        self.screenshot_calls: list[tuple[str, str]] = []
        # Optional hook: callable(page_record, action_dict) -> dict outcome (may be async).
        # Outcome keys: "navigate_to", "detail", "error" (tuple status, code, message) or
        # "exception" (Exception instance), optionally "delay" seconds before returning.
        self.on_action: Any = None
        self._page_counter = 0
        self._session_counter = 0

    async def create_session(
        self,
        *,
        headless: bool = True,
        stealth_compatibility_mode: bool = False,
        block_non_essential_assets: bool = False,
        timeout: float | None = None,
    ) -> dict[str, Any]:
        self._session_counter += 1
        session_id = f"fake-session-{self._session_counter}"
        self.sessions[session_id] = {
            "stealth": stealth_compatibility_mode,
            "headless": headless,
            "block_non_essential_assets": block_non_essential_assets,
        }
        self.calls.append(("create_session", {"stealth": stealth_compatibility_mode}))
        return {"session_id": session_id, "engine": "fake"}

    async def close_session(self, session_id: str, *, timeout: float | None = None) -> dict[str, Any]:
        self.calls.append(("close_session", session_id))
        self.sessions.pop(session_id, None)
        self.open_pages = {
            pid: page for pid, page in self.open_pages.items() if page["session_id"] != session_id
        }
        return {"closed": True}

    async def new_page(self, session_id: str, *, url: str | None = None, wait_until: str = "load", timeout: float | None = None) -> dict[str, Any]:
        if session_id not in self.sessions:
            raise FakeEngineError(404, "session_not_found", "unknown session")
        self.calls.append(("new_page", url))
        if self.on_new_page is not None:
            self.on_new_page(url or "")
        page = self.pages.get(url or "")
        if page is None:
            raise FakeEngineError(502, "navigation_failed", f"navigation to {url} failed in fake browser")
        if isinstance(page, Exception):
            raise page
        self._page_counter += 1
        page_id = f"page-{self._page_counter}"
        self.open_pages[page_id] = {"session_id": session_id, "url": url, "page": page}
        return {
            "page_id": page_id,
            "url": page.get("final_url") or url,
            "title": page.get("title", ""),
        }

    async def navigate(
        self, session_id: str, page_id: str, url: str, *, wait_until: str = "load", timeout: float | None = None
    ) -> dict[str, Any]:
        if session_id not in self.sessions:
            raise FakeEngineError(404, "session_not_found", "unknown session")
        opened = self.open_pages.get(page_id)
        if opened is None or opened["session_id"] != session_id:
            raise FakeEngineError(404, "page_not_found", "unknown page")
        page = self.pages.get(url)
        if page is None:
            raise FakeEngineError(502, "navigation_failed", f"navigation to {url} failed in fake browser")
        if isinstance(page, Exception):
            raise page
        self.calls.append(("navigate", url))
        opened["url"] = url
        opened["page"] = page
        return {
            "page_id": page_id,
            "url": page.get("final_url") or url,
            "title": page.get("title", ""),
        }

    async def evaluate(self, session_id: str, page_id: str, script: str, *, timeout: float | None = None) -> Any:
        if session_id not in self.sessions:
            raise FakeEngineError(404, "session_not_found", "unknown session")
        page = self.open_pages.get(page_id)
        if page is None:
            raise FakeEngineError(404, "page_not_found", "unknown page")
        data = page["page"]
        if "__meridian_target_inspection__" in script:
            targets = data.get("targets")
            match = _TARGET_SEL_RE.search(script)
            selector = json.loads(match.group(1)) if match else ""
            if isinstance(targets, dict):
                metadata = targets.get(selector)
                if metadata is None:
                    return {"ok": False, "error": "element_not_found"}
                return metadata
            return {
                "ok": True,
                "tag": "div",
                "type": "",
                "text": "",
                "attrs": {},
                "inside_form": False,
                "form_action": "",
                "is_submit": False,
            }
        return {
            "url": data.get("final_url") or page["url"],
            "title": data.get("title", ""),
            "text": data.get("text", ""),
            "html": data.get("html", ""),
            "challenge_dom": bool(data.get("challenge_dom", False)),
        }

    async def extract(
        self,
        session_id: str,
        page_id: str,
        *,
        selector: str | None = None,
        max_chars: int | None = None,
        timeout: float | None = None,
    ) -> dict[str, Any]:
        if session_id not in self.sessions:
            raise FakeEngineError(404, "session_not_found", "unknown session")
        opened = self.open_pages.get(page_id)
        if opened is None or opened["session_id"] != session_id:
            raise FakeEngineError(404, "page_not_found", "unknown page")
        self.calls.append(("extract", {"selector": selector, "max_chars": max_chars}))
        data = opened["page"]
        html = data.get("html", "")
        text = " ".join(str(data.get("text", "")).split())
        markdown = f"# {data.get('title', '')}\n\n{text}".strip()
        if max_chars is not None and len(markdown) > max_chars:
            markdown = markdown[:max_chars]
            truncated = True
        else:
            truncated = False
        return {
            "page_id": page_id,
            "selector": selector,
            "markdown": markdown,
            "length": len(markdown),
            "truncated": truncated,
            "structured": {
                "title": data.get("title") or None,
                "description": None,
                "headings": [{"level": 1, "text": str(data.get("title", ""))}] if data.get("title") else [],
                "links": [],
                "text_length": len(text),
                "word_count": len(text.split()),
            },
            "html_was_present": bool(html),
        }

    async def screenshot(self, session_id: str, page_id: str, *, timeout: float | None = None) -> dict[str, Any]:
        if page_id not in self.open_pages:
            raise FakeEngineError(404, "page_not_found", "unknown page")
        self.screenshot_calls.append((session_id, page_id))
        return {"format": "png", "base64": _TINY_PNG_BASE64, "bytes": 68}

    async def perform_action(
        self, session_id: str, page_id: str, action: dict[str, Any], *, timeout: float | None = None
    ) -> dict[str, Any]:
        if session_id not in self.sessions:
            raise FakeEngineError(404, "session_not_found", "unknown session")
        opened = self.open_pages.get(page_id)
        if opened is None or opened["session_id"] != session_id:
            raise FakeEngineError(404, "page_not_found", "unknown page")
        self.action_calls.append({"session_id": session_id, "page_id": page_id, "action": dict(action)})
        name = str(action.get("action", ""))
        outcome: Any = None
        if self.on_action is not None:
            outcome = self.on_action(opened, dict(action))
            if asyncio.iscoroutine(outcome):
                outcome = await outcome
        if outcome is None:
            outcome = {}
        if not isinstance(outcome, dict):
            raise FakeEngineError(400, "action_failed", "fake action hook returned an invalid outcome")
        if outcome.get("exception") is not None:
            raise outcome["exception"]
        if outcome.get("error") is not None:
            status, code, message = outcome["error"]
            raise FakeEngineError(int(status), str(code), str(message))
        target_url = outcome.get("navigate_to")
        if target_url:
            page = self.pages.get(target_url)
            if page is None:
                raise FakeEngineError(502, "navigation_failed", f"navigation to {target_url} failed")
            if isinstance(page, Exception):
                raise page
            opened["url"] = target_url
            opened["page"] = page
        detail = outcome.get("detail")
        if detail is None:
            detail = {"ok": True, "action": name}
        data = opened["page"]
        return {
            "page_id": page_id,
            "action": name,
            "url": data.get("final_url") or opened["url"],
            "title": data.get("title", ""),
            "elapsed_ms": 4,
            "detail": detail,
        }

    async def close_page(self, session_id: str, page_id: str, *, timeout: float | None = None) -> dict[str, Any]:
        self.calls.append(("close_page", page_id))
        self.open_pages.pop(page_id, None)
        return {"closed": True}


class FakeEngineError(Exception):
    def __init__(self, status_code: int, code: str, message: str) -> None:
        super().__init__(f"engine error {status_code} [{code}]: {message}")
        self.status_code = status_code
        self.code = code
        self.message = message
