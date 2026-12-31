"""Strict Pydantic models for the LLM-generated extraction schema and extraction output.

The extraction schema is generated per task by the LLM and validated here; nothing about a
specific task's fields is hardcoded. The generated schema is materialised into a dynamic
Pydantic model (and JSON Schema) by `meridian.extraction.schema`.
"""

from __future__ import annotations

import json
import re
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

FIELD_TYPES = ("string", "url", "number", "integer", "boolean", "list_string", "date")

# Names reserved for Meridian's own evidence/verification metadata. Allowing them as user
# schema fields would collide with the claim/evidence envelope or confuse provenance.
RESERVED_FIELD_NAMES = frozenset(
    {
        "source_url",
        "source",
        "evidence",
        "evidence_text",
        "quote",
        "retrieved_at",
        "method",
        "status",
        "verification_status",
        "confidence",
        "uncertainty",
        "claim",
        "value",
        "id",
        "record_index",
    }
)

# Names that collide with Pydantic BaseModel attributes/methods and would either raise during
# dynamic model creation or be silently consumed instead of validated as a data field.
PYDANTIC_RESERVED_NAMES = frozenset(
    {
        "model_config",
        "model_fields",
        "model_computed_fields",
        "model_extra",
        "model_dump",
        "model_dump_json",
        "model_validate",
        "model_validate_json",
        "model_copy",
        "model_rebuild",
        "model_post_init",
        "schema",
        "schema_json",
        "json",
        "dict",
        "copy",
        "validate",
        "construct",
        "fields",
        "parse_obj",
        "parse_raw",
        "parse_file",
        "from_orm",
        "update_forward_refs",
    }
)

_NAME_RE = re.compile(r"^[a-z][a-z0-9_]{0,39}$")


def _check_name(value: str, *, what: str) -> str:
    if not _NAME_RE.match(value):
        raise ValueError(
            f"{what} name must be snake_case starting with a lowercase letter (a-z0-9_, max 40)"
        )
    if value in RESERVED_FIELD_NAMES:
        raise ValueError(f"{what} name '{value}' is reserved for verification metadata")
    if value in PYDANTIC_RESERVED_NAMES or value.startswith("model_"):
        raise ValueError(f"{what} name '{value}' is reserved by the record model")
    return value


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class FieldSpec(StrictModel):
    name: str = Field(min_length=1, max_length=40)
    description: str = Field(min_length=3, max_length=200)
    type: Literal["string", "url", "number", "integer", "boolean", "list_string", "date"] = "string"
    required: bool = True

    @field_validator("name")
    @classmethod
    def _check_field_name(cls, value: str) -> str:
        return _check_name(value, what="field")


class TaskSchemaOut(StrictModel):
    """LLM-generated task-specific extraction schema."""

    name: str = Field(min_length=2, max_length=40)
    description: str = Field(min_length=3, max_length=300)
    fields: list[FieldSpec] = Field(min_length=1, max_length=12)
    identifier_field: str | None = None

    @field_validator("name")
    @classmethod
    def _check_schema_name(cls, value: str) -> str:
        # Reuse the identifier pattern but do not apply the reserved-field list to the schema name.
        if not _NAME_RE.match(value) or value in RESERVED_FIELD_NAMES:
            raise ValueError("schema name must be snake_case (a-z0-9_, max 40) and not reserved")
        return value

    @field_validator("identifier_field")
    @classmethod
    def _check_identifier_name(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return _check_name(value, what="identifier field")

    @model_validator(mode="after")
    def _validate_fields(self) -> "TaskSchemaOut":
        names = [f.name for f in self.fields]
        if len(set(names)) != len(names):
            raise ValueError("schema field names must be unique")
        if not any(f.required for f in self.fields):
            raise ValueError("schema must contain at least one required field")
        if self.identifier_field is None:
            # Default identifier: first required field (records are grouped by this value for
            # cross-source comparison / contradiction detection).
            object.__setattr__(self, "identifier_field", next(f.name for f in self.fields if f.required))
        elif self.identifier_field not in names:
            raise ValueError(f"identifier_field '{self.identifier_field}' is not one of the schema fields")
        return self

    @property
    def identifier(self) -> str:
        assert self.identifier_field is not None
        return self.identifier_field

    @property
    def field_names(self) -> list[str]:
        return [f.name for f in self.fields]

    def field_map(self) -> dict[str, FieldSpec]:
        return {f.name: f for f in self.fields}

    def instruction_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "description": self.description,
            "identifier_field": self.identifier,
            "fields": [
                {
                    "name": f.name,
                    "description": f.description,
                    "type": f.type,
                    "required": f.required,
                }
                for f in self.fields
            ],
        }


class ExtractedEvidence(StrictModel):
    """One LLM-proposed evidence quote for a schema field (confidence is NOT proof)."""

    field: str = Field(min_length=1, max_length=64)
    quote: str = Field(min_length=1, max_length=2000)
    confidence: float = Field(ge=0.0, le=1.0)


class ExtractedRecord(StrictModel):
    """A structured record: field values + supporting evidence quotes from one page."""

    values: dict[str, Any] = Field(min_length=1, max_length=20)
    evidence: list[ExtractedEvidence] = Field(default_factory=list, max_length=30)

    @field_validator("values")
    @classmethod
    def _values_json_safe(cls, value: dict[str, Any]) -> dict[str, Any]:
        for key in value:
            if not isinstance(key, str) or not key or len(key) > 64:
                raise ValueError("value keys must be non-empty strings up to 64 chars")
        try:
            encoded = json.dumps(value, ensure_ascii=False, allow_nan=False)
        except (TypeError, ValueError) as exc:
            raise ValueError("values must be JSON-serializable finite data") from exc
        if len(encoded) > 12000:
            raise ValueError("record values are too large")
        return value


class ExtractionOut(StrictModel):
    """Strict LLM output for one page: structured records following the task schema."""

    records: list[ExtractedRecord] = Field(default_factory=list, max_length=8)
