"""Strict schemas for desktop automation requests."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

DESKTOP_ACTIONS = ("focus_window", "invoke", "set_text", "close_window")
CONSEQUENTIAL_ACTIONS = frozenset({"invoke", "set_text", "close_window"})
MAX_DESKTOP_TEXT_CHARS = 4000
MAX_SELECTOR_CHARS = 300


def _clean_optional_text(value: str | None, *, field: str, limit: int = MAX_SELECTOR_CHARS) -> str | None:
    if value is None:
        return None
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in value):
        raise ValueError(f"{field} contains control characters")
    cleaned = value.strip()
    if not cleaned:
        return None
    if len(cleaned) > limit:
        raise ValueError(f"{field} exceeds {limit} characters")
    return cleaned


class ElementSelector(BaseModel):
    """Identifies a desktop control by accessible properties (never screen coordinates)."""

    model_config = ConfigDict(extra="forbid")

    control_type: str | None = Field(default=None, max_length=80)
    name: str | None = Field(default=None, max_length=MAX_SELECTOR_CHARS)
    automation_id: str | None = Field(default=None, max_length=200)
    class_name: str | None = Field(default=None, max_length=200)
    index: int = Field(default=0, ge=0, le=100)

    @field_validator("control_type")
    @classmethod
    def _control_type(cls, value: str | None) -> str | None:
        return _clean_optional_text(value, field="control_type", limit=80)

    @field_validator("name")
    @classmethod
    def _name(cls, value: str | None) -> str | None:
        return _clean_optional_text(value, field="name")

    @field_validator("automation_id")
    @classmethod
    def _automation_id(cls, value: str | None) -> str | None:
        return _clean_optional_text(value, field="automation_id", limit=200)

    @field_validator("class_name")
    @classmethod
    def _class_name(cls, value: str | None) -> str | None:
        return _clean_optional_text(value, field="class_name", limit=200)

    @model_validator(mode="after")
    def _has_discriminator(self) -> "ElementSelector":
        if not any((self.control_type, self.name, self.automation_id, self.class_name)):
            raise ValueError(
                "selector requires at least one of control_type, name, automation_id or class_name"
            )
        return self


class DesktopActionRequest(BaseModel):
    """A request to inspect/dry-run or request approval for a desktop action."""

    model_config = ConfigDict(extra="forbid")

    action: Literal["focus_window", "invoke", "set_text", "close_window"]
    window_handle: int = Field(ge=1, le=9_223_372_036_854_775_807)
    target: ElementSelector | None = None
    text: str | None = Field(default=None, max_length=MAX_DESKTOP_TEXT_CHARS)

    @field_validator("text")
    @classmethod
    def _text(cls, value: str | None) -> str | None:
        if value is None:
            return None
        for ch in value:
            if ch in ("\n", "\r", "\t"):
                continue
            if ord(ch) < 32 or ord(ch) == 127:
                raise ValueError("text contains unsupported control characters")
        return value

    @model_validator(mode="after")
    def _action_fields(self) -> "DesktopActionRequest":
        if self.action in ("invoke", "set_text"):
            if self.target is None:
                raise ValueError(f"action '{self.action}' requires a target selector")
        elif self.target is not None:
            raise ValueError(f"action '{self.action}' targets a window and must not include a target selector")
        if self.action == "set_text":
            if self.text is None:
                raise ValueError("action 'set_text' requires text (use an empty string to clear)")
        elif self.text is not None:
            raise ValueError(f"action '{self.action}' must not include text")
        return self
