"""Materialise an LLM-generated TaskSchemaOut into Pydantic + JSON Schema models."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictFloat, StrictInt, StrictStr, create_model

from meridian.extraction.models import FIELD_TYPES, TaskSchemaOut

_PYTHON_TYPES: dict[str, Any] = {
    "string": StrictStr,
    "url": StrictStr,
    "date": StrictStr,
    "number": StrictInt | StrictFloat,
    "integer": StrictInt,
    "boolean": StrictBool,
    "list_string": list[StrictStr],
}


def record_model_for(schema: TaskSchemaOut, *, relaxed_required: bool = False) -> type[BaseModel]:
    """Build a dynamic Pydantic record model enforcing the generated schema strictly.

    `relaxed_required=True` keeps all type/extra checks but lets required fields be omitted, so
    extraction can retain present fields and report missing required fields honestly instead
    of discarding the whole record as Extraction Failed.
    """
    fields: dict[str, Any] = {}
    for spec in schema.fields:
        if spec.type not in FIELD_TYPES:  # pragma: no cover - Literal already enforces this
            raise ValueError(f"unsupported field type '{spec.type}'")
        py_type = _PYTHON_TYPES[spec.type]
        if spec.required and not relaxed_required:
            fields[spec.name] = (py_type, Field(..., description=spec.description))
        else:
            fields[spec.name] = (py_type | None, Field(default=None, description=spec.description))
    model_name = "".join(part.capitalize() for part in schema.name.split("_")) + "Record"
    return create_model(
        model_name,
        __config__=ConfigDict(extra="forbid"),
        **fields,
    )


def build_record_model(schema: TaskSchemaOut) -> type[BaseModel]:
    return record_model_for(schema)


def build_schema_payload(schema: TaskSchemaOut, *, generated_at: str | None = None) -> dict[str, Any]:
    """Persistable representation: generated task schema + Pydantic JSON Schema."""
    model = record_model_for(schema)
    return {
        "task_schema": schema.model_dump(),
        "json_schema": model.model_json_schema(),
        "generator": "llm",
        "generated_at": generated_at
        or datetime.now(timezone.utc).isoformat(),
    }


def schema_from_payload(payload: dict[str, Any] | None) -> TaskSchemaOut | None:
    """Parse a persisted schema payload back into a validated TaskSchemaOut."""
    if not payload:
        return None
    raw = payload.get("task_schema", payload)
    try:
        return TaskSchemaOut.model_validate(raw)
    except Exception:  # noqa: BLE001 - corrupt persisted schema -> treat as missing
        return None
