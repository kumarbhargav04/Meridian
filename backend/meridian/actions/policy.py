"""Deterministic action policy gate: allow-list, risk class, approval requirement.

Runs in Python *before* any engine call. The gate never uses the LLM: it is pure,
reproducible logic that can be unit-tested in isolation.

Risk classes:
- ``low``: read-only or navigation-only interactions (scroll, wait, click, type, select, ...).
- ``consequential``: actions that may submit data, send messages, delete, purchase, change
  account settings or otherwise cause irreversible effects. These always require explicit
  human approval before execution; a rejection prevents the engine call entirely.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

from pydantic import BaseModel

from meridian.actions.schema import InteractionConfig, action_to_engine_dict

# Keywords in a selector that indicate a state-changing / irreversible action.
_CONSEQUENTIAL_SELECTOR_RE = re.compile(
    r"(submit|send|delete|remove|destroy|buy|purchase|pay\b|checkout|order|confirm|publish|"
    r"post\b|apply|login|log-?in|sign-?in|sign-?up|signup|logout|password|account|settings|"
    r"save|reset|unsubscribe|transfer|withdraw|deactivate|close-?account)",
    re.IGNORECASE,
)
_SUBMIT_INPUT_RE = re.compile(r"\[\s*type\s*=\s*['\"]?submit['\"]?\s*\]", re.IGNORECASE)
# Word-bounded version used for inspecting the live target element's text/attributes.
_CONSEQUENTIAL_TARGET_RE = re.compile(
    r"\b(submit|send|delete|remove|destroy|buy|purchase|pay|checkout|order|confirm|publish|"
    r"post|apply|log\s?in|sign\s?in|sign\s?up|signup|log\s?out|logout|password|account|settings|"
    r"save|reset|unsubscribe|transfer|withdraw|deactivate|close[\s-]?account)\b",
    re.IGNORECASE,
)

# Marker embedded in the target inspection script so test doubles can recognise it.
TARGET_INSPECTION_MARKER = "__meridian_target_inspection__"
# Selector used for selector-less pagination; matches the Rust engine's auto-pagination rule.
AUTO_PAGINATION_SELECTOR = 'a[rel="next"]'

RISK_LOW = "low"
RISK_CONSEQUENTIAL = "consequential"


class PolicyDenied(Exception):
    """Action rejected by the policy gate before any engine call was made."""

    def __init__(self, code: str, message: str, *, status_code: int = 403) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code


@dataclass(frozen=True)
class PolicyDecision:
    action_name: str
    engine_action: dict[str, Any]
    risk_class: str
    requires_approval: bool
    reason: str


@dataclass(frozen=True)
class TaskPolicyConfig:
    allowed_actions: frozenset[str] | None = None
    allowed_hosts: tuple[str, ...] = ()


def policy_config_from_task(config: dict[str, Any] | None) -> TaskPolicyConfig:
    """Read and validate policy overrides from a task's stored config."""
    if not isinstance(config, dict):
        return TaskPolicyConfig()
    raw = {k: v for k, v in config.items() if k in ("allowed_actions", "allowed_hosts")}
    if not raw:
        return TaskPolicyConfig()
    parsed = InteractionConfig.model_validate(raw)
    allowed = frozenset(parsed.allowed_actions) if parsed.allowed_actions is not None else None
    return TaskPolicyConfig(allowed_actions=allowed, allowed_hosts=tuple(parsed.allowed_hosts or ()))


def _selector_tokens(action: BaseModel) -> list[str]:
    parts: list[str] = []
    selector = getattr(action, "selector", None)
    if isinstance(selector, str):
        parts.append(selector)
    fields = getattr(action, "fields", None)
    if isinstance(fields, list):
        for field in fields:
            parts.append(getattr(field, "selector", ""))
    return [p for p in parts if p]


def _is_sensitive_selector(selector: str) -> bool:
    return bool(_CONSEQUENTIAL_SELECTOR_RE.search(selector) or _SUBMIT_INPUT_RE.search(selector))


def build_target_inspection_script(selector: str) -> str:
    """Read-only DOM inspection of an action target (no clicks, no state changes)."""
    sel = json.dumps(selector)
    return (
        "(() => {\n"
        f"// {TARGET_INSPECTION_MARKER}\n"
        f"const sel = {sel};\n"
        "let el;\n"
        "try { el = document.querySelector(sel); } catch (e) { return {ok:false, error:'invalid_selector'}; }\n"
        "if (!el) return {ok:false, error:'element_not_found'};\n"
        "const tag = String(el.tagName || '').toLowerCase();\n"
        "const attrs = {};\n"
        "for (const a of ['id','name','type','value','aria-label','title','href','role','rel','onclick','formaction','data-action','class']) {\n"
        "  const v = el.getAttribute(a);\n"
        "  if (v !== null && v !== '') attrs[a] = String(v).slice(0, 200);\n"
        "}\n"
        "const form = el.form || el.closest('form');\n"
        "const type = String(attrs.type || '').toLowerCase();\n"
        "const insideForm = Boolean(form);\n"
        "const isSubmit = insideForm && (\n"
        "  (tag === 'button' && (type === '' || type === 'submit')) ||\n"
        "  (tag === 'input' && (type === 'submit' || type === 'image'))\n"
        ");\n"
        "return {\n"
        "  ok: true,\n"
        "  tag: tag,\n"
        "  type: type,\n"
        "  text: String(el.innerText || el.textContent || '').trim().slice(0, 200),\n"
        "  attrs: attrs,\n"
        "  inside_form: insideForm,\n"
        "  form_action: form ? String(form.getAttribute('action') || '').slice(0, 300) : '',\n"
        "  is_submit: isSubmit,\n"
        "};\n"
        "})()"
    )


def assess_target_risk(action_name: str, metadata: Any) -> tuple[str, str]:
    """Re-classify a click/paginate using read-only DOM metadata of the live target.

    The selector heuristic in :func:`classify_risk` cannot see what an opaque selector such as
    ``#btn-1`` actually points at. Before any action executes, the target is inspected and
    anything that looks like a submit/reset control, a state-changing handler/link or
    consequential text is escalated to ``consequential`` (requiring human approval).
    """
    if not isinstance(metadata, dict):
        return RISK_CONSEQUENTIAL, "target could not be inspected; approval required"
    if metadata.get("ok") is False:
        error = str(metadata.get("error") or "")
        if error in ("element_not_found", "invalid_selector"):
            # The engine will report the same honest failure without side effects.
            return RISK_LOW, "target element not present at inspection time"
        return RISK_CONSEQUENTIAL, "target could not be inspected; approval required"

    tag = str(metadata.get("tag") or "").lower()
    input_type = str(metadata.get("type") or "").lower()
    attrs = metadata.get("attrs") if isinstance(metadata.get("attrs"), dict) else {}
    if metadata.get("is_submit") is True:
        return (
            RISK_CONSEQUENTIAL,
            "target is a submit control inside a form",
        )
    if tag in ("button", "input") and input_type == "reset":
        return RISK_CONSEQUENTIAL, "target resets form data"
    href = str(attrs.get("href") or "").strip().lower()
    if href.startswith("javascript:"):
        return RISK_CONSEQUENTIAL, "target link uses a javascript: URL"

    parts = [
        str(metadata.get("text") or ""),
        str(metadata.get("form_action") or ""),
        " ".join(str(v) for v in attrs.values()),
    ]
    match = _CONSEQUENTIAL_TARGET_RE.search(" ".join(parts))
    if match:
        return (
            RISK_CONSEQUENTIAL,
            f"target content matches a consequential action ({match.group(0).strip().lower()})",
        )
    if action_name == "paginate":
        return RISK_LOW, "pagination navigation"
    return RISK_LOW, "ordinary click interaction"


def classify_risk(action: BaseModel) -> tuple[str, str]:
    """Return (risk_class, reason) for a validated action."""
    name = str(getattr(action, "action", ""))
    if name == "submit_form":
        return RISK_CONSEQUENTIAL, "submitting a form can send data or change state"
    if name == "click":
        selector = getattr(action, "selector", "")
        if _is_sensitive_selector(selector):
            return (
                RISK_CONSEQUENTIAL,
                "click target matches a consequential action (submit/send/delete/buy/account)",
            )
        return RISK_LOW, "ordinary click interaction"
    if name == "press_key":
        key = getattr(action, "key", "")
        if key in ("Enter", "Space"):
            return (
                RISK_CONSEQUENTIAL,
                "pressing Enter or Space can submit a form or activate the focused control",
            )
        return RISK_LOW, "keyboard navigation"
    if name == "paginate":
        selector = getattr(action, "selector", None)
        if isinstance(selector, str) and _is_sensitive_selector(selector):
            return (
                RISK_CONSEQUENTIAL,
                "explicit pagination selector matches a consequential action",
            )
        return RISK_LOW, "pagination navigation"
    if name in ("type", "fill_form", "select"):
        # Typing alone does not submit; submission is a separate consequential action.
        return RISK_LOW, "data entry without submission"
    if name in ("scroll", "wait_for"):
        return RISK_LOW, "read-only page interaction"
    return RISK_CONSEQUENTIAL, "unclassified action requires approval"


def host_allowed(url: str, allowed_hosts: tuple[str, ...]) -> bool:
    try:
        parts = urlsplit(url)
    except ValueError:
        return False
    if parts.scheme not in ("http", "https") or not parts.hostname:
        return False
    host = parts.hostname.lower().rstrip(".")
    for entry in allowed_hosts:
        entry = entry.lower().rstrip(".")
        if host == entry:
            return True
        if entry.startswith(".") and host.endswith(entry):
            return True
    return False


def evaluate_policy(
    action: BaseModel,
    *,
    current_url: str | None,
    config: TaskPolicyConfig | None = None,
) -> PolicyDecision:
    """Allow-list + risk classification. Raises `PolicyDenied` when the action is not allowed."""
    policy = config or TaskPolicyConfig()
    name = str(getattr(action, "action", ""))
    if policy.allowed_actions is not None and name not in policy.allowed_actions:
        raise PolicyDenied(
            "action_not_allowed",
            f"action '{name}' is not in the task's allowed_actions list",
        )
    if policy.allowed_hosts:
        if not current_url or not host_allowed(current_url, policy.allowed_hosts):
            raise PolicyDenied(
                "url_not_allowed",
                "current page host is not in the task's allowed_hosts list",
            )

    risk_class, reason = classify_risk(action)
    requires_approval = risk_class == RISK_CONSEQUENTIAL
    return PolicyDecision(
        action_name=name,
        engine_action=action_to_engine_dict(action),
        risk_class=risk_class,
        requires_approval=requires_approval,
        reason=reason,
    )
