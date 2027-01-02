"""Desktop automation service: inspection, dry-run, approval gate, audit trail.

All non-read-only desktop actions are persisted as `pending_approval`; there is no
API path that executes a desktop action without an explicit approve decision. Approval
release re-verifies the stored window and control bindings so a changed desktop target
fails closed.
"""

from __future__ import annotations

import threading
from datetime import datetime, timezone
from typing import Any

from meridian.core.config import Settings
from meridian.core.logging import get_logger, log_extra
from meridian.db.audit import write_audit
from meridian.desktop import repository as repo
from meridian.desktop.errors import DesktopError
from meridian.desktop.schemas import CONSEQUENTIAL_ACTIONS, DesktopActionRequest

logger = get_logger("meridian.desktop.service")

MAX_INSPECT_DEPTH = 6

_SAFETY_REASONS = {
    "focus_window": "Bringing a window to the foreground changes desktop focus; explicit approval is required for every desktop action.",
    "invoke": "Invoking a control can change application state or submit data; explicit approval is required.",
    "set_text": "Typing text can modify application data; explicit approval is required.",
    "close_window": "Closing a window can discard unsaved work; explicit approval is required.",
}


def _iso_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _window_binding(window: dict[str, Any]) -> dict[str, Any]:
    return {
        "handle": window.get("handle"),
        "title": window.get("title"),
        "class_name": window.get("class_name"),
        "process_id": window.get("process_id"),
        "control_type": window.get("control_type"),
    }


class DesktopService:
    def __init__(self, settings: Settings, session_factory: Any, *, provider: Any | None = None) -> None:
        self.settings = settings
        self.session_factory = session_factory
        if provider is None:
            from meridian.desktop.provider import PywinautoUiaProvider

            provider = PywinautoUiaProvider(settings)
        self.provider = provider
        self._decision_lock = threading.Lock()

    # ------------------------------------------------------------------ capability / availability
    def capabilities(self) -> dict[str, Any]:
        caps = dict(self.provider.capabilities())
        caps["enabled"] = bool(self.settings.desktop_enabled)
        caps["available"] = bool(caps.get("available"))
        caps["usable"] = bool(caps["enabled"] and caps["available"])
        caps["max_windows"] = int(self.settings.desktop_max_windows)
        caps["max_elements"] = int(self.settings.desktop_max_elements)
        caps["max_depth"] = MAX_INSPECT_DEPTH
        return caps

    def _require_provider(self) -> None:
        if not self.settings.desktop_enabled:
            raise DesktopError("desktop_disabled", "Desktop automation is disabled in settings.", 503)
        probe = self.provider.probe()
        if not probe.get("available"):
            detail = str(probe.get("detail") or "Windows UI Automation is unavailable.")
            raise DesktopError("desktop_unavailable", detail, 503)

    def _audit(
        self,
        action: str,
        *,
        outcome: str = "success",
        resource: str | None = None,
        details: dict[str, Any] | None = None,
    ) -> None:
        try:
            with self.session_factory() as session:
                write_audit(
                    session,
                    actor="user",
                    action=action,
                    outcome=outcome,
                    resource=resource,
                    details=details or {},
                )
                session.commit()
        except Exception:  # noqa: BLE001 - audit failure must not crash the request path
            logger.exception("desktop_audit_failed")

    # ------------------------------------------------------------------ read-only operations
    def list_windows(self) -> list[dict[str, Any]]:
        self._require_provider()
        try:
            return self.provider.list_windows(limit=int(self.settings.desktop_max_windows))
        except DesktopError:
            raise
        except Exception as exc:  # noqa: BLE001
            logger.warning("desktop_list_windows_failed", extra=log_extra(error_type=type(exc).__name__))
            raise DesktopError("desktop_unavailable", "Desktop window enumeration failed.", 503) from exc

    def inspect_window(self, handle: int) -> dict[str, Any]:
        self._require_provider()
        try:
            result = self.provider.inspect_window(
                handle,
                max_depth=MAX_INSPECT_DEPTH,
                max_elements=int(self.settings.desktop_max_elements),
            )
        except DesktopError as exc:
            self._audit(
                "desktop.window.inspect",
                outcome="failure",
                resource=f"window:{handle}",
                details={"handle": handle, "error_code": exc.code},
            )
            raise
        self._audit(
            "desktop.window.inspect",
            resource=f"window:{handle}",
            details={
                "handle": handle,
                "element_count": result.get("element_count", 0),
                "truncated": bool(result.get("truncated")),
            },
        )
        return result

    # ------------------------------------------------------------------ dry run
    def _prepare(
        self, request: DesktopActionRequest
    ) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any] | None, dict[str, Any]]:
        action = request.action
        target_binding: dict[str, Any] | None = None
        element: dict[str, Any] | None = None
        match_count: int = 0
        checks: list[str] = []
        executable = True
        reason = "Dry run passed. Explicit human approval is required before execution."

        if action in ("focus_window", "close_window"):
            window = self.provider.get_window(request.window_handle)
            checks.append("target window exists")
        else:
            resolved = self.provider.resolve_target(
                request.window_handle,
                request.target,
                max_depth=MAX_INSPECT_DEPTH,
                max_elements=int(self.settings.desktop_max_elements),
            )
            window = resolved["window"]
            element = resolved["element"]
            match_count = int(resolved.get("match_count", 1))
            checks.extend(["target window exists", "target control matched"])
            if resolved.get("truncated"):
                checks.append("control tree truncated at configured limit")
            target_binding = {
                "path": element.get("path"),
                "fingerprint": dict(element.get("fingerprint") or {}),
            }
            if action == "invoke" and not element.get("supports", {}).get("invoke"):
                executable = False
                reason = "The selected control does not expose an Invoke automation pattern."
            elif action == "set_text" and not element.get("supports", {}).get("set_text"):
                executable = False
                reason = "set_text is only supported for Edit controls with a Value/Text pattern."
            else:
                checks.append(f"control supports {action}")

        risk_level = "consequential" if action in CONSEQUENTIAL_ACTIONS else "low"
        window_title = str(window.get("title") or "")[:120]
        if action == "focus_window":
            predicted = f"Bring window '{window_title}' to the foreground."
        elif action == "close_window":
            predicted = f"Request the window manager to close window '{window_title}'."
        elif action == "invoke":
            assert element is not None
            label = element.get("name") or element.get("automation_id") or element.get("path")
            predicted = (
                f"Invoke control '{label}' ({element.get('control_type') or 'control'}) "
                f"in window '{window_title}'."
            )
        else:
            assert element is not None
            label = element.get("name") or element.get("automation_id") or element.get("path")
            target_label = "password control" if element.get("is_password") else "control"
            predicted = (
                f"Set text ({len(request.text or '')} character(s)) in {target_label} "
                f"'{label}' ({element.get('control_type') or 'control'}) in window '{window_title}'."
            )

        preview: dict[str, Any] = {
            "dry_run": True,
            "action": action,
            "risk_level": risk_level,
            "approval_required": True,
            "executable": executable,
            "reason": reason,
            "safety_reason": _SAFETY_REASONS[action],
            "predicted_effect": predicted,
            "window": window,
            "target": element,
            "match_count": match_count,
            "checks": checks,
            "checked_at": _iso_now(),
        }
        if action == "set_text":
            preview["text_chars"] = len(request.text or "")
        stored_request = {
            "action": action,
            "window_handle": request.window_handle,
            "target": request.target.model_dump(exclude_none=True) if request.target is not None else None,
            "text": request.text if action == "set_text" else None,
            "window_binding": _window_binding(window),
            "target_binding": target_binding,
        }
        return preview, stored_request, target_binding, window

    def dry_run(self, request: DesktopActionRequest) -> dict[str, Any]:
        self._require_provider()
        try:
            preview, _stored, _target_binding, _window = self._prepare(request)
        except DesktopError as exc:
            self._audit(
                "desktop.action.dry_run",
                outcome="failure",
                details={"action": request.action, "window_handle": request.window_handle, "error_code": exc.code},
            )
            raise
        self._audit(
            "desktop.action.dry_run",
            details={
                "action": request.action,
                "window_handle": request.window_handle,
                "executable": preview["executable"],
                "risk_level": preview["risk_level"],
                "target": (preview.get("target") or {}).get("fingerprint") if preview.get("target") else None,
                "text_chars": preview.get("text_chars"),
            },
        )
        return preview

    # ------------------------------------------------------------------ approval requests
    def request_action(self, request: DesktopActionRequest) -> dict[str, Any]:
        self._require_provider()
        try:
            preview, stored_request, _target_binding, window = self._prepare(request)
        except DesktopError as exc:
            self._audit(
                "desktop.action.request",
                outcome="failure",
                details={"action": request.action, "window_handle": request.window_handle, "error_code": exc.code},
            )
            raise
        if not preview["executable"]:
            self._audit(
                "desktop.action.request",
                outcome="denied",
                details={
                    "action": request.action,
                    "window_handle": request.window_handle,
                    "reason": preview["reason"],
                },
            )
            raise DesktopError("action_not_executable", preview["reason"], 422)

        record = repo.create_desktop_action(
            self.session_factory,
            action=request.action,
            risk_level=preview["risk_level"],
            request=stored_request,
            preview=preview,
        )
        self._audit(
            "desktop.action.request",
            resource=f"desktop_action:{record['id']}",
            details={
                "action_id": record["id"],
                "action": request.action,
                "risk_level": preview["risk_level"],
                "window_handle": request.window_handle,
                "window_title": str(window.get("title") or "")[:200],
                "window_process_id": window.get("process_id"),
                "target": (preview.get("target") or {}).get("fingerprint") if preview.get("target") else None,
                "text_chars": preview.get("text_chars"),
                "status": "pending_approval",
            },
        )
        return {
            "action": record,
            "approval_required": True,
            "message": "Desktop action request recorded. Nothing was executed; explicit approval is required.",
        }

    def list_actions(self, *, limit: int = 50) -> list[dict[str, Any]]:
        return repo.list_desktop_actions(self.session_factory, limit=limit)

    def get_action(self, action_id: str) -> dict[str, Any]:
        record = repo.get_desktop_action(self.session_factory, action_id)
        if record is None:
            raise DesktopError("action_not_found", f"desktop action '{action_id}' was not found", 404)
        return record

    def decide_action(
        self,
        action_id: str,
        *,
        approved: bool,
        reason: str | None,
        decided_by: str = "user",
    ) -> dict[str, Any]:
        with self._decision_lock:
            full = repo.get_desktop_action_full(self.session_factory, action_id)
            if full is None:
                raise DesktopError("action_not_found", f"desktop action '{action_id}' was not found", 404)
            if full["status"] != "pending_approval":
                raise DesktopError(
                    "invalid_state", f"desktop action is already {full['status']}", 409
                )
            decided = repo.claim_desktop_decision(
                self.session_factory,
                action_id,
                approved=approved,
                reason=reason,
                decided_by=decided_by,
            )
            if decided is None:
                raise DesktopError("invalid_state", "desktop action is no longer pending approval", 409)

            self._audit(
                "desktop.action.decision",
                outcome="success" if approved else "rejected",
                resource=f"desktop_action:{action_id}",
                details={
                    "action_id": action_id,
                    "action": full["action"],
                    "decision": "approved" if approved else "rejected",
                    "reason": reason,
                },
            )
            if not approved:
                return decided

            # claim_desktop_decision already moved the action to `executing` atomically;
            # startup recovery fails anything left executing if the process dies mid-action.
            try:
                self._require_provider()
                request = full["request"]
                result = self.provider.execute(
                    full["action"],
                    request,
                    window_binding=request.get("window_binding") or {},
                    target_binding=request.get("target_binding"),
                    max_depth=MAX_INSPECT_DEPTH,
                    max_elements=int(self.settings.desktop_max_elements),
                )
            except DesktopError as exc:
                repo.fail_desktop_action(
                    self.session_factory,
                    action_id,
                    error=exc.message,
                    result={"executed": False, "error_code": exc.code},
                )
                self._audit(
                    "desktop.action.executed",
                    outcome="failure",
                    resource=f"desktop_action:{action_id}",
                    details={"action_id": action_id, "action": full["action"], "error_code": exc.code},
                )
                raise
            except Exception as exc:  # noqa: BLE001 - never leak provider internals
                logger.exception("desktop_action_execution_failed", extra=log_extra(action_id=action_id))
                repo.fail_desktop_action(
                    self.session_factory,
                    action_id,
                    error="Desktop action execution failed unexpectedly.",
                    result={"executed": False, "error_code": "action_failed"},
                )
                self._audit(
                    "desktop.action.executed",
                    outcome="failure",
                    resource=f"desktop_action:{action_id}",
                    details={"action_id": action_id, "action": full["action"], "error_code": "action_failed"},
                )
                raise DesktopError(
                    "action_failed", "Desktop action execution failed unexpectedly.", 500
                ) from exc

            record = repo.complete_desktop_action(self.session_factory, action_id, result)
            self._audit(
                "desktop.action.executed",
                resource=f"desktop_action:{action_id}",
                details={
                    "action_id": action_id,
                    "action": full["action"],
                    "result": result,
                },
            )
            if record is None:  # pragma: no cover - defensive
                raise DesktopError("action_not_found", f"desktop action '{action_id}' was not found", 404)
            return record

    # ------------------------------------------------------------------ startup recovery
    def recover_interrupted(self) -> int:
        try:
            return repo.recover_interrupted_desktop_actions(self.session_factory)
        except Exception:  # noqa: BLE001
            logger.exception("desktop_recovery_failed")
            return 0
