"""Phase 6 unit tests: LLM-generated schemas + deterministic evidence verification engine.

No network, no LLM: these tests call the schema materialiser, extraction pipeline helpers and
the verification engine directly to prove every verification state and that an LLM assertion
or confidence score alone can never yield Verified.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

import pytest
from pydantic import ValidationError

from meridian.extraction.models import ExtractionOut, TaskSchemaOut
from meridian.extraction.pipeline import (
    build_records_and_claims,
    failure_record_and_claim,
)
from meridian.extraction.schema import (
    build_schema_payload,
    record_model_for,
    schema_from_payload,
)
from meridian.verification import (
    STATUS_LABELS,
    VERIFICATION_STATUSES,
    verify_extraction,
)

NOW = datetime(2027, 1, 1, 12, 0, tzinfo=timezone.utc)
URL_A = "https://example.com/a"
URL_B = "https://example.com/b"

SCHEMA = TaskSchemaOut.model_validate(
    {
        "name": "city_fact",
        "description": "Population and website facts about a city",
        "identifier_field": "city",
        "fields": [
            {"name": "city", "description": "City name", "type": "string", "required": True},
            {"name": "population", "description": "Resident count", "type": "integer", "required": True},
            {"name": "website", "description": "Official website URL", "type": "url", "required": False},
            {"name": "founded", "description": "Founding year", "type": "date", "required": False},
            {"name": "tags", "description": "Tag labels", "type": "list_string", "required": False},
        ],
    }
)


def make_page(
    url: str,
    text: str,
    *,
    status: str = "loaded",
    retrieved_at: str | None = None,
    error: str | None = None,
) -> dict[str, Any]:
    return {
        "url": url,
        "final_url": url,
        "title": f"Title {url}",
        "text": text,
        "text_length": len(text),
        "status": status,
        "error": error,
        "adapter": "general_web",
        "source": "web",
        "retrieved_at": retrieved_at or NOW.isoformat(),
    }


def extract_and_verify(
    *,
    schema: TaskSchemaOut,
    pages: list[dict[str, Any]],
    records: list[dict[str, Any]],
    source_url: str = URL_A,
    max_age_days: int = 30,
    min_confidence: float = 0.5,
    allow_private_urls: bool = False,
    now: datetime | None = None,
) -> dict[str, Any]:
    out = ExtractionOut.model_validate({"records": records})
    retrieved_at = next((p.get("retrieved_at") for p in pages if p["url"] == source_url), NOW.isoformat())
    raw_records, claims, errors = build_records_and_claims(
        out=out,
        schema=schema,
        source_url=source_url,
        source_title="Fixture Page",
        source_adapter="general_web",
        retrieved_at=retrieved_at,
    )
    assert errors == []
    return verify_extraction(
        claims=claims,
        records=raw_records,
        schema=schema,
        pages=pages,
        max_age_days=max_age_days,
        min_confidence=min_confidence,
        allow_private_urls=allow_private_urls,
        now=now or NOW,
    )


def record(values: dict[str, Any], evidence: list[dict[str, Any]]) -> dict[str, Any]:
    return {"values": values, "evidence": evidence}


def ev(field: str, quote: str, confidence: float = 0.9) -> dict[str, Any]:
    return {"field": field, "quote": quote, "confidence": confidence}


PAGE_TEXT = (
    "Fixture City is a city in Testland. Fixture City has a population of 42 residents. "
    "The official website is https://fixturecity.example and it was founded on 1990-05-01. "
    "Tags include coastal and historic."
)


# --------------------------------------------------------------------------- schema materialisation
def test_generated_schema_materialises_dynamic_pydantic_and_json_schema() -> None:
    model = record_model_for(SCHEMA)
    valid = model.model_validate(
        {
            "city": "Fixture City",
            "population": 42,
            "website": "https://fixturecity.example",
            "founded": "1990-05-01",
            "tags": ["coastal", "historic"],
        }
    )
    assert valid.city == "Fixture City" and valid.population == 42
    json_schema = model.model_json_schema()
    assert set(json_schema["required"]) == {"city", "population"}
    assert json_schema["additionalProperties"] is False
    # extra / wrong-typed values are rejected by the generated model
    with pytest.raises(ValidationError):
        model.model_validate({"city": "X", "population": 1, "unexpected": True})
    with pytest.raises(ValidationError):
        model.model_validate({"city": "X", "population": "many"})
    with pytest.raises(ValidationError):
        model.model_validate({"city": "X", "population": True})
    payload = build_schema_payload(SCHEMA, generated_at=NOW.isoformat())
    assert payload["generator"] == "llm"
    assert payload["task_schema"]["name"] == "city_fact"
    assert payload["json_schema"]["title"] == "CityFactRecord"
    roundtrip = schema_from_payload(payload)
    assert roundtrip is not None and roundtrip.field_names == SCHEMA.field_names
    assert schema_from_payload({"task_schema": {"bad": True}}) is None


def test_exact_verification_state_labels_are_stable() -> None:
    assert VERIFICATION_STATUSES == (
        "verified",
        "partially_verified",
        "conflicting_evidence",
        "unverified",
        "source_unavailable",
        "extraction_failed",
    )
    assert STATUS_LABELS == {
        "verified": "Verified",
        "partially_verified": "Partially Verified",
        "conflicting_evidence": "Conflicting Evidence",
        "unverified": "Unverified",
        "source_unavailable": "Source Unavailable",
        "extraction_failed": "Extraction Failed",
    }


# --------------------------------------------------------------------------- verified / evidence fields
def test_verified_requires_all_deterministic_checks_and_records_evidence_metadata() -> None:
    pages = [make_page(URL_A, PAGE_TEXT)]
    outcome = extract_and_verify(
        schema=SCHEMA,
        pages=pages,
        records=[
            record(
                {
                    "city": "Fixture City",
                    "population": 42,
                    "website": "https://fixturecity.example",
                    "founded": "1990-05-01",
                    "tags": ["coastal", "historic"],
                },
                [
                    ev("city", "Fixture City has a population of 42 residents."),
                    ev("population", "Fixture City has a population of 42 residents."),
                    ev("website", "The official website is https://fixturecity.example"),
                    ev("founded", "it was founded on 1990-05-01"),
                    ev("tags", "Tags include coastal and historic."),
                ],
            )
        ],
    )
    # Five verified field claims on one verified record.
    assert outcome["verified_count"] == 5
    assert outcome["unverified_count"] == 0
    assert outcome["records"][0]["status"] == "verified"
    assert outcome["records"][0]["display_status"] == "Verified"
    for claim in outcome["claims"]:
        assert claim["status"] == "verified"
        assert claim["display_status"] == "Verified"
        assert claim["checks"]["url_valid"]["passed"] is True
        assert claim["checks"]["source_available"]["passed"] is True
        assert claim["checks"]["field_in_schema"]["passed"] is True
        assert claim["checks"]["evidence_verbatim"]["passed"] is True
        assert claim["checks"]["value_quality"]["passed"] is True
        assert claim["checks"]["freshness"]["passed"] is True
        assert claim["checks"]["confidence"]["passed"] is True
        assert claim["checks"]["cross_source_consistent"]["passed"] is True
        # Phase 6 evidence fields all present
        assert claim["source_url"] == URL_A
        assert claim["quote"] == claim["evidence_text"] and claim["quote"]
        assert claim["retrieved_at"] == NOW.isoformat()
        assert claim["extraction_method"] == "llm_extraction"
        assert claim["method"] == "llm_extraction"
        assert claim["verification_method"] == "deterministic_evidence_checks"
        assert claim["confidence"] == 0.9
        assert claim["uncertainty"] == "low"
        assert claim["value"] is not None
        assert claim["status"] == "verified"


def test_missing_required_field_retains_present_fields_and_reports_missing_check() -> None:
    pages = [make_page(URL_A, PAGE_TEXT)]
    out = ExtractionOut.model_validate(
        {
            "records": [
                record(
                    {"city": "Fixture City"},
                    [ev("city", "Fixture City has a population of 42 residents.")],
                )
            ]
        }
    )
    raw_records, claims, errors = build_records_and_claims(
        out=out,
        schema=SCHEMA,
        source_url=URL_A,
        source_title="Fixture Page",
        source_adapter="general_web",
        retrieved_at=NOW.isoformat(),
    )
    assert errors == []
    outcome = verify_extraction(
        claims=claims, records=raw_records, schema=SCHEMA, pages=pages, now=NOW
    )
    rec = outcome["records"][0]
    assert rec["values"] == {"city": "Fixture City"}
    assert rec["missing_fields"] == ["population"]
    assert rec["status"] == "partially_verified"
    assert rec["field_statuses"]["city"] == "verified"
    assert rec["field_statuses"]["population"] == "unverified"
    by_field = {c["field"]: c for c in outcome["claims"]}
    assert by_field["city"]["status"] == "verified"
    assert by_field["population"]["status"] == "unverified"
    assert by_field["population"]["method"] == "missing_field_check"
    assert "missing" in by_field["population"]["reason"]
    assert outcome["verified_count"] == 1


def test_same_source_conflicting_values_are_distinguished_from_cross_source_conflict() -> None:
    text = (
        "Fixture City has a population of 42 residents. "
        "Another report says Fixture City has a population of 43 residents."
    )
    pages = [make_page(URL_A, text)]
    out_a = extract_and_verify(
        schema=SCHEMA,
        pages=pages,
        source_url=URL_A,
        records=[
            record(
                {"city": "Fixture City", "population": 42},
                [ev("population", "Fixture City has a population of 42 residents.")],
            )
        ],
    )
    out_b = extract_and_verify(
        schema=SCHEMA,
        pages=pages,
        source_url=URL_A,
        records=[
            record(
                {"city": "Fixture City", "population": 43},
                [ev("population", "Another report says Fixture City has a population of 43 residents.")],
            )
        ],
    )
    combined = verify_extraction(
        claims=out_a["claims"] + out_b["claims"],
        records=out_a["records"] + out_b["records"],
        schema=SCHEMA,
        pages=pages,
        now=NOW,
    )
    assert combined["verified_count"] == 0
    assert len(combined["conflicts"]) == 1
    conflict = combined["conflicts"][0]
    assert conflict["kind"] == "same_source"
    assert conflict["source_count"] == 1
    assert conflict["detail"]
    assert "same source reports conflicting values" in conflict["detail"]
    pop_claims = [c for c in combined["claims"] if c["field"] == "population"]
    assert len(pop_claims) == 2
    assert all(c["status"] == "conflicting_evidence" for c in pop_claims)
    assert all("same source reports conflicting values" in c["reason"] for c in pop_claims)
    assert all("sources disagree" not in c["reason"] for c in pop_claims)


def test_llm_assertion_and_confidence_alone_never_yield_verified() -> None:
    pages = [make_page(URL_A, PAGE_TEXT)]
    # High confidence (1.0) fabricated quote not present in the fetched page -> Unverified.
    outcome = extract_and_verify(
        schema=SCHEMA,
        pages=pages,
        records=[
            record(
                {"city": "Mars City", "population": 999},
                [ev("city", "Mars City has a population of 999 residents.", 1.0)],
            )
        ],
    )
    assert outcome["verified_count"] == 0
    assert outcome["claims"][0]["status"] == "unverified"
    assert outcome["claims"][0]["checks"]["evidence_verbatim"]["passed"] is False
    assert "not found verbatim" in outcome["claims"][0]["reason"]
    assert outcome["records"][0]["status"] == "unverified"

    # Claim with a true quote but no value evidence association is still not verified.
    outcome2 = extract_and_verify(
        schema=SCHEMA,
        pages=pages,
        records=[
            record(
                {"city": "Fixture City", "population": 42},
                [ev("city", "Fixture City has a population of 42 residents.", 1.0)],
            )
        ],
    )
    by_field = {c["field"]: c for c in outcome2["claims"]}
    assert by_field["city"]["status"] == "verified"
    assert by_field["population"]["status"] == "unverified"  # no evidence quote for population
    assert outcome2["records"][0]["status"] == "partially_verified"
    assert outcome2["verified_count"] == 1


# --------------------------------------------------------------------------- all other states
def test_partially_verified_on_stale_freshness_low_confidence_and_missing_fields() -> None:
    pages = [make_page(URL_A, PAGE_TEXT)]
    # Stale retrieval timestamp (> max_age_days) downgrades Verified -> Partially Verified.
    old_pages = [
        make_page(URL_A, PAGE_TEXT, retrieved_at=(NOW - timedelta(days=90)).isoformat())
    ]
    outcome = extract_and_verify(
        schema=SCHEMA,
        pages=old_pages,
        records=[
            record(
                {"city": "Fixture City", "population": 42},
                [
                    ev("city", "Fixture City has a population of 42 residents.", 0.9),
                    ev("population", "Fixture City has a population of 42 residents.", 0.9),
                ],
            )
        ],
        max_age_days=30,
    )
    assert outcome["claims"][0]["status"] == "partially_verified"
    assert outcome["claims"][0]["display_status"] == "Partially Verified"
    assert outcome["claims"][0]["checks"]["evidence_verbatim"]["passed"] is True
    assert outcome["claims"][0]["checks"]["freshness"]["passed"] is False
    assert outcome["records"][0]["status"] == "partially_verified"

    # Low LLM confidence only downgrades; it can never upgrade a bad quote.
    low_conf = extract_and_verify(
        schema=SCHEMA,
        pages=pages,
        records=[
            record(
                {"city": "Fixture City", "population": 42},
                [
                    ev("city", "Fixture City has a population of 42 residents.", 0.2),
                    ev("population", "Fixture City has a population of 42 residents.", 0.9),
                ],
            )
        ],
    )
    by_field = {c["field"]: c for c in low_conf["claims"]}
    assert by_field["city"]["status"] == "partially_verified"
    assert by_field["city"]["uncertainty"] == "high"
    assert by_field["city"]["checks"]["confidence"]["passed"] is False
    assert by_field["population"]["status"] == "verified"
    assert low_conf["verified_count"] == 1

    # Future retrieval timestamps fail the freshness check (with a small clock-skew allowance).
    future_pages = [
        make_page(URL_A, PAGE_TEXT, retrieved_at=(NOW + timedelta(days=2)).isoformat())
    ]
    future = extract_and_verify(
        schema=SCHEMA,
        pages=future_pages,
        records=[
            record(
                {"city": "Fixture City", "population": 42},
                [ev("population", "Fixture City has a population of 42 residents.")],
            )
        ],
    )
    future_claim = [c for c in future["claims"] if c["field"] == "population"][0]
    assert future_claim["status"] == "partially_verified"
    assert future_claim["checks"]["freshness"]["passed"] is False
    assert "future" in future_claim["checks"]["freshness"]["detail"]


def test_missing_required_field_marks_missing_fields_and_partially_verified_record() -> None:
    pages = [make_page(URL_A, PAGE_TEXT)]
    quote = "Fixture City has a population of 42 residents."
    # Direct engine input: a record that has a verified city claim but omits the required
    # population field (the generated Pydantic model normally rejects this earlier).
    claims = [
        {
            "id": "claim-city",
            "record_id": "rec-1",
            "record_index": 0,
            "field": "city",
            "value": "Fixture City",
            "entity": "fixture city",
            "claim": "city: Fixture City",
            "quote": quote,
            "confidence": 0.9,
            "source_url": URL_A,
            "retrieved_at": NOW.isoformat(),
            "method": "llm_extraction",
        }
    ]
    records = [
        {
            "id": "rec-1",
            "source_url": URL_A,
            "record_index": 0,
            "entity": "fixture city",
            "values": {"city": "Fixture City"},
            "extraction_status": "ok",
            "retrieved_at": NOW.isoformat(),
        }
    ]
    outcome = verify_extraction(
        claims=claims, records=records, schema=SCHEMA, pages=pages, now=NOW
    )
    rec_out = outcome["records"][0]
    assert rec_out["missing_fields"] == ["population"]
    assert rec_out["status"] == "partially_verified"
    assert rec_out["display_status"] == "Partially Verified"
    assert rec_out["field_statuses"]["city"] == "verified"
    assert rec_out["field_statuses"]["population"] == "unverified"
    assert outcome["claims"][0]["status"] == "verified"


def test_conflicting_evidence_across_sources_and_corroboration() -> None:
    pages = [
        make_page(URL_A, "Fixture City has a population of 42 residents."),
        make_page(URL_B, "Fixture City has a population of 99 residents."),
    ]
    out_a = extract_and_verify(
        schema=SCHEMA,
        pages=pages,
        source_url=URL_A,
        records=[
            record(
                {"city": "Fixture City", "population": 42},
                [ev("population", "Fixture City has a population of 42 residents.")],
            )
        ],
    )
    out_b = extract_and_verify(
        schema=SCHEMA,
        pages=pages,
        source_url=URL_B,
        records=[
            record(
                {"city": "Fixture City", "population": 99},
                [ev("population", "Fixture City has a population of 99 residents.")],
            )
        ],
    )
    combined = verify_extraction(
        claims=out_a["claims"] + out_b["claims"],
        records=out_a["records"] + out_b["records"],
        schema=SCHEMA,
        pages=pages,
        now=NOW,
    )
    assert combined["verified_count"] == 0
    assert combined["conflicts"] and len(combined["conflicts"]) == 1
    assert combined["conflicts"][0]["field"] == "population"
    assert set(combined["conflicts"][0]["values"]) == {"42", "99"}
    assert combined["conflicts"][0]["kind"] == "cross_source"
    assert combined["conflicts"][0]["source_count"] == 2
    assert combined["conflicts"][0]["detail"]
    pop_claims = [c for c in combined["claims"] if c["field"] == "population"]
    assert len(pop_claims) == 2
    assert all(c["status"] == "conflicting_evidence" for c in pop_claims)
    assert all(c["display_status"] == "Conflicting Evidence" for c in pop_claims)
    assert all(c["checks"]["cross_source_consistent"]["passed"] is False for c in pop_claims)
    assert all(c["conflicts_with"] for c in pop_claims)
    assert all(r["status"] == "conflicting_evidence" for r in combined["records"])


def test_cross_source_corroboration_counts_distinct_sources() -> None:
    text_a = "Fixture City is the verified fixture city."
    text_b = "Fixture City is the verified fixture city."
    pages = [make_page(URL_A, text_a), make_page(URL_B, text_b)]
    out_a = extract_and_verify(
        schema=SCHEMA,
        pages=pages,
        source_url=URL_A,
        records=[
            record(
                {"city": "Fixture City", "population": 42},
                [ev("city", "Fixture City is the verified fixture city.")],
            )
        ],
    )
    out_b = extract_and_verify(
        schema=SCHEMA,
        pages=pages,
        source_url=URL_B,
        records=[
            record(
                {"city": "Fixture City", "population": 42},
                [ev("city", "Fixture City is the verified fixture city.")],
            )
        ],
    )
    combined = verify_extraction(
        claims=out_a["claims"] + out_b["claims"],
        records=out_a["records"] + out_b["records"],
        schema=SCHEMA,
        pages=pages,
        now=NOW,
    )
    city_claims = [c for c in combined["claims"] if c["field"] == "city"]
    assert len(city_claims) == 2
    assert all(c["status"] == "verified" for c in city_claims)
    assert all(c["corroborated"] is True for c in city_claims)
    assert all(c["corroboration_count"] == 2 for c in city_claims)
    assert "corroborated by 2 sources" in city_claims[0]["reason"]


def test_duplicate_detection_marks_duplicate_and_counts_unique_claims() -> None:
    pages = [make_page(URL_A, PAGE_TEXT)]
    quote = "Fixture City has a population of 42 residents."
    rec = record(
        {"city": "Fixture City", "population": 42},
        [ev("city", quote), ev("population", quote)],
    )
    outcome = extract_and_verify(schema=SCHEMA, pages=pages, records=[rec, rec])
    city_claims = [c for c in outcome["claims"] if c["field"] == "city"]
    assert len(city_claims) == 2
    assert city_claims[0]["duplicate"] is False
    assert city_claims[1]["duplicate"] is True
    assert city_claims[1]["duplicate_of"] == city_claims[0]["id"]
    assert outcome["verification_summary"]["duplicates"] >= 1
    duplicate = outcome["duplicates"][0]
    assert duplicate["id"] == city_claims[1]["id"]
    assert duplicate["claim_id"] == city_claims[1]["id"]
    assert duplicate["entity"] == "fixture city"
    assert duplicate["field"] == "city"
    assert duplicate["source_url"] == URL_A
    # Verified count and summary counts count unique claims only (city + population)
    assert outcome["verified_count"] == 2
    assert outcome["verification_summary"]["claims"]["verified"] == 2
    assert outcome["verification_summary"]["total_claims"] == 4


def test_unverified_reasons_url_validation_association_and_quality() -> None:
    pages = [make_page(URL_A, PAGE_TEXT)]
    # Quote not found
    not_found = extract_and_verify(
        schema=SCHEMA,
        pages=pages,
        records=[
            record(
                {"city": "Fixture City", "population": 42},
                [ev("city", "This sentence is not on the page at all.")],
            )
        ],
    )
    assert not_found["claims"][0]["status"] == "unverified"

    # Quote too short (even though it appears verbatim)
    short = extract_and_verify(
        schema=SCHEMA,
        pages=pages,
        records=[
            record(
                {"city": "Fixture City", "population": 42},
                [ev("city", "city")],
            )
        ],
    )
    assert short["claims"][0]["status"] == "unverified"
    assert "too short" in short["claims"][0]["reason"]

    # Evidence pointing to a field not in the generated schema -> Unverified association
    unknown_field = extract_and_verify(
        schema=SCHEMA,
        pages=pages,
        records=[
            record(
                {"city": "Fixture City", "population": 42},
                [ev("secret_field", "Fixture City has a population of 42 residents.")],
            )
        ],
    )
    unknown_claims = [c for c in unknown_field["claims"] if c["field"] == "secret_field"]
    assert unknown_claims and unknown_claims[0]["status"] == "unverified"
    assert unknown_claims[0]["checks"]["field_in_schema"]["passed"] is False

    # Invalid URL value type (url field gets non-URL string) -> Unverified
    bad_url = extract_and_verify(
        schema=SCHEMA,
        pages=pages,
        records=[
            record(
                {
                    "city": "Fixture City",
                    "population": 42,
                    "website": "not-a-url",
                },
                [ev("website", "The official website is https://fixturecity.example")],
            )
        ],
    )
    web_claim = [c for c in bad_url["claims"] if c["field"] == "website"][0]
    assert web_claim["status"] == "unverified"
    assert web_claim["checks"]["value_quality"]["passed"] is False

    # Invalid date value -> Unverified
    bad_date = extract_and_verify(
        schema=SCHEMA,
        pages=pages,
        records=[
            record(
                {"city": "Fixture City", "population": 42, "founded": "last spring"},
                [ev("founded", "it was founded on 1990-05-01")],
            )
        ],
    )
    date_claim = [c for c in bad_date["claims"] if c["field"] == "founded"][0]
    assert date_claim["status"] == "unverified"
    assert "date" in date_claim["checks"]["value_quality"]["detail"]

    # Calendar-invalid ISO-shaped date is rejected too.
    bad_calendar_date = extract_and_verify(
        schema=SCHEMA,
        pages=pages,
        records=[
            record(
                {"city": "Fixture City", "population": 42, "founded": "2024-99-99"},
                [ev("founded", "it was founded on 1990-05-01")],
            )
        ],
    )
    calendar_claim = [c for c in bad_calendar_date["claims"] if c["field"] == "founded"][0]
    assert calendar_claim["status"] == "unverified"
    assert calendar_claim["checks"]["value_quality"]["passed"] is False

    # Claim whose source page was never fetched -> Unverified
    unfetched = verify_extraction(
        claims=[
            {
                "id": "claim-unfetched",
                "field": "city",
                "value": "Fixture City",
                "claim": "city: Fixture City",
                "quote": "Fixture City has a population of 42 residents.",
                "confidence": 0.9,
                "source_url": "https://never-fetched.example/page",
                "retrieved_at": NOW.isoformat(),
                "method": "llm_extraction",
            }
        ],
        records=[],
        schema=SCHEMA,
        pages=pages,
        now=NOW,
    )
    assert unfetched["claims"][0]["status"] == "unverified"
    assert "not fetched" in unfetched["claims"][0]["reason"]
    assert unfetched["claims"][0]["checks"]["url_valid"]["passed"] is True
    assert unfetched["claims"][0]["checks"]["source_available"]["passed"] is False


def test_url_validation_blocks_private_hosts_unless_fixture_mode_enabled() -> None:
    private_url = "http://127.0.0.1:8123/page"
    pages = [make_page(private_url, PAGE_TEXT)]
    result = extract_and_verify(
        schema=SCHEMA,
        pages=pages,
        source_url=private_url,
        records=[
            record(
                {"city": "Fixture City", "population": 42},
                [ev("city", "Fixture City has a population of 42 residents.")],
            )
        ],
        allow_private_urls=False,
    )
    assert result["claims"][0]["status"] == "unverified"
    assert result["claims"][0]["checks"]["url_valid"]["passed"] is False
    assert "invalid source URL" in result["claims"][0]["reason"]

    allowed = extract_and_verify(
        schema=SCHEMA,
        pages=pages,
        source_url=private_url,
        records=[
            record(
                {"city": "Fixture City", "population": 42},
                [ev("city", "Fixture City has a population of 42 residents.")],
            )
        ],
        allow_private_urls=True,
    )
    assert allowed["claims"][0]["status"] == "verified"

    invalid = extract_and_verify(
        schema=SCHEMA,
        pages=pages,
        source_url="not a url",
        records=[
            record(
                {"city": "Fixture City", "population": 42},
                [ev("city", "Fixture City has a population of 42 residents.")],
            )
        ],
    )
    assert invalid["claims"][0]["status"] == "unverified"


def test_source_unavailable_tracking_creates_honest_synthetic_claim_and_record() -> None:
    URL_C = "https://example.com/c"
    pages = [
        make_page(URL_A, PAGE_TEXT),
        make_page(URL_B, "", status="source_unavailable", error="HTTP 403 blocked"),
        make_page(URL_C, "", status="blocked", error="challenge detected"),
    ]
    # A claim pinned to an unavailable source becomes Source Unavailable.
    unavailable_claim = verify_extraction(
        claims=[
            {
                "id": "claim-unavail",
                "field": "city",
                "value": "Fixture City",
                "claim": "city: Fixture City",
                "quote": "Fixture City has a population of 42 residents.",
                "confidence": 0.9,
                "source_url": URL_B,
                "retrieved_at": NOW.isoformat(),
                "method": "llm_extraction",
            }
        ],
        records=[],
        schema=SCHEMA,
        pages=pages,
        now=NOW,
    )
    assert unavailable_claim["claims"][0]["status"] == "source_unavailable"
    assert unavailable_claim["claims"][0]["display_status"] == "Source Unavailable"
    assert {u["url"] for u in unavailable_claim["unavailable_sources"]} == {URL_B, URL_C}
    assert unavailable_claim["verification_summary"]["unavailable_sources"] == 2
    # The existing claim for URL_B is not duplicated; synthetic claims/records are added for
    # the unclaimed unavailable source URL_C.
    assert len([c for c in unavailable_claim["claims"] if c["source_url"] == URL_B]) == 1
    synth = [c for c in unavailable_claim["claims"] if c["source_url"] == URL_C]
    assert len(synth) == 1 and synth[0]["status"] == "source_unavailable"
    synth_records = [r for r in unavailable_claim["records"] if r["source_url"] == URL_C]
    assert len(synth_records) == 1 and synth_records[0]["status"] == "source_unavailable"

    blocked_pages = [make_page(URL_B, "", status="blocked", error="BLOCKED challenge page")]
    blocked = verify_extraction(
        claims=[],
        records=[],
        schema=SCHEMA,
        pages=blocked_pages,
        now=NOW,
    )
    assert blocked["claims"][0]["status"] == "source_unavailable"
    assert blocked["records"][0]["status"] == "source_unavailable"
    assert blocked["claims"][0]["display_status"] == "Source Unavailable"


def test_extraction_failed_for_schema_validation_failure_llm_failure_and_missing_schema() -> None:
    pages = [make_page(URL_A, PAGE_TEXT)]
    # Dynamic schema rejects a wrong-typed value -> Extraction Failed placeholder.
    failed_out = ExtractionOut.model_validate(
        {
            "records": [
                record(
                    {"city": "Fixture City", "population": "many"},
                    [ev("city", "Fixture City has a population of 42 residents.")],
                )
            ]
        }
    )
    raw_records, claims, errors = build_records_and_claims(
        out=failed_out,
        schema=SCHEMA,
        source_url=URL_A,
        source_title="Fixture",
        source_adapter="general_web",
        retrieved_at=NOW.isoformat(),
    )
    assert errors and "failed schema validation" in errors[0]
    outcome = verify_extraction(
        claims=claims, records=raw_records, schema=SCHEMA, pages=pages, now=NOW
    )
    assert outcome["claims"][0]["status"] == "extraction_failed"
    assert outcome["claims"][0]["display_status"] == "Extraction Failed"
    assert outcome["records"][0]["status"] == "extraction_failed"
    assert outcome["verification_summary"]["extraction_failures"] == 1

    # LLM failure placeholder also yields Extraction Failed, never Verified.
    rec_fail, claim_fail = failure_record_and_claim(
        source_url=URL_A,
        source_title="Fixture",
        source_adapter="general_web",
        retrieved_at=NOW.isoformat(),
        error="invalid_response: model returned invalid JSON",
    )
    llm_failed = verify_extraction(
        claims=[claim_fail], records=[rec_fail], schema=SCHEMA, pages=pages, now=NOW
    )
    assert llm_failed["claims"][0]["status"] == "extraction_failed"
    assert "invalid_response" in llm_failed["claims"][0]["reason"]

    # Schema generation failed (schema None): everything is Extraction Failed, never crashes.
    schema_missing = verify_extraction(
        claims=[claim_fail],
        records=[rec_fail],
        schema=None,
        pages=pages,
        now=NOW,
    )
    assert schema_missing["claims"][0]["status"] == "extraction_failed"
    assert schema_missing["records"][0]["status"] == "extraction_failed"
    assert schema_missing["verified_count"] == 0


def test_unavailable_page_with_no_claims_and_no_records_is_still_reported() -> None:
    outcome = verify_extraction(
        claims=[],
        records=[],
        schema=SCHEMA,
        pages=[make_page(URL_A, "", status="source_unavailable", error="HTTP 429 rate limited")],
        now=NOW,
    )
    assert outcome["unavailable_sources"][0]["error"] == "HTTP 429 rate limited"
    assert outcome["claims"][0]["status"] == "source_unavailable"
    assert outcome["records"][0]["status"] == "source_unavailable"
    assert outcome["verification_summary"]["claims"]["source_unavailable"] == 1


@pytest.mark.parametrize(
    "status,error",
    [("source_unavailable", "HTTP 403"), ("blocked", "challenge"), ("failed", "navigation failed")],
)
def test_unavailable_source_statuses_are_all_reported_as_source_unavailable(
    status: str, error: str
) -> None:
    outcome = verify_extraction(
        claims=[],
        records=[],
        schema=SCHEMA,
        pages=[make_page(URL_A, "", status=status, error=error)],
        now=NOW,
    )
    assert outcome["claims"][0]["status"] == "source_unavailable"
