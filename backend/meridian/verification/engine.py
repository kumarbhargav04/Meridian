"""Deterministic evidence & verification engine.

This module is pure Python (no LLM). An LLM's generated claim, confidence score or wording is
NEVER sufficient to yield `verified`; verification requires deterministic checks against the
pages actually fetched by the task:

1. Source URL validation (syntax + public-host policy unless fixture mode).
2. Source availability tracking (loaded / source unavailable / blocked / failed).
3. Evidence-to-claim association (field must exist in the generated task schema).
4. Verbatim quote check against the fetched page text (normalised whitespace/case).
5. Schema/value validation + extraction quality checks (empty values, bad URL values,
   quote length, meaningful characters, confidence range).
6. Freshness check on the retrieval timestamp and a confidence quality gate (low confidence
   may only downgrade Verified to Partially Verified, never upgrade).
7. Duplicate detection and cross-source comparison.
8. Contradiction detection across sources for the same entity + field.
9. Missing required-field detection and record-level aggregation.

States (exactly as specified):
    verified               → Verified
    partially_verified     → Partially Verified
    conflicting_evidence   → Conflicting Evidence
    unverified             → Unverified
    source_unavailable     → Source Unavailable
    extraction_failed      → Extraction Failed
"""

from __future__ import annotations

import hashlib
import json
import re
from collections import defaultdict
from datetime import datetime, timezone
from typing import Any
from urllib.parse import urlsplit

from meridian.ai.schemas import validate_public_url, validate_syntax_url
from meridian.extraction.models import FieldSpec, TaskSchemaOut
from meridian.extraction.text import collapse_ws, normalize_quote

MIN_QUOTE_CHARS = 12
MAX_QUOTE_CHARS = 2000

VERIFICATION_STATUSES = (
    "verified",
    "partially_verified",
    "conflicting_evidence",
    "unverified",
    "source_unavailable",
    "extraction_failed",
)

STATUS_LABELS = {
    "verified": "Verified",
    "partially_verified": "Partially Verified",
    "conflicting_evidence": "Conflicting Evidence",
    "unverified": "Unverified",
    "source_unavailable": "Source Unavailable",
    "extraction_failed": "Extraction Failed",
}

# Status severity used when aggregating multiple claims into one field/record status.
_SEVERITY = {
    "verified": 0,
    "partially_verified": 1,
    "unverified": 2,
    "source_unavailable": 3,
    "extraction_failed": 4,
    "conflicting_evidence": 5,
}


def _short_hash(*parts: Any) -> str:
    raw = "|".join(str(p) for p in parts)
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:12]


def format_value(value: Any) -> str:
    if value is None:
        return "—"
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, str):
        return collapse_ws(value)
    if isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, list):
        return ", ".join(format_value(v) for v in value)
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


_ENTITY_SUFFIX_RE = re.compile(
    r"\s+(?:incorporated|inc|limited|ltd|llc|llp|corporation|corp|company|co|pvt|plc)$"
)
_ENTITY_PUNCT_RE = re.compile(r"[-_/.,:;()\[\]&]+")


def normalize_entity(value: Any) -> str:
    """Normalised identifier value used to group records across sources.

    Collapses case/whitespace/punctuation separators and strips common trailing corporate
    suffixes (only when a non-empty base name remains) so e.g. ``"MacBook Pro 14"`` and
    ``"MacBook-Pro-14"`` or ``"Acme, Inc."`` and ``"Acme"`` match for cross-source checks.
    """
    if value is None:
        return ""
    if isinstance(value, list):
        return "|".join(sorted(normalize_entity(v) for v in value))
    if isinstance(value, bool):
        return "true" if value else "false"
    raw = str(value).casefold()
    raw = _ENTITY_PUNCT_RE.sub(" ", raw)
    raw = collapse_ws(raw)
    if raw:
        stripped = _ENTITY_SUFFIX_RE.sub("", raw).strip()
        if stripped:
            raw = stripped
    return raw


def normalize_value(value: Any) -> str:
    """Normalised claim value for duplicate/convergence/contradiction comparison."""
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return f"{float(value):.10g}"
    if isinstance(value, str):
        return collapse_ws(value).casefold()
    if isinstance(value, list):
        return json.dumps(
            sorted(collapse_ws(str(v)).casefold() for v in value), ensure_ascii=False
        )
    return json.dumps(value, ensure_ascii=False, sort_keys=True).casefold()


def _check(passed: bool, detail: str) -> dict[str, Any]:
    return {"passed": bool(passed), "detail": detail}


def _value_for_field_error(
    value: Any, spec: FieldSpec, *, allow_private_urls: bool = False
) -> str | None:
    """Extra value-quality validation beyond the Pydantic record model."""
    if value is None:
        return "value is missing"
    if spec.type == "list_string":
        if not isinstance(value, list) or not value:
            return "expected a non-empty list of strings"
        if any(not isinstance(v, str) or not collapse_ws(v) for v in value):
            return "list contains an empty or non-string item"
        return None
    if spec.type in ("string", "url", "date"):
        if not isinstance(value, str):
            return "expected a string value"
        if not collapse_ws(value):
            return "value is empty"
        if spec.type == "url":
            try:
                if allow_private_urls:
                    validate_syntax_url(value)
                else:
                    validate_public_url(value)
            except ValueError as exc:
                return f"extracted URL value is invalid: {exc}"
        if spec.type == "date":
            if not _valid_iso_date(value):
                return "extracted date value is not a valid ISO date (YYYY[-MM[-DD]])"
        return None
    if spec.type == "integer":
        if not isinstance(value, int) or isinstance(value, bool):
            return "expected an integer value"
        return None
    if spec.type == "number":
        if not isinstance(value, (int, float)) or isinstance(value, bool):
            return "expected a numeric value"
        return None
    if spec.type == "boolean":
        if not isinstance(value, bool):
            return "expected a boolean value"
        return None
    return None


def _valid_iso_date(value: str) -> bool:
    raw = value.strip()
    if not re.match(r"^\d{4}(-\d{2}(-\d{2})?)?$", raw):
        return False
    for fmt in ("%Y-%m-%d", "%Y-%m", "%Y"):
        try:
            datetime.strptime(raw, fmt)
            return True
        except ValueError:
            continue
    return False


def _parse_iso(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    raw = value.strip()
    try:
        if raw.endswith("Z"):
            raw = raw[:-1] + "+00:00"
        parsed = datetime.fromisoformat(raw)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _effective_status(status: str) -> str:
    return status if status in STATUS_LABELS else "unverified"


def verify_extraction(
    *,
    claims: list[dict[str, Any]],
    records: list[dict[str, Any]],
    schema: TaskSchemaOut | None,
    pages: list[dict[str, Any]],
    max_age_days: int = 30,
    min_confidence: float = 0.5,
    allow_private_urls: bool = False,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Run every deterministic verification check and return enriched claims + records."""
    now = now or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    field_map = schema.field_map() if schema is not None else {}

    # ---------------------------------------------------------------- page lookup + availability
    page_by_url: dict[str, dict[str, Any]] = {}
    for page in pages:
        for key in (page.get("url"), page.get("final_url")):
            if key:
                page_by_url[str(key)] = page

    page_normalized: dict[str, str] = {}
    for page in pages:
        if page.get("status") == "loaded" and page.get("text"):
            norm = normalize_quote(str(page["text"]))
            for key in (page.get("url"), page.get("final_url")):
                if key:
                    page_normalized[str(key)] = norm

    unavailable_sources: list[dict[str, Any]] = []
    for page in pages:
        if page.get("status") == "loaded" and page.get("text"):
            continue
        unavailable_sources.append(
            {
                "url": page.get("url"),
                "final_url": page.get("final_url"),
                "title": page.get("title") or "",
                "status": page.get("status"),
                "error": page.get("error"),
                "adapter": page.get("adapter"),
                "source": page.get("source"),
            }
        )

    # ---------------------------------------------------------------- claim evaluation
    evaluated: list[dict[str, Any]] = []
    fail_counts: dict[str, int] = {s: 0 for s in VERIFICATION_STATUSES}

    for raw in claims:
        claim = dict(raw)
        cid = str(claim.get("id") or f"claim_{_short_hash(claim.get('source_url'), claim.get('field'), claim.get('quote'), claim.get('record_id'))}")
        claim["id"] = cid
        source_url = str(claim.get("source_url") or "")
        field = claim.get("field")
        field = str(field) if field is not None else ""
        value = claim.get("value")
        quote = str(claim.get("quote") or "")
        quote_norm = normalize_quote(quote)
        confidence = claim.get("confidence")
        method = str(claim.get("method") or "llm_extraction")
        retrieved_at = claim.get("retrieved_at")
        extraction_status = str(claim.get("extraction_status") or "ok")
        synthetic_field = field.startswith("__")

        checks: dict[str, dict[str, Any]] = {}

        # 1. Source URL validation.
        url_ok = False
        url_error = ""
        try:
            url_ok = bool(source_url)
            if url_ok:
                if allow_private_urls:
                    validate_syntax_url(source_url)
                else:
                    validate_public_url(source_url)
        except ValueError as exc:
            url_ok = False
            url_error = str(exc)
        checks["url_valid"] = _check(
            url_ok, "source URL is a valid http(s) URL" if url_ok else f"invalid source URL: {url_error or 'missing'}"
        )

        # 2. Source availability tracking.
        page = page_by_url.get(source_url)
        page_status = str(page.get("status")) if page is not None else "not_fetched"
        normalized_text = page_normalized.get(source_url)
        source_available = page is not None and page_status == "loaded" and bool(normalized_text)
        if page is None:
            availability_detail = "source page was not fetched by this task"
        elif source_available:
            availability_detail = "source page was fetched and its text is available"
        else:
            availability_detail = (
                f"source unavailable ({page_status}): {page.get('error') or 'no readable text'}"
            )
        checks["source_available"] = _check(source_available, availability_detail)

        # 3. Schema field association.
        spec = field_map.get(field)
        field_ok = spec is not None or synthetic_field
        checks["field_in_schema"] = _check(
            field_ok,
            f"field '{field}' is part of the generated task schema"
            if field_ok
            else f"field '{field or '(missing)'}' is not in the generated task schema",
        )

        # 4. Evidence quote present / quality / verbatim association.
        quote_min_ok = len(quote_norm) >= MIN_QUOTE_CHARS and len(quote) <= MAX_QUOTE_CHARS
        meaningful = bool(re.search(r"[a-zA-Z0-9]", quote_norm))
        evidence_present = bool(quote_norm)
        if not synthetic_field and method not in ("missing_field_check", "source_availability_check"):
            checks["evidence_present"] = _check(
                evidence_present,
                "supporting evidence quote is present"
                if evidence_present
                else "no supporting evidence quote was provided",
            )
            checks["evidence_quality"] = _check(
                quote_min_ok and meaningful,
                "quote length and content are meaningful"
                if quote_min_ok and meaningful
                else "quote is too short to be meaningful evidence"
                if len(quote_norm) < MIN_QUOTE_CHARS
                else "quote fails extraction quality checks",
            )
        else:
            checks["evidence_present"] = _check(False, "no supporting evidence quote (synthetic check)")
            checks["evidence_quality"] = _check(False, "not applicable")

        # 5. Value / schema quality.
        if schema is None:
            checks["value_quality"] = _check(False, "task extraction schema was not generated")
        elif extraction_status == "failed":
            checks["value_quality"] = _check(False, claim.get("extraction_error") or "extraction failed")
        elif spec is not None:
            value_error = _value_for_field_error(
                value, spec, allow_private_urls=allow_private_urls
            )
            checks["value_quality"] = _check(
                value_error is None,
                f"value matches schema type '{spec.type}'" if value_error is None else value_error,
            )
        else:
            checks["value_quality"] = _check(False, "value cannot be validated without a schema field")

        verbatim = False
        if source_available and quote_norm and not synthetic_field:
            verbatim = quote_norm in (normalized_text or "")
        if synthetic_field:
            checks["evidence_verbatim"] = _check(False, "not applicable for synthetic check")
        elif not evidence_present:
            checks["evidence_verbatim"] = _check(False, "no evidence quote to verify")
        elif not quote_min_ok:
            checks["evidence_verbatim"] = _check(False, "quote is too short to be meaningful evidence")
        elif not source_available:
            checks["evidence_verbatim"] = _check(False, "source page text is not available")
        else:
            checks["evidence_verbatim"] = _check(
                verbatim,
                "quote found verbatim in the fetched page text"
                if verbatim
                else "quote was not found verbatim in the fetched page text",
            )

        # 6. Freshness check.
        retrieved_dt = _parse_iso(retrieved_at)
        freshness_ok = False
        if retrieved_dt is None:
            freshness_detail = "retrieval timestamp is missing or invalid"
        else:
            age_days = (now - retrieved_dt).total_seconds() / 86400.0
            if age_days < -0.0035:  # more than ~5 minutes in the future
                freshness_ok = False
                freshness_detail = (
                    f"retrieval timestamp is in the future ({-age_days:.2f} days ahead)"
                )
            else:
                freshness_ok = age_days <= max_age_days
                freshness_detail = (
                    f"retrieved {age_days:.2f} days ago (within {max_age_days}-day freshness window)"
                    if freshness_ok
                    else f"retrieved {age_days:.2f} days ago (older than {max_age_days}-day freshness window)"
                )
        checks["freshness"] = _check(freshness_ok, freshness_detail)
        claim["freshness_age_days"] = (
            round((now - retrieved_dt).total_seconds() / 86400.0, 3) if retrieved_dt else None
        )

        # Confidence gate: recorded as uncertainty information, never proof of truth.
        conf_ok = isinstance(confidence, (int, float)) and 0.0 <= float(confidence) <= 1.0
        confidence_ok = conf_ok and float(confidence) >= min_confidence
        if conf_ok:
            conf_detail = (
                f"confidence {float(confidence):.2f} >= {min_confidence:.2f}"
                if confidence_ok
                else f"confidence {float(confidence):.2f} is below {min_confidence:.2f} (uncertain)"
            )
        else:
            conf_detail = "confidence is missing or outside 0..1"
        checks["confidence"] = _check(confidence_ok, conf_detail)

        # ------------------------------------------------------------ status decision
        critical_ok = (
            url_ok
            and source_available
            and field_ok
            and evidence_present
            and bool(checks["evidence_quality"]["passed"])
            and verbatim
            and bool(checks["value_quality"]["passed"])
            and synthetic_field is False
        )
        basis_ok = critical_ok and extraction_status != "failed"

        if schema is None:
            status = "extraction_failed"
            reason = "Extraction Failed: task extraction schema was not generated"
        elif extraction_status == "failed" or claim.get("record_status") == "failed":
            status = "extraction_failed"
            reason = f"Extraction Failed: {claim.get('extraction_error') or 'record could not be extracted/validated'}"
        elif synthetic_field:
            status = "unverified"
            reason = "no verifiable claim"
        elif not url_ok:
            status = "unverified"
            reason = f"invalid source URL: {url_error or 'missing'}"
        elif page is None:
            status = "unverified"
            reason = "source page was not fetched by this task"
        elif not source_available:
            status = "source_unavailable"
            reason = f"Source Unavailable: {page.get('error') or f'source status is {page_status}'}"
        elif not field_ok:
            status = "unverified"
            reason = f"field '{field}' is not in the generated task schema"
        elif method == "missing_field_check":
            status = "unverified"
            reason = f"required field '{field}' is missing from the record"
        elif not evidence_present:
            status = "unverified"
            reason = "no supporting evidence quote was provided"
        elif len(quote_norm) < MIN_QUOTE_CHARS:
            status = "unverified"
            reason = "quote is too short to be meaningful evidence"
        elif not meaningful or len(quote) > MAX_QUOTE_CHARS:
            status = "unverified"
            reason = "quote fails extraction quality checks"
        elif not verbatim:
            status = "unverified"
            reason = "quote was not found verbatim in the fetched page text"
        elif not checks["value_quality"]["passed"]:
            status = "unverified"
            reason = f"extracted value fails schema/quality checks: {checks['value_quality']['detail']}"
        elif not freshness_ok or not confidence_ok:
            status = "partially_verified"
            reasons = []
            if not freshness_ok:
                reasons.append(f"freshness check failed: {freshness_detail}")
            if not confidence_ok:
                reasons.append(f"confidence quality gate failed: {conf_detail}")
            reason = (
                "evidence quote found verbatim, but " + "; ".join(reasons)
            )
        else:
            status = "verified"
            reason = "quote found verbatim in the fetched page text"

        claim["checks"] = checks
        claim["status"] = _effective_status(status)
        claim["display_status"] = STATUS_LABELS[claim["status"]]
        claim["reason"] = reason
        claim["verification_method"] = "deterministic_evidence_checks"
        claim["claim"] = str(
            claim.get("claim")
            or (format_value(value) if synthetic_field is False else "Source check")
        )
        claim["evidence_text"] = quote
        claim["quote"] = quote
        claim["extraction_method"] = method
        claim["method"] = method
        claim["retrieved_at"] = retrieved_at
        claim["source_url"] = source_url
        claim["field"] = field or None
        claim["value"] = value
        claim["confidence"] = confidence if conf_ok else None
        if conf_ok:
            c = float(confidence)
            claim["uncertainty"] = (
                "low" if c >= 0.8 else "medium" if c >= 0.5 else "high"
            )
        else:
            claim["uncertainty"] = "unknown"
        claim["_basis_ok"] = basis_ok
        claim["duplicate"] = False
        claim["duplicate_of"] = None
        claim["conflicts_with"] = []
        claim["corroboration_count"] = 1
        claim["corroborated"] = False
        claim["record_status"] = claim.get("record_status", "ok")
        evaluated.append(claim)

    # ---------------------------------------------------------------- duplicates & cross-source
    by_signature: dict[tuple[str, str, str, str, str], str] = {}
    duplicates: list[dict[str, Any]] = []
    for claim in evaluated:
        signature = (
            str(claim.get("source_url") or ""),
            str(claim.get("entity") or ""),
            str(claim.get("field") or ""),
            normalize_value(claim.get("value")),
            normalize_quote(str(claim.get("quote") or "")),
        )
        first_id = by_signature.get(signature)
        if first_id is None:
            by_signature[signature] = claim["id"]
        else:
            claim["duplicate"] = True
            claim["duplicate_of"] = first_id
            claim["reason"] = f"{claim['reason']} (duplicate of {first_id})"
            duplicates.append(
                {
                    "id": claim["id"],
                    "claim_id": claim["id"],
                    "duplicate_of": first_id,
                    "entity": claim.get("entity") or "",
                    "source_url": claim["source_url"],
                    "field": claim.get("field"),
                }
            )

    # Cross-source groups by (normalized_entity, field) for claims with valid evidence basis.
    groups: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    group_labels: dict[tuple[str, str], str] = {}
    for claim in evaluated:
        raw_entity = str(claim.get("entity") or "")
        field = str(claim.get("field") or "")
        if claim["_basis_ok"] and raw_entity and field and not raw_entity.startswith("record:"):
            norm_entity = normalize_entity(raw_entity) or raw_entity.casefold()
            key = (norm_entity, field)
            groups[key].append(claim)
            group_labels.setdefault(key, raw_entity)

    conflicts: list[dict[str, Any]] = []
    for (norm_entity, field), group in groups.items():
        entity = group_labels.get((norm_entity, field), norm_entity)
        # Collapse exact duplicates (same source+value+quote) before comparison.
        unique = []
        seen_sig: set[tuple[str, str, str]] = set()
        for claim in group:
            sig = (
                str(claim.get("source_url")),
                normalize_value(claim.get("value")),
                normalize_quote(str(claim.get("quote") or "")),
            )
            if sig in seen_sig:
                continue
            seen_sig.add(sig)
            unique.append(claim)
        if not unique:
            continue
        # Cross-source corroboration count: distinct sources with the SAME normalised value.
        by_value: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for claim in unique:
            by_value[normalize_value(claim.get("value"))].append(claim)
        for value_norm, value_claims in by_value.items():
            sources = {str(c.get("source_url")) for c in value_claims}
            for claim in value_claims:
                claim["corroboration_count"] = len(sources)
                claim["corroborated"] = len(sources) > 1
                if len(sources) > 1:
                    claim["reason"] = (
                        f"{claim['reason']} (corroborated by {len(sources)} sources)"
                    )
        all_sources = {str(c.get("source_url")) for c in unique}
        if len(by_value) > 1:
            ids = [c["id"] for c in unique]
            detail = ", ".join(
                f"{format_value(vc[0].get('value'))} [{len({str(c.get('source_url')) for c in vc})} src]"
                for vc in by_value.values()
            )
            cross_source = len(all_sources) >= 2
            kind = "cross_source" if cross_source else "same_source"
            disagreement = (
                "sources disagree" if cross_source else "same source reports conflicting values"
            )
            detail = f"{disagreement}: {detail}"
            conflicts.append(
                {
                    "entity": entity,
                    "field": field,
                    "values": [format_value(vc[0].get("value")) for vc in by_value.values()],
                    "claim_ids": ids,
                    "detail": detail,
                    "kind": kind,
                    "source_count": len(all_sources),
                }
            )
            for claim in unique:
                claim["status"] = "conflicting_evidence"
                claim["display_status"] = STATUS_LABELS["conflicting_evidence"]
                claim["conflicts_with"] = [cid for cid in ids if cid != claim["id"]]
                claim["reason"] = (
                    f"Conflicting Evidence for '{field}' on '{entity}': {detail}"
                )
                claim["checks"]["cross_source_consistent"] = _check(
                    False, f"{detail} (field '{field}', entity '{entity}')"
                )
        else:
            for claim in unique:
                claim["checks"]["cross_source_consistent"] = _check(
                    True,
                    "no conflicting values found for this entity/field across sources",
                )

    # Ensure cross_source_consistent exists on every claim (outside groups).
    for claim in evaluated:
        claim["checks"].setdefault(
            "cross_source_consistent",
            _check(True, "no conflicting values found for this entity/field across sources"),
        )

    # Remove private helper key.
    for claim in evaluated:
        claim.pop("_basis_ok", None)

    # ---------------------------------------------------------------- source unavailable records
    existing_source_urls = {str(c.get("source_url")) for c in evaluated}
    synthetic_claims: list[dict[str, Any]] = []
    synthetic_records: list[dict[str, Any]] = []
    for item in unavailable_sources:
        url = str(item.get("url") or "")
        if not url or url in existing_source_urls:
            continue
        cid = f"claim_unavail_{_short_hash(url)}"
        item_status = item.get("status")
        reason = f"Source Unavailable: {item.get('error') or f'source status is {item_status}'}"
        retrieved_at = None
        for page in pages:
            if page.get("url") == url:
                retrieved_at = page.get("retrieved_at")
                break
        try:
            if allow_private_urls:
                validate_syntax_url(url)
            else:
                validate_public_url(url)
            synth_url_ok = True
            synth_url_detail = "source URL is a valid http(s) URL"
        except ValueError as exc:
            synth_url_ok = False
            synth_url_detail = f"invalid source URL: {exc}"
        synthetic_claims.append(
            {
                "id": cid,
                "claim": f"Source unavailable: {item.get('title') or url}",
                "field": None,
                "value": None,
                "entity": f"source:{url}",
                "quote": "",
                "evidence_text": "",
                "source_url": url,
                "source_title": item.get("title") or "",
                "source_adapter": item.get("adapter"),
                "retrieved_at": retrieved_at,
                "method": "source_availability_check",
                "extraction_method": "source_availability_check",
                "verification_method": "deterministic_evidence_checks",
                "confidence": None,
                "uncertainty": "unknown",
                "status": "source_unavailable",
                "display_status": STATUS_LABELS["source_unavailable"],
                "reason": reason,
                "checks": {
                    "url_valid": _check(synth_url_ok, synth_url_detail),
                    "source_available": _check(False, reason),
                    "evidence_present": _check(False, "source unavailable; no evidence"),
                    "evidence_verbatim": _check(False, "not applicable"),
                    "field_in_schema": _check(True, "not applicable"),
                    "value_quality": _check(False, "not applicable"),
                    "freshness": _check(False, "not applicable"),
                    "confidence": _check(False, "not applicable"),
                    "cross_source_consistent": _check(True, "not applicable"),
                },
                "duplicate": False,
                "duplicate_of": None,
                "conflicts_with": [],
                "corroboration_count": 0,
                "corroborated": False,
                "record_status": "failed",
            }
        )
        synthetic_records.append(
            {
                "id": f"record_unavail_{_short_hash(url)}",
                "source_url": url,
                "source_title": item.get("title") or "",
                "source_adapter": item.get("adapter"),
                "record_index": 0,
                "entity": f"source:{url}",
                "values": {},
                "field_statuses": {},
                "field_claims": {},
                "missing_fields": [],
                "claims": [cid],
                "status": "source_unavailable",
                "display_status": STATUS_LABELS["source_unavailable"],
                "reason": reason,
                "extraction_status": "source_unavailable",
                "extraction_error": item.get("error"),
                "retrieved_at": retrieved_at,
            }
        )
    evaluated.extend(synthetic_claims)
    evaluated_ids = {c["id"]: c for c in evaluated}

    # ---------------------------------------------------------------- record aggregation
    claims_by_record: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for claim in evaluated:
        rid = claim.get("record_id")
        if rid:
            claims_by_record[str(rid)].append(claim)

    def _aggregate_field_claims(field_claims: list[dict[str, Any]]) -> tuple[str, str]:
        if not field_claims:
            return "unverified", "no claim extracted for this field"
        worst = max(field_claims, key=lambda c: _SEVERITY.get(c["status"], 2))
        status = worst["status"]
        if status == "verified":
            return status, worst["reason"]
        reasons = [f"{STATUS_LABELS[c['status']]}: {c['reason']}" for c in field_claims if c["status"] != "verified"]
        if len(field_claims) > 1 and any(c["status"] == "verified" for c in field_claims):
            return "partially_verified", "some evidence verified; " + "; ".join(reasons)
        return status, "; ".join(dict.fromkeys(reasons)) or worst["reason"]

    output_records: list[dict[str, Any]] = []
    for raw in records:
        rid = str(raw.get("id") or f"record_{_short_hash(raw.get('source_url'), raw.get('record_index'))}")
        values = dict(raw.get("values") or {})
        field_claims_objs = claims_by_record.get(rid, [])
        claims_by_field: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for claim in field_claims_objs:
            if claim.get("field") is not None:
                claims_by_field[str(claim["field"])].append(claim)
        missing_fields: list[str] = []
        field_statuses: dict[str, str] = {}
        field_claims: dict[str, list[str]] = {}
        field_reasons: dict[str, str] = {}
        extraction_failed = (
            schema is None or str(raw.get("extraction_status") or "ok") == "failed"
        )
        if extraction_failed:
            for spec in (schema.fields if schema is not None else []):
                if spec.required and (
                    spec.name not in values
                    or values.get(spec.name) is None
                    or (isinstance(values.get(spec.name), str) and not collapse_ws(values[spec.name]))
                    or (isinstance(values.get(spec.name), list) and not values[spec.name])
                ):
                    missing_fields.append(spec.name)
            record_status = "extraction_failed"
            record_reason = f"Extraction Failed: {raw.get('extraction_error') or 'extraction did not succeed for this source'}"
        else:
            for spec in schema.fields:
                value = values.get(spec.name)
                absent = (
                    spec.name not in values
                    or value is None
                    or (isinstance(value, str) and not collapse_ws(value))
                    or (isinstance(value, list) and not value)
                )
                fcs = claims_by_field.get(spec.name, [])
                if absent:
                    if spec.required:
                        missing_fields.append(spec.name)
                        field_statuses[spec.name] = "unverified"
                        field_claims[spec.name] = [c["id"] for c in fcs]
                        field_reasons[spec.name] = f"required field '{spec.name}' is missing from the record"
                    continue
                field_claims[spec.name] = [c["id"] for c in fcs]
                if fcs:
                    f_status, f_reason = _aggregate_field_claims(fcs)
                else:
                    f_status, f_reason = "unverified", f"no evidence claim extracted for field '{spec.name}'"
                field_statuses[spec.name] = f_status
                field_reasons[spec.name] = f_reason
            present_statuses = [
                st for st in field_statuses.values() if st != "verified"
            ]
            if "conflicting_evidence" in field_statuses.values():
                record_status = "conflicting_evidence"
            elif "extraction_failed" in field_statuses.values():
                record_status = "extraction_failed"
            elif "source_unavailable" in field_statuses.values():
                record_status = "source_unavailable"
            elif missing_fields or "unverified" in present_statuses or "partially_verified" in present_statuses:
                # Some fields verified + missing/unverified/partial → Partially Verified;
                # nothing verified → Unverified.
                if any(st == "verified" for st in field_statuses.values()) or any(
                    c["status"] in ("verified", "partially_verified") for c in field_claims_objs
                ):
                    record_status = "partially_verified"
                else:
                    record_status = "unverified"
            elif field_statuses and all(st == "verified" for st in field_statuses.values()):
                record_status = "verified"
            elif not field_statuses:
                record_status = "unverified"
            else:
                record_status = "unverified"
            issues = []
            if missing_fields:
                issues.append("missing required fields: " + ", ".join(missing_fields))
            bad_fields = [
                f"{name}={STATUS_LABELS[st]}"
                for name, st in field_statuses.items()
                if st != "verified"
            ]
            if bad_fields:
                issues.append("; ".join(bad_fields))
            if issues:
                record_reason = "; ".join(issues)
            elif record_status == "verified":
                record_reason = "all required fields have verified verbatim evidence"
            else:
                record_reason = "no fields verified"
        output_records.append(
            {
                "id": rid,
                "source_url": raw.get("source_url"),
                "source_title": raw.get("source_title") or "",
                "source_adapter": raw.get("source_adapter"),
                "record_index": int(raw.get("record_index") or 0),
                "entity": raw.get("entity")
                or (
                    normalize_entity(values.get(schema.identifier))
                    if schema is not None
                    else ""
                ),
                "values": values,
                "field_statuses": field_statuses,
                "field_claims": field_claims,
                "field_reasons": field_reasons,
                "missing_fields": missing_fields,
                "claims": [c["id"] for c in field_claims_objs],
                "status": record_status,
                "display_status": STATUS_LABELS[record_status],
                "reason": record_reason,
                "extraction_status": raw.get("extraction_status") or "ok",
                "extraction_error": raw.get("extraction_error"),
                "retrieved_at": raw.get("retrieved_at"),
            }
        )
    output_records.extend(synthetic_records)

    # ---------------------------------------------------------------- summary
    unique_claims = [c for c in evaluated if not c["duplicate"]]
    claim_counts = {s: 0 for s in VERIFICATION_STATUSES}
    for claim in unique_claims:
        claim_counts[claim["status"]] += 1
    record_counts = {s: 0 for s in VERIFICATION_STATUSES}
    for record in output_records:
        record_counts[record["status"]] += 1
    unique_verified = sum(1 for c in unique_claims if c["status"] == "verified")
    summary = {
        "claims": claim_counts,
        "records": record_counts,
        "unique_claims": len(unique_claims),
        "verified_claims": unique_verified,
        "non_verified_claims": len(unique_claims) - unique_verified,
        "total_claims": len(evaluated),
        "total_records": len(output_records),
        "duplicates": len(duplicates),
        "conflicts": len(conflicts),
        "unavailable_sources": len(unavailable_sources),
        "extraction_failures": sum(
            1 for r in output_records if r["status"] == "extraction_failed"
        ),
    }
    return {
        "claims": evaluated,
        "records": output_records,
        "verification_summary": summary,
        "unavailable_sources": unavailable_sources,
        "duplicates": duplicates,
        "conflicts": conflicts,
        "verified_count": unique_verified,
        "unverified_count": len(unique_claims) - unique_verified,
    }
