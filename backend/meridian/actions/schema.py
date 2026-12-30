"""Strict schemas for browser interaction actions.

Every action coming from the API or the agent passes through these schemas before the
policy gate and before any engine call. Unknown fields, oversized values, control
characters and unsupported keys are rejected with a validation error.
"""

from __future__ import annotations

import re
from typing import Annotated, Any, Literal, Union

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, field_validator, model_validator

MAX_SELECTOR_CHARS = 400
MAX_TEXT_CHARS = 10_000
MAX_FIELD_TEXT_CHARS = 4_000
MAX_FORM_FIELDS = 50

ACTION_NAMES = (
    "click",
    "type",
    "scroll",
    "wait_for",
    "select",
    "press_key",
    "fill_form",
    "submit_form",
    "paginate",
)
SUPPORTED_ACTIONS: frozenset[str] = frozenset(ACTION_NAMES)
ActionName = Literal[
    "click", "type", "scroll", "wait_for", "select", "press_key", "fill_form", "submit_form", "paginate"
]

NAMED_KEYS = frozenset(
    {
        "Enter",
        "Tab",
        "Escape",
        "Backspace",
        "Delete",
        "Space",
        "ArrowUp",
        "ArrowDown",
        "ArrowLeft",
        "ArrowRight",
        "Home",
        "End",
        "PageUp",
        "PageDown",
    }
)
_HOST_RE = re.compile(r"^[a-z0-9]([a-z0-9\-\.]{0,251}[a-z0-9])?$")


def _validate_selector(value: str) -> str:
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in value):
        raise ValueError("selector contains control characters")
    selector = value.strip()
    if not selector:
        raise ValueError("selector must not be empty")
    if len(selector) > MAX_SELECTOR_CHARS:
        raise ValueError(f"selector exceeds {MAX_SELECTOR_CHARS} characters")
    if "javascript:" in selector.lower():
        raise ValueError("selector must not contain a javascript: scheme")
    return selector


def _validate_key(value: str) -> str:
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in value):
        raise ValueError("unsupported key; use a named key or a single printable ASCII character")
    key = value.strip()
    if key in NAMED_KEYS:
        return key
    if len(key) == 1 and 32 <= ord(key) <= 126:
        return key
    raise ValueError("unsupported key; use a named key or a single printable ASCII character")


class ActionModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ClickAction(ActionModel):
    action: Literal["click"]
    selector: str

    _sel = field_validator("selector")(_validate_selector)


class TypeAction(ActionModel):
    action: Literal["type"]
    selector: str
    text: str = Field(default="", max_length=MAX_TEXT_CHARS)
    clear: bool = True

    _sel = field_validator("selector")(_validate_selector)


class ScrollAction(ActionModel):
    action: Literal["scroll"]
    direction: Literal["up", "down", "top", "bottom"] = "down"
    amount: int = Field(default=600, ge=1, le=20_000)


class WaitForAction(ActionModel):
    action: Literal["wait_for"]
    selector: str
    state: Literal["visible", "attached", "hidden", "detached"] = "visible"
    timeout_ms: int = Field(default=5_000, ge=100, le=30_000)

    _sel = field_validator("selector")(_validate_selector)


class SelectAction(ActionModel):
    action: Literal["select"]
    selector: str
    value: str | None = Field(default=None, max_length=400)
    label: str | None = Field(default=None, max_length=400)
    index: int | None = Field(default=None, ge=0, le=10_000)

    _sel = field_validator("selector")(_validate_selector)

    @model_validator(mode="after")
    def _exactly_one_choice(self) -> "SelectAction":
        choices = sum(x is not None for x in (self.value, self.label, self.index))
        if choices != 1:
            raise ValueError("select requires exactly one of value, label or index")
        return self


class PressKeyAction(ActionModel):
    action: Literal["press_key"]
    key: str
    selector: str | None = None

    _key = field_validator("key")(_validate_key)

    @field_validator("selector")
    @classmethod
    def _selector(cls, value: str | None) -> str | None:
        return None if value is None else _validate_selector(value)


class FormFieldModel(ActionModel):
    selector: str
    text: str = Field(default="", max_length=MAX_FIELD_TEXT_CHARS)

    _sel = field_validator("selector")(_validate_selector)


class FillFormAction(ActionModel):
    action: Literal["fill_form"]
    fields: list[FormFieldModel] = Field(min_length=1, max_length=MAX_FORM_FIELDS)


class SubmitFormAction(ActionModel):
    action: Literal["submit_form"]
    selector: str
    fields: list[FormFieldModel] | None = Field(default=None, min_length=1, max_length=MAX_FORM_FIELDS)

    _sel = field_validator("selector")(_validate_selector)


class PaginateAction(ActionModel):
    action: Literal["paginate"]
    selector: str | None = None

    @field_validator("selector")
    @classmethod
    def _selector(cls, value: str | None) -> str | None:
        return None if value is None else _validate_selector(value)


ActionRequest = Annotated[
    Union[
        ClickAction,
        TypeAction,
        ScrollAction,
        WaitForAction,
        SelectAction,
        PressKeyAction,
        FillFormAction,
        SubmitFormAction,
        PaginateAction,
    ],
    Field(discriminator="action"),
]

_ACTION_ADAPTER: TypeAdapter[Any] = TypeAdapter(ActionRequest)


def parse_action(raw: Any) -> Any:
    """Validate a raw action dict and return the typed action model."""
    if not isinstance(raw, dict):
        raise ValueError("action must be a JSON object")
    return _ACTION_ADAPTER.validate_python(raw)


def action_to_engine_dict(action: BaseModel) -> dict[str, Any]:
    """Serialise a validated action for the Rust engine (omits unset optional fields)."""
    return action.model_dump(exclude_none=True)


class InteractionConfig(BaseModel):
    """Optional per-task browser interaction policy overrides (stored in task.config_json)."""

    model_config = ConfigDict(extra="forbid")

    allowed_actions: list[ActionName] | None = None
    allowed_hosts: list[str] | None = None

    @field_validator("allowed_actions")
    @classmethod
    def _unique_actions(cls, value: list[str] | None) -> list[str] | None:
        if value is None:
            return None
        if len(value) > len(ACTION_NAMES):
            raise ValueError("too many allowed_actions entries")
        seen: list[str] = []
        for item in value:
            if item not in seen:
                seen.append(item)
        return seen

    @field_validator("allowed_hosts")
    @classmethod
    def _hosts(cls, value: list[str] | None) -> list[str] | None:
        if value is None:
            return None
        if len(value) > 100:
            raise ValueError("too many allowed_hosts entries")
        hosts: list[str] = []
        for raw in value:
            host = raw.strip().lower().rstrip(".")
            if not host or len(host) > 253 or not _HOST_RE.match(host):
                raise ValueError(f"invalid allowed_hosts entry: {raw!r}")
            if host not in hosts:
                hosts.append(host)
        return hosts
