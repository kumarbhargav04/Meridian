"""Pure helpers turning validated LLM extraction output into raw records + claims.

Claims carry all Phase 6 required fields before verification: value, source URL, evidence
quote, retrieval timestamp, extraction method, confidence and (later) verification status.
Source URLs are always pinned to the page actually fetched by the task, never trusted from
the LLM output.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any

from pydantic import ValidationError

from meridian.extraction.models import ExtractedEvidence, ExtractionOut, TaskSchemaOut
from meridian.extraction.text import collapse_ws
from meridian.verification.engine import format_value, normalize_entity


def _hash(*parts: Any) -> str:
    raw = "|".join(str(p) for p in parts)
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:12]


def _is_absent(value: Any) -> bool:
    return (
        value is None
        or (isinstance(value, str) and not collapse_ws(value))
        or (isinstance(value, list) and not value)
    )


def _record_id(source_url: str, index: int, values: dict[str, Any] | None) -> str:
    encoded = json.dumps(values or {}, ensure_ascii=False, sort_keys=True)
    return f"record_{_hash(source_url, index, encoded)}"


def _claim_id(record_id: str, field: str, quote: str, method: str) -> str:
    return f"claim_{_hash(record_id, field, quote, method)}"


def failure_record_and_claim(
    *,
    source_url: str,
    source_title: str,
    source_adapter: str | None,
    retrieved_at: str | None,
    error: str,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Honest Extraction Failed placeholder for a page whose extraction did not succeed."""
    rid = f"record_fail_{_hash(source_url)}"
    cid = f"claim_fail_{_hash(source_url)}"
    record = {
        "id": rid,
        "source_url": source_url,
        "source_title": source_title,
        "source_adapter": source_adapter,
        "record_index": 0,
        "entity": f"record:{rid}",
        "values": {},
        "extraction_status": "failed",
        "extraction_error": error,
        "retrieved_at": retrieved_at,
    }
    claim = {
        "id": cid,
        "record_id": rid,
        "record_index": 0,
        "field": None,
        "value": None,
        "entity": f"record:{rid}",
        "claim": "Extraction Failed",
        "quote": "",
        "confidence": None,
        "source_url": source_url,
        "source_title": source_title,
        "source_adapter": source_adapter,
        "retrieved_at": retrieved_at,
        "method": "llm_extraction",
        "extraction_status": "failed",
        "record_status": "failed",
        "extraction_error": error,
    }
    return record, claim


def build_records_and_claims(
    *,
    out: ExtractionOut,
    schema: TaskSchemaOut,
    source_url: str,
    source_title: str,
    source_adapter: str | None,
    retrieved_at: str | None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[str]]:
    """Validate records against the dynamic schema and build claims with evidence metadata."""
    from meridian.extraction.schema import record_model_for

    model = record_model_for(schema)
    field_names = set(schema.field_names)
    records: list[dict[str, Any]] = []
    claims: list[dict[str, Any]] = []
    validation_errors: list[str] = []

    for index, item in enumerate(out.records):
        missing_required = [
            spec.name
            for spec in schema.fields
            if spec.required and _is_absent(item.values.get(spec.name))
        ]
        try:
            if missing_required:
                # Retain present fields when required fields are missing so verification can
                # report missing-field checks (Partially Verified / Unverified) instead of
                # discarding the whole record; wrong types / extra keys still fail below.
                relaxed = record_model_for(schema, relaxed_required=True)
                validated = relaxed.model_validate(item.values)
            else:
                validated = model.model_validate(item.values)
            values = validated.model_dump(exclude_unset=True)
        except ValidationError as exc:
            first = exc.errors()[0] if exc.errors() else {}
            loc = ".".join(str(p) for p in first.get("loc", []))
            message = f"record {index} failed schema validation: {loc or 'values'}: {first.get('msg', 'invalid')}"
            validation_errors.append(f"{source_url}: {message}")
            rec, clm = failure_record_and_claim(
                source_url=source_url,
                source_title=source_title,
                source_adapter=source_adapter,
                retrieved_at=retrieved_at,
                error=message,
            )
            # Keep distinct ids when more than one invalid record exists on one page.
            rec["record_index"] = index
            clm["record_index"] = index
            rec["id"] = _record_id(source_url, index, item.values)
            clm["id"] = f"claim_fail_{_hash(source_url, index)}"
            clm["record_id"] = rec["id"]
            clm["entity"] = f"record:{rec['id']}"
            records.append(rec)
            claims.append(clm)
            continue

        # Drop optional fields that are absent/None so the record only stores real values.
        values = {k: v for k, v in values.items() if not _is_absent(v) or not isinstance(v, (str, list))}
        values = {k: v for k, v in values.items() if v is not None}
        rid = _record_id(source_url, index, values)
        entity = normalize_entity(values.get(schema.identifier)) or f"record:{rid}"
        record = {
            "id": rid,
            "source_url": source_url,
            "source_title": source_title,
            "source_adapter": source_adapter,
            "record_index": index,
            "entity": entity,
            "values": values,
            "extraction_status": "ok",
            "extraction_error": None,
            "retrieved_at": retrieved_at,
        }
        records.append(record)

        evidenced_fields: set[str] = set()
        for evidence in item.evidence:
            field = evidence.field
            evidenced_fields.add(field)
            value = values.get(field)
            display = f"{field}: {format_value(value)}" if value is not None else f"{field}: (no value)"
            claims.append(
                {
                    "id": _claim_id(rid, field, evidence.quote, "llm_extraction"),
                    "record_id": rid,
                    "record_index": index,
                    "field": field,
                    "value": value,
                    "entity": entity,
                    "claim": display,
                    "quote": evidence.quote,
                    "confidence": evidence.confidence,
                    "source_url": source_url,
                    "source_title": source_title,
                    "source_adapter": source_adapter,
                    "retrieved_at": retrieved_at,
                    "method": "llm_extraction",
                    "extraction_status": "ok",
                    "record_status": "ok",
                }
            )

        # Values without any evidence quote are still surfaced (and stay Unverified).
        for field in schema.field_names:
            if field in values and field not in evidenced_fields:
                claims.append(
                    {
                        "id": _claim_id(rid, field, "", "value_without_evidence"),
                        "record_id": rid,
                        "record_index": index,
                        "field": field,
                        "value": values.get(field),
                        "entity": entity,
                        "claim": f"{field}: {format_value(values.get(field))}",
                        "quote": "",
                        "confidence": None,
                        "source_url": source_url,
                        "source_title": source_title,
                        "source_adapter": source_adapter,
                        "retrieved_at": retrieved_at,
                        "method": "value_without_evidence",
                        "extraction_status": "ok",
                        "record_status": "ok",
                    }
                )

        # Missing required fields are explicitly recorded as unverified missing-field checks.
        for spec in schema.fields:
            if spec.required and _is_absent(values.get(spec.name)):
                claims.append(
                    {
                        "id": _claim_id(rid, spec.name, "", "missing_field_check"),
                        "record_id": rid,
                        "record_index": index,
                        "field": spec.name,
                        "value": None,
                        "entity": entity,
                        "claim": f"{spec.name}: required value missing",
                        "quote": "",
                        "confidence": None,
                        "source_url": source_url,
                        "source_title": source_title,
                        "source_adapter": source_adapter,
                        "retrieved_at": retrieved_at,
                        "method": "missing_field_check",
                        "extraction_status": "ok",
                        "record_status": "ok",
                    }
                )

        # Evidence referencing fields that are not in the schema are kept so verification
        # can flag them as unassociated/invalid rather than silently dropping them.
        for evidence in item.evidence:
            if evidence.field not in field_names:
                claims.append(
                    {
                        "id": _claim_id(rid, evidence.field, evidence.quote, "llm_extraction"),
                        "record_id": rid,
                        "record_index": index,
                        "field": evidence.field,
                        "value": None,
                        "entity": entity,
                        "claim": f"{evidence.field}: (field not in schema)",
                        "quote": evidence.quote,
                        "confidence": evidence.confidence,
                        "source_url": source_url,
                        "source_title": source_title,
                        "source_adapter": source_adapter,
                        "retrieved_at": retrieved_at,
                        "method": "llm_extraction",
                        "extraction_status": "ok",
                        "record_status": "ok",
                    }
                )
    return records, claims, validation_errors
