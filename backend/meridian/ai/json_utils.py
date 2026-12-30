"""Robust JSON extraction/repair for LLM output and strict Pydantic validation."""

from __future__ import annotations

import json
import re
from typing import TypeVar

from pydantic import BaseModel, ValidationError

T = TypeVar("T", bound=BaseModel)


class JsonExtractionError(ValueError):
    """The LLM output did not contain parseable JSON."""


class LLMResponseFormatError(ValueError):
    """The LLM returned JSON that is missing fields or has the wrong shape."""


_FENCE_RE = re.compile(r"```(?:json|JSON)?\s*(.*?)```", re.DOTALL)
_TRAILING_COMMA_RE = re.compile(r",\s*([}\]])")


def _strip_fences(text: str) -> str:
    fenced = _FENCE_RE.search(text)
    if fenced:
        return fenced.group(1).strip()
    return text.strip()


def _balanced_slice(text: str) -> str | None:
    """Return the first balanced {...} or [...] block, respecting JSON strings."""
    start = None
    opener = closer = ""
    for i, ch in enumerate(text):
        if ch in "{[":
            start = i
            opener = ch
            closer = "}" if ch == "{" else "]"
            break
    if start is None:
        return None
    depth = 0
    in_string = False
    escape = False
    for i in range(start, len(text)):
        ch = text[i]
        if in_string:
            if escape:
                escape = False
            elif ch == "\\":
                escape = True
            elif ch == '"':
                in_string = False
            continue
        if ch == '"':
            in_string = True
        elif ch == opener:
            depth += 1
        elif ch == closer:
            depth -= 1
            if depth == 0:
                return text[start : i + 1]
    return None


def _repair(candidate: str) -> str:
    repaired = candidate.replace("\u201c", '"').replace("\u201d", '"')
    repaired = repaired.replace("\u2018", "'").replace("\u2019", "'")
    repaired = repaired.replace("\ufeff", "")
    # Remove trailing commas before a closing brace/bracket (outside strings is not
    # tracked here; the regex only matches commas directly followed by whitespace+closer,
    # which is invalid JSON in any case).
    repaired = _TRAILING_COMMA_RE.sub(r"\1", repaired)
    return repaired


def extract_json(text: str) -> object:
    """Extract a JSON value from raw LLM text; repairs fences/trailing commas/quotes."""
    if not isinstance(text, str) or not text.strip():
        raise JsonExtractionError("LLM output was empty")
    cleaned = _strip_fences(text)
    candidates = [cleaned]
    sliced = _balanced_slice(cleaned)
    if sliced and sliced != cleaned:
        candidates.append(sliced)
    for candidate in candidates:
        for attempt in (candidate, _repair(candidate)):
            try:
                return json.loads(attempt)
            except (ValueError, TypeError):
                continue
    raise JsonExtractionError("LLM output did not contain valid JSON")


def parse_model(text: str, model_cls: type[T]) -> T:
    """Extract JSON from LLM text and validate it strictly with a Pydantic model."""
    try:
        data = extract_json(text)
    except JsonExtractionError as exc:
        raise LLMResponseFormatError(str(exc)) from exc
    if not isinstance(data, dict):
        raise LLMResponseFormatError("expected a JSON object")
    try:
        return model_cls.model_validate(data)
    except ValidationError as exc:
        problems = "; ".join(
            f"{'.'.join(str(p) for p in err['loc']) or 'root'}: {err['msg']}" for err in exc.errors()[:5]
        )
        raise LLMResponseFormatError(f"invalid structured output: {problems}") from exc
