"""Phase 6 workflow + API tests: task-specific schema generation, extraction, verification,
results API and evidence viewer API (stub NIM + fake browser, no network).
"""

from __future__ import annotations

import json
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

import httpx
from fastapi.testclient import TestClient

from meridian.main import create_app
from meridian.tasks import repository as repo
from tests.conftest import make_settings
from tests.fakes import TEST_API_KEY, FakeBrowser, NimStub, page_url_of

PAGE_1 = "https://fixture.example/page-1"
PAGE_2 = "https://fixture.example/page-2"

BOOK_TEXT = (
    "The book 'Fixture Guide' costs 19.99 USD. It is in stock. "
    "See https://books.example/fixture-guide. Published 2024-03-01. "
    "Authors: Ada Lovelace and Alan Turing."
)

BOOK_SCHEMA = {
    "name": "book_offer",
    "description": "Book offers with price and availability",
    "identifier_field": "title",
    "fields": [
        {"name": "title", "description": "Book title", "type": "string", "required": True},
        {"name": "price", "description": "Price in USD", "type": "number", "required": True},
        {"name": "in_stock", "description": "Availability", "type": "boolean", "required": False},
        {"name": "url", "description": "Book page URL", "type": "url", "required": False},
        {"name": "published", "description": "Publication date", "type": "date", "required": False},
        {"name": "authors", "description": "Author names", "type": "list_string", "required": False},
    ],
}

BOOK_RECORDS = {
    "records": [
        {
            "values": {
                "title": "Fixture Guide",
                "price": 19.99,
                "in_stock": True,
                "url": "https://books.example/fixture-guide",
                "published": "2024-03-01",
                "authors": ["Ada Lovelace", "Alan Turing"],
            },
            "evidence": [
                {
                    "field": "title",
                    "quote": "The book 'Fixture Guide' costs 19.99 USD.",
                    "confidence": 0.93,
                },
                {
                    "field": "price",
                    "quote": "The book 'Fixture Guide' costs 19.99 USD.",
                    "confidence": 0.91,
                },
                {"field": "in_stock", "quote": "It is in stock.", "confidence": 0.8},
                {
                    "field": "url",
                    "quote": "See https://books.example/fixture-guide.",
                    "confidence": 0.9,
                },
                {
                    "field": "published",
                    "quote": "Published 2024-03-01.",
                    "confidence": 0.85,
                },
                {
                    "field": "authors",
                    "quote": "Authors: Ada Lovelace and Alan Turing.",
                    "confidence": 0.88,
                },
            ],
        }
    ]
}

PRICE_SCHEMA = {
    "name": "widget_price",
    "description": "Widget price observed on a page",
    "identifier_field": "title",
    "fields": [
        {"name": "title", "description": "Product title", "type": "string", "required": True},
        {"name": "price", "description": "Price in USD", "type": "number", "required": True},
    ],
}


@contextmanager
def api_app(
    tmp_path: Path,
    *,
    stub: NimStub | None = None,
    browser: FakeBrowser | None = None,
    **overrides: Any,
) -> Iterator[tuple[TestClient, NimStub, FakeBrowser, Any]]:
    stub = stub or NimStub()
    browser = browser or FakeBrowser(
        {PAGE_1: {"title": "Fixture Guide Page", "text": BOOK_TEXT}}
    )
    values: dict[str, Any] = {
        "engine_autostart": False,
        "nvidia_api_key": TEST_API_KEY,
        "task_max_concurrent": 2,
        "task_max_recovery_attempts": 0,
    }
    values.update(overrides)
    settings = make_settings(tmp_path, **values)
    app = create_app(
        settings,
        nim_transport=httpx.MockTransport(stub.handle),
        browser_provider=browser,
    )
    with TestClient(app) as client:
        yield client, stub, browser, app


def wait_for(
    client: TestClient, task_id: str, statuses: set[str] | str, *, timeout: float = 15.0
) -> dict[str, Any]:
    wanted = {statuses} if isinstance(statuses, str) else statuses
    deadline = time.monotonic() + timeout
    last: dict[str, Any] = {}
    while time.monotonic() < deadline:
        response = client.get(f"/api/tasks/{task_id}")
        assert response.status_code == 200, response.text
        last = response.json()
        if last["status"] in wanted:
            return last
        time.sleep(0.02)
    raise AssertionError(f"task {task_id} did not reach {wanted}; last={last}")


def start_task(client: TestClient, prompt: str = "Find book offers") -> str:
    response = client.post("/api/tasks", json={"prompt": prompt, "auto_start": True})
    assert response.status_code == 201, response.text
    return response.json()["id"]


def test_workflow_uses_llm_generated_custom_schema_and_results_and_evidence_apis(
    tmp_path: Path,
) -> None:
    stub = NimStub()
    stub.set("schema", BOOK_SCHEMA)
    stub.set("extract", BOOK_RECORDS)
    with api_app(tmp_path, stub=stub) as (client, _stub, _browser, _app):
        task_id = start_task(client)
        task = wait_for(client, task_id, {"completed", "failed"})
        assert task["status"] == "completed", task
        result = task["result"]

        # The schema was generated by a dedicated LLM call before extraction, never hardcoded.
        purposes = [c["purpose"] for c in client.get(f"/api/tasks/{task_id}/llm-calls").json()["calls"]]
        assert purposes == ["intent", "plan", "risk", "sites", "schema", "extract"]
        schema_call = stub.calls_for("schema")[0]
        assert "schema generation node" in schema_call["messages"][0]["content"]
        extract_call = stub.calls_for("extract")[0]
        user_prompt = extract_call["messages"][1]["content"]
        assert '"name": "book_offer"' in user_prompt
        assert '"price"' in user_prompt and '"authors"' in user_prompt
        assert user_prompt.count("</untrusted_content>") == 1

        # Result includes the generated schema (with Pydantic JSON Schema), typed records, summary.
        assert result["schema"]["generator"] == "llm"
        assert result["schema"]["task_schema"]["name"] == "book_offer"
        assert result["schema"]["json_schema"]["properties"].keys() >= {
            "title",
            "price",
            "in_stock",
            "url",
            "published",
            "authors",
        }
        assert task["output_schema"] == result["schema"]
        assert result["verified_count"] == 6 and result["unverified_count"] == 0
        record = result["records"][0]
        assert record["status"] == "verified"
        assert record["values"]["title"] == "Fixture Guide"
        assert record["values"]["price"] == 19.99
        assert record["values"]["in_stock"] is True
        assert record["values"]["authors"] == ["Ada Lovelace", "Alan Turing"]
        assert record["field_statuses"] == {
            name: "verified"
            for name in ("title", "price", "in_stock", "url", "published", "authors")
        }
        assert result["verification_summary"]["claims"]["verified"] == 6
        assert result["verification_summary"]["records"]["verified"] == 1
        # Report is generated from verified, attributed data and includes the task schema.
        assert "book_offer" in result["report_markdown"]
        assert "## Verified records" in result["report_markdown"]
        assert "Fixture Guide" in result["report_markdown"]
        assert PAGE_1 in result["report_markdown"]

        # Results API.
        results = client.get(f"/api/tasks/{task_id}/results")
        assert results.status_code == 200
        body = results.json()
        assert body["task_id"] == task_id and body["status"] == "completed"
        assert body["schema"]["task_schema"]["name"] == "book_offer"
        assert body["records"][0]["values"]["title"] == "Fixture Guide"
        assert body["verification_summary"]["claims"]["verified"] == 6
        assert "## Verified findings" in body["report_markdown"]
        assert body["verified_count"] == 6 and body["unverified_count"] == 0

        # Evidence API: every required provenance field + deterministic checks.
        evidence = client.get(f"/api/tasks/{task_id}/evidence")
        assert evidence.status_code == 200
        ev_body = evidence.json()
        assert len(ev_body["claims"]) == 6
        for claim in ev_body["claims"]:
            assert claim["status"] == "verified"
            assert claim["display_status"] == "Verified"
            assert claim["source_url"] == PAGE_1
            assert claim["quote"] and claim["evidence_text"] == claim["quote"]
            assert claim["retrieved_at"]
            assert claim["extraction_method"] == "llm_extraction"
            assert claim["confidence"] is not None
            assert claim["uncertainty"] == "low"
            assert claim["checks"]["evidence_verbatim"]["passed"] is True
            assert claim["checks"]["url_valid"]["passed"] is True
        assert ev_body["sources"][0]["url"] == PAGE_1
        assert ev_body["pages"][0]["url"] == PAGE_1
        assert ev_body["verification_summary"]["claims"]["verified"] == 6
        assert TEST_API_KEY not in json.dumps(body) and TEST_API_KEY not in json.dumps(ev_body)


def test_workflow_conflicting_evidence_across_sources(tmp_path: Path) -> None:
    text_1 = "Widget Pro costs 10 USD at Fixture Shop."
    text_2 = "Widget Pro costs 12 USD at Fixture Shop."
    stub = NimStub()
    stub.set("schema", PRICE_SCHEMA)
    stub.set(
        "sites",
        {
            "sites": [
                {"url": PAGE_1, "reason": "Shop page one"},
                {"url": PAGE_2, "reason": "Shop page two"},
            ]
        },
    )

    def extract(messages: list[dict[str, str]]) -> str:
        url = page_url_of(messages)
        if url == PAGE_1:
            price, quote = 10, text_1
        else:
            price, quote = 12, text_2
        return json.dumps(
            {
                "records": [
                    {
                        "values": {"title": "Widget Pro", "price": price},
                        "evidence": [{"field": "price", "quote": quote, "confidence": 0.9}],
                    }
                ]
            }
        )

    stub.set("extract", extract)
    browser = FakeBrowser(
        {
            PAGE_1: {"title": "Shop one", "text": text_1},
            PAGE_2: {"title": "Shop two", "text": text_2},
        }
    )
    with api_app(tmp_path, stub=stub, browser=browser) as (client, _stub, _browser, _app):
        task_id = start_task(client, "Compare Widget Pro prices")
        task = wait_for(client, task_id, {"completed", "failed"})
        assert task["status"] == "failed"
        assert task["result"]["verified_count"] == 0
        claims = task["result"]["claims"]
        price_claims = [c for c in claims if c["field"] == "price"]
        assert len(price_claims) == 2
        assert all(c["status"] == "conflicting_evidence" for c in price_claims)
        assert all(c["display_status"] == "Conflicting Evidence" for c in price_claims)
        # title was extracted without an evidence quote -> Unverified, never counted as finding.
        title_claims = [c for c in claims if c["field"] == "title"]
        assert title_claims and all(c["status"] == "unverified" for c in title_claims)
        assert task["result"]["conflicts"][0]["field"] == "price"
        assert set(task["result"]["conflicts"][0]["values"]) == {"10", "12"}
        records = task["result"]["records"]
        assert len(records) == 2 and all(r["status"] == "conflicting_evidence" for r in records)
        # No conflicting finding is promoted into the verified findings section.
        verified_section = task["result"]["report_markdown"].split("## Verified findings", 1)[1]
        assert "### 1." not in verified_section
        evidence = client.get(f"/api/tasks/{task_id}/evidence").json()
        assert evidence["conflicts"][0]["field"] == "price"
        assert {c["source_url"] for c in evidence["claims"]} == {PAGE_1, PAGE_2}
        results = client.get(f"/api/tasks/{task_id}/results").json()
        assert results["records"][0]["status"] == "conflicting_evidence"


def test_workflow_schema_generation_failure_reports_extraction_failed_not_crash(
    tmp_path: Path,
) -> None:
    stub = NimStub()
    stub.set("schema", ["not json", "still not json"])
    with api_app(tmp_path, stub=stub) as (client, _stub, _browser, _app):
        task_id = start_task(client, "Find book offers")
        task = wait_for(client, task_id, {"completed", "failed"})
        assert task["status"] == "failed"
        assert task["error"]
        result = task["result"]
        assert result["verified_count"] == 0
        assert result["schema"] is None
        assert result["claims"][0]["status"] == "extraction_failed"
        assert result["claims"][0]["display_status"] == "Extraction Failed"
        assert result["records"][0]["status"] == "extraction_failed"
        assert result["verification_summary"]["extraction_failures"] == 1
        types = [e["type"] for e in client.get(f"/api/tasks/{task_id}/events").json()["events"]]
        assert "schema.failed" in types and "extraction.failed" in types
        evidence = client.get(f"/api/tasks/{task_id}/evidence").json()
        assert evidence["claims"][0]["status"] == "extraction_failed"
        results = client.get(f"/api/tasks/{task_id}/results").json()
        assert results["schema"] is None and results["records"][0]["status"] == "extraction_failed"


def test_workflow_schema_validation_failure_is_honest_extraction_failed(tmp_path: Path) -> None:
    stub = NimStub()
    stub.set("schema", PRICE_SCHEMA)
    stub.set(
        "extract",
        {
            "records": [
                {
                    "values": {"title": "Widget Pro", "price": "not a number"},
                    "evidence": [
                        {
                            "field": "price",
                            "quote": "Widget Pro costs 10 USD at Fixture Shop.",
                            "confidence": 0.9,
                        }
                    ],
                }
            ]
        },
    )
    with api_app(tmp_path, stub=stub) as (client, _stub, _browser, _app):
        task_id = start_task(client, "Find widget prices")
        task = wait_for(client, task_id, {"completed", "failed"})
        assert task["status"] == "failed"
        result = task["result"]
        assert result["verified_count"] == 0
        assert result["claims"][0]["status"] == "extraction_failed"
        assert result["records"][0]["status"] == "extraction_failed"
        assert "failed schema validation" in (result["records"][0]["extraction_error"] or "")
        types = [e["type"] for e in client.get(f"/api/tasks/{task_id}/events").json()["events"]]
        assert "extraction.failed" in types


def test_workflow_unavailable_source_is_tracked_in_evidence_and_results(tmp_path: Path) -> None:
    stub = NimStub()
    stub.set("schema", PRICE_SCHEMA)
    stub.set(
        "sites",
        {
            "sites": [
                {"url": PAGE_1, "reason": "Working shop page"},
                {"url": PAGE_2, "reason": "Unreachable shop page"},
            ]
        },
    )
    stub.set(
        "extract",
        {
            "records": [
                {
                    "values": {"title": "Widget Pro", "price": 10},
                    "evidence": [
                        {
                            "field": "title",
                            "quote": "Widget Pro costs 10 USD at Fixture Shop.",
                            "confidence": 0.9,
                        },
                        {
                            "field": "price",
                            "quote": "Widget Pro costs 10 USD at Fixture Shop.",
                            "confidence": 0.9,
                        },
                    ],
                }
            ]
        },
    )
    browser = FakeBrowser(
        {PAGE_1: {"title": "Shop one", "text": "Widget Pro costs 10 USD at Fixture Shop."}}
    )
    with api_app(tmp_path, stub=stub, browser=browser) as (client, _stub, _browser, _app):
        task_id = start_task(client, "Find widget prices")
        task = wait_for(client, task_id, {"completed", "failed"})
        assert task["status"] == "completed", task
        result = task["result"]
        assert result["verified_count"] == 2
        assert result["verification_summary"]["unavailable_sources"] == 1
        assert {s["url"]: s["status"] for s in result["sources"]} == {
            PAGE_1: "loaded",
            PAGE_2: "failed",
        }
        unavailable_claims = [c for c in result["claims"] if c["status"] == "source_unavailable"]
        assert len(unavailable_claims) == 1
        assert unavailable_claims[0]["source_url"] == PAGE_2
        assert unavailable_claims[0]["display_status"] == "Source Unavailable"
        assert unavailable_claims[0]["reason"].startswith("Source Unavailable:")
        evidence = client.get(f"/api/tasks/{task_id}/evidence").json()
        assert evidence["unavailable_sources"][0]["url"] == PAGE_2
        statuses = {c["source_url"]: c["status"] for c in evidence["claims"]}
        assert statuses[PAGE_1] == "verified"
        assert statuses[PAGE_2] == "source_unavailable"


def test_results_and_evidence_endpoints_return_404_for_missing_task(tmp_path: Path) -> None:
    with api_app(tmp_path) as (client, *_):
        missing = "00000000-0000-0000-0000-000000000000"
        for path in (f"/api/tasks/{missing}/results", f"/api/tasks/{missing}/evidence"):
            response = client.get(path)
            assert response.status_code == 404
            assert response.json()["error"]["code"] == "task_not_found"
