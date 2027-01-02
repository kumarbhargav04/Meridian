"""Windows UI Automation provider backed by pywinauto (uia backend).

The provider is the only module that talks to Windows UI Automation. It never uses
screen-coordinate mouse/keyboard injection: actions rely on UI Automation patterns
(Invoke/Value) and fail closed when a control does not expose the required pattern.

Read-only inspection never returns control values. Typed text is accepted only for
`set_text` execution after approval and is not echoed in provider results.
"""

from __future__ import annotations

import importlib.metadata
import platform
import sys
import time
from collections import deque
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from meridian.core.config import Settings
from meridian.core.logging import get_logger, log_extra
from meridian.core.redaction import redact
from meridian.desktop.errors import DesktopError

logger = get_logger("meridian.desktop.provider")

TECHNOLOGY_EVALUATION: tuple[dict[str, str], ...] = (
    {
        "name": "Windows UI Automation",
        "kind": "OS accessibility API",
        "licence": "Windows OS component",
        "decision": "selected",
        "rationale": (
            "Built into Windows; exposes semantic control trees, names, control types, "
            "enabled/visible state and Invoke/Value patterns without screenshots or coordinates."
        ),
    },
    {
        "name": "pywinauto (uia backend)",
        "kind": "Python library",
        "licence": "BSD-3-Clause",
        "decision": "selected adapter",
        "rationale": (
            "Mature Python wrapper over UI Automation with wrappers for standard controls; "
            "used as the single provider in this phase. Coordinate clicks are intentionally not used."
        ),
    },
    {
        "name": "uiautomation",
        "kind": "Python library",
        "licence": "Apache-2.0",
        "decision": "evaluated alternative",
        "rationale": (
            "Works with UI Automation and was probed successfully on this machine, but keeping "
            "two UIA adapters would duplicate semantics; pywinauto was chosen as the primary "
            "provider and uiautomation is reported only for evaluation/availability."
        ),
    },
    {
        "name": "pyautogui",
        "kind": "coordinate automation",
        "licence": "BSD-3-Clause",
        "decision": "rejected",
        "rationale": (
            "Screen-coordinate clicking/typing has no semantic control inspection or stable "
            "element identity; unsuitable for approval-bound, auditable desktop actions."
        ),
    },
    {
        "name": "WinAppDriver",
        "kind": "external WebDriver server",
        "licence": "MIT (separate download)",
        "decision": "not adopted",
        "rationale": (
            "Requires a separate server process/driver and app capability setup; not installed "
            "here and unnecessary for local Windows UI Automation control inspection."
        ),
    },
    {
        "name": "AutoHotkey / AutoIt",
        "kind": "external scripting",
        "licence": "GPL-2.0 / freeware",
        "decision": "rejected",
        "rationale": (
            "External scripting tools are not Python-native, add another runtime/trust boundary, "
            "and offer weaker structured inspection for this Python-coordinated architecture."
        ),
    },
)

_LIMITATIONS = (
    "Windows only: requires an interactive desktop session and Windows UI Automation.",
    "Inspection is bounded by maximum depth/element count; truncated trees are reported explicitly.",
    "Only semantic UI Automation patterns are used; controls without Invoke/Value are reported unsupported.",
    "Coordinate mouse/keyboard injection, screen recording and keyboard hooks are not implemented.",
    "Typed text is shown masked in API/audit history and scrubbed from the action record after settlement.",
    "Windows UI Automation cannot inspect elevated (admin) applications from a non-elevated process.",
    "Element trees depend on each application's accessibility support (custom-drawn apps may expose few controls).",
)


def _version(distribution: str) -> str | None:
    try:
        return importlib.metadata.version(distribution)
    except importlib.metadata.PackageNotFoundError:
        return None


def _module_available(module_name: str) -> bool:
    try:
        __import__(module_name)
        return True
    except Exception:
        return False


@contextmanager
def _com_scope() -> Iterator[None]:
    """Initialize COM on the calling thread for UI Automation calls."""
    initialized = False
    try:
        import comtypes  # type: ignore[import-not-found]

        comtypes.CoInitialize()
        initialized = True
    except Exception:
        initialized = False
    try:
        yield
    finally:
        if initialized:
            try:
                import comtypes  # type: ignore[import-not-found]

                comtypes.CoUninitialize()
            except Exception:
                pass


def _normalize_text(value: Any, *, limit: int = 300) -> str:
    if value is None:
        return ""
    text = str(value)
    cleaned = "".join(" " if ord(ch) < 32 or ord(ch) == 127 else ch for ch in text)
    return cleaned.strip()[:limit]


def _safe_rect(wrapper: Any) -> dict[str, int] | None:
    try:
        rect = wrapper.rectangle()
        return {
            "left": int(rect.left),
            "top": int(rect.top),
            "right": int(rect.right),
            "bottom": int(rect.bottom),
        }
    except Exception:
        return None


def _safe_bool_method(wrapper: Any, method: str) -> bool:
    try:
        fn = getattr(wrapper, method, None)
        if callable(fn):
            return bool(fn())
    except Exception:
        return False
    return False


def _supports_invoke(wrapper: Any) -> bool:
    try:
        pattern = getattr(wrapper, "iface_invoke")
        return pattern is not None
    except Exception:
        return False


def _supports_set_text(wrapper: Any, control_type: str) -> bool:
    if control_type != "Edit":
        return False
    try:
        setter = getattr(wrapper, "set_edit_text", None)
        if callable(setter):
            return True
    except Exception:
        pass
    try:
        return getattr(wrapper, "iface_value") is not None
    except Exception:
        return False


def _is_password(wrapper: Any, control_type: str) -> bool:
    if control_type != "Edit":
        return False
    try:
        element = wrapper.element_info.element
        return bool(element.CurrentIsPassword)
    except Exception:
        # Fail closed for labelling: if the property cannot be read, treat the Edit
        # control as a password field so the UI warns and never assumes it is safe.
        return True


def _element_payload(wrapper: Any, *, path: str, depth: int) -> dict[str, Any]:
    info = wrapper.element_info
    control_type = _normalize_text(getattr(info, "control_type", ""), limit=80)
    name = _normalize_text(getattr(info, "name", ""))
    automation_id = _normalize_text(getattr(info, "automation_id", ""), limit=200)
    class_name = _normalize_text(getattr(info, "class_name", ""), limit=200)
    is_password = _is_password(wrapper, control_type)
    return {
        "path": path,
        "depth": depth,
        "control_type": control_type,
        "name": name,
        "automation_id": automation_id,
        "class_name": class_name,
        "enabled": _safe_bool_method(wrapper, "is_enabled"),
        "visible": _safe_bool_method(wrapper, "is_visible"),
        "rect": _safe_rect(wrapper),
        "is_password": is_password,
        "supports": {
            "invoke": _supports_invoke(wrapper),
            "set_text": _supports_set_text(wrapper, control_type),
        },
        "fingerprint": {
            "path": path,
            "control_type": control_type,
            "name": name,
            "automation_id": automation_id,
            "class_name": class_name,
            "is_password": is_password,
        },
    }


def _window_payload(wrapper: Any) -> dict[str, Any]:
    info = wrapper.element_info
    rect = _safe_rect(wrapper)
    return {
        "handle": int(wrapper.handle),
        "title": _normalize_text(wrapper.window_text()),
        "control_type": _normalize_text(getattr(info, "control_type", ""), limit=80),
        "class_name": _normalize_text(getattr(info, "class_name", ""), limit=200),
        "process_id": int(getattr(info, "process_id", 0) or 0),
        "rect": rect,
        "visible": _safe_bool_method(wrapper, "is_visible"),
    }


def _selector_value(selector: dict[str, Any] | Any, field: str) -> Any:
    if isinstance(selector, dict):
        return selector.get(field)
    return getattr(selector, field, None)


def _matches(element: dict[str, Any], selector: Any) -> bool:
    for field in ("control_type", "class_name"):
        wanted = _selector_value(selector, field)
        if wanted is not None and element.get(field, "").casefold() != str(wanted).casefold():
            return False
    for field in ("name", "automation_id"):
        wanted = _selector_value(selector, field)
        if wanted is not None and element.get(field, "") != str(wanted):
            return False
    return True


class PywinautoUiaProvider:
    """Provider adapter around pywinauto's UI Automation backend."""

    id = "pywinauto_uia"
    backend = "uia"

    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    # ------------------------------------------------------------------ capabilities
    def probe(self) -> dict[str, Any]:
        if sys.platform != "win32":
            return {
                "available": False,
                "detail": "Windows UI Automation is only available on Windows.",
                "window_count": 0,
                "probe_ms": 0.0,
            }
        if not _module_available("pywinauto"):
            return {
                "available": False,
                "detail": "pywinauto is not installed; install the backend desktop dependencies.",
                "window_count": 0,
                "probe_ms": 0.0,
            }
        started = time.perf_counter()
        try:
            with _com_scope():
                from pywinauto import Desktop  # type: ignore[import-not-found]

                windows = Desktop(backend="uia").windows()
            elapsed_ms = round((time.perf_counter() - started) * 1000, 2)
            return {
                "available": True,
                "detail": f"Windows UI Automation ready via pywinauto (uia); {len(windows)} top-level windows visible.",
                "window_count": len(windows),
                "probe_ms": elapsed_ms,
            }
        except Exception as exc:  # noqa: BLE001 - report honest availability
            elapsed_ms = round((time.perf_counter() - started) * 1000, 2)
            logger.warning(
                "desktop_probe_failed",
                extra=log_extra(error_type=type(exc).__name__),
            )
            return {
                "available": False,
                "detail": f"Windows UI Automation probe failed: {redact(str(exc))[:200]}",
                "window_count": 0,
                "probe_ms": elapsed_ms,
            }

    def capabilities(self) -> dict[str, Any]:
        probe = self.probe()
        versions = {
            "pywinauto": _version("pywinauto"),
            "uiautomation": _version("uiautomation"),
            "comtypes": _version("comtypes"),
            "pywin32": _version("pywin32"),
            "openpyxl": _version("openpyxl"),
            "python-docx": _version("python-docx"),
        }
        available_modules = {
            "pywinauto": _module_available("pywinauto"),
            "uiautomation": _module_available("uiautomation"),
            "openpyxl": _module_available("openpyxl"),
            "docx": _module_available("docx"),
        }
        technologies: list[dict[str, Any]] = []
        for entry in TECHNOLOGY_EVALUATION:
            item = dict(entry)
            name = item["name"]
            if name.startswith("pywinauto"):
                item["version"] = versions.get("pywinauto")
                item["available"] = available_modules["pywinauto"] and sys.platform == "win32"
            elif name == "uiautomation":
                item["version"] = versions.get("uiautomation")
                item["available"] = available_modules["uiautomation"] and sys.platform == "win32"
            elif name == "Windows UI Automation":
                item["version"] = platform.version()
                item["available"] = sys.platform == "win32"
            else:
                item["version"] = None
                item["available"] = _module_available(name.lower().replace(" ", ""))
            technologies.append(item)
        return {
            "product": "Meridian Desktop Automation",
            "platform": platform.platform(),
            "supported_platform": sys.platform == "win32",
            "provider": "pywinauto",
            "provider_id": self.id,
            "backend": self.backend,
            "available": bool(probe["available"]),
            "detail": probe["detail"],
            "probe_window_count": probe["window_count"],
            "probe_ms": probe["probe_ms"],
            "versions": versions,
            "available_modules": available_modules,
            "technologies": technologies,
            "limitations": list(_LIMITATIONS),
            "capabilities": {
                "inspection": True,
                "dry_run": True,
                "approval_gated_execution": True,
                "actions": ["focus_window", "invoke", "set_text", "close_window"],
                "coordinate_input": False,
                "screen_capture": False,
                "keyboard_hooks": False,
            },
        }

    # ------------------------------------------------------------------ internals
    def _desktop(self) -> Any:
        if sys.platform != "win32":
            raise DesktopError("desktop_unavailable", "Desktop automation requires Windows UI Automation.", 503)
        try:
            from pywinauto import Desktop  # type: ignore[import-not-found]
        except Exception as exc:  # noqa: BLE001
            raise DesktopError(
                "desktop_unavailable",
                "pywinauto is not installed; desktop automation is unavailable.",
                503,
            ) from exc
        try:
            return Desktop(backend="uia")
        except Exception as exc:  # noqa: BLE001
            raise DesktopError(
                "desktop_unavailable",
                "Windows UI Automation could not be initialized.",
                503,
            ) from exc

    def _find_window(self, desktop: Any, handle: int) -> Any:
        try:
            windows = desktop.windows()
        except Exception as exc:  # noqa: BLE001
            raise DesktopError(
                "desktop_unavailable", "Windows UI Automation window enumeration failed.", 503
            ) from exc
        for wrapper in windows:
            try:
                if int(wrapper.handle) == int(handle):
                    return wrapper
            except Exception:
                continue
        raise DesktopError("window_not_found", f"window handle {handle} was not found", 404)

    def _walk_elements(
        self, window: Any, *, max_depth: int, max_elements: int
    ) -> tuple[list[tuple[Any, dict[str, Any]]], bool]:
        results: list[tuple[Any, dict[str, Any]]] = []
        queue: deque[tuple[Any, str, int]] = deque()
        try:
            children = window.children()
        except Exception:
            children = []
        for index, child in enumerate(children):
            queue.append((child, str(index), 1))
        truncated = False
        while queue:
            if len(results) >= max_elements:
                truncated = True
                break
            wrapper, path, depth = queue.popleft()
            try:
                payload = _element_payload(wrapper, path=path, depth=depth)
            except Exception:
                continue
            results.append((wrapper, payload))
            if depth >= max_depth:
                try:
                    if len(wrapper.children()) > 0:
                        truncated = True
                except Exception:
                    pass
                continue
            try:
                kids = wrapper.children()
            except Exception:
                kids = []
            for index, child in enumerate(kids):
                if len(results) + len(queue) >= max_elements:
                    truncated = True
                    break
                queue.append((child, f"{path}.{index}", depth + 1))
        if queue and not truncated:
            truncated = True
        return results, truncated

    # ------------------------------------------------------------------ read-only inspection
    def list_windows(self, *, limit: int) -> list[dict[str, Any]]:
        with _com_scope():
            desktop = self._desktop()
            try:
                wrappers = desktop.windows()
            except Exception as exc:  # noqa: BLE001
                raise DesktopError(
                    "desktop_unavailable", "Windows UI Automation window enumeration failed.", 503
                ) from exc
            windows: list[dict[str, Any]] = []
            for wrapper in wrappers:
                try:
                    info = _window_payload(wrapper)
                except Exception:
                    continue
                rect = info.get("rect")
                if not info["handle"] or not info["title"] or not info["visible"] or not rect:
                    continue
                if rect["right"] <= rect["left"] or rect["bottom"] <= rect["top"]:
                    continue
                windows.append(info)
            windows.sort(key=lambda item: (item["title"].casefold(), item["handle"]))
            return windows[:limit]

    def get_window(self, handle: int) -> dict[str, Any]:
        with _com_scope():
            desktop = self._desktop()
            wrapper = self._find_window(desktop, handle)
            try:
                return _window_payload(wrapper)
            except Exception as exc:  # noqa: BLE001
                raise DesktopError(
                    "desktop_unavailable", "The target window could not be inspected.", 503
                ) from exc

    def inspect_window(self, handle: int, *, max_depth: int, max_elements: int) -> dict[str, Any]:
        with _com_scope():
            desktop = self._desktop()
            wrapper = self._find_window(desktop, handle)
            try:
                window = _window_payload(wrapper)
                walked, truncated = self._walk_elements(
                    wrapper, max_depth=max_depth, max_elements=max_elements
                )
            except Exception as exc:  # noqa: BLE001
                raise DesktopError(
                    "desktop_unavailable", "The target window could not be inspected.", 503
                ) from exc
            elements = [payload for _, payload in walked]
            return {
                "window": window,
                "elements": elements,
                "element_count": len(elements),
                "truncated": truncated,
                "max_depth": max_depth,
                "max_elements": max_elements,
            }

    def resolve_target(
        self, handle: int, selector: Any, *, max_depth: int, max_elements: int
    ) -> dict[str, Any]:
        with _com_scope():
            desktop = self._desktop()
            wrapper = self._find_window(desktop, handle)
            try:
                window = _window_payload(wrapper)
                walked, truncated = self._walk_elements(
                    wrapper, max_depth=max_depth, max_elements=max_elements
                )
            except Exception as exc:  # noqa: BLE001
                raise DesktopError(
                    "desktop_unavailable", "The target window could not be inspected.", 503
                ) from exc
            matches = [payload for _, payload in walked if _matches(payload, selector)]
            if not matches:
                detail = "No desktop control matched the selector."
                if truncated:
                    detail += " The control tree was truncated; reduce the tree or target a closer window."
                raise DesktopError("target_not_found", detail, 422)
            index = int(_selector_value(selector, "index") or 0)
            if index >= len(matches):
                raise DesktopError(
                    "target_not_found",
                    f"Match index {index} is out of range; {len(matches)} control(s) matched.",
                    422,
                )
            element = dict(matches[index])
            element["match_count"] = len(matches)
            return {
                "window": window,
                "element": element,
                "match_count": len(matches),
                "truncated": truncated,
            }

    # ------------------------------------------------------------------ approved execution
    def execute(
        self,
        action: str,
        request: dict[str, Any],
        *,
        window_binding: dict[str, Any],
        target_binding: dict[str, Any] | None,
        max_depth: int,
        max_elements: int,
    ) -> dict[str, Any]:
        with _com_scope():
            desktop = self._desktop()
            handle = int(request["window_handle"])
            try:
                wrapper = self._find_window(desktop, handle)
            except DesktopError as exc:
                if exc.code == "window_not_found":
                    raise DesktopError(
                        "window_changed",
                        "The target window changed or closed after approval; no action was executed.",
                        409,
                    ) from exc
                raise
            try:
                current_window = _window_payload(wrapper)
            except Exception as exc:  # noqa: BLE001
                raise DesktopError(
                    "window_changed", "The target window could not be verified; no action was executed.", 409
                ) from exc
            for field in ("handle", "process_id", "class_name", "title", "control_type"):
                if current_window.get(field) != window_binding.get(field):
                    raise DesktopError(
                        "window_changed",
                        "The target window changed after approval; no action was executed.",
                        409,
                    )
            try:
                if action == "focus_window":
                    wrapper.set_focus()
                    return {"executed": True, "detail": "window_focused"}
                if action == "close_window":
                    result = wrapper.close()
                    if result is False:
                        raise DesktopError(
                            "action_failed", "Windows refused the window close request.", 500
                        )
                    return {"executed": True, "detail": "window_close_requested"}
                if action not in ("invoke", "set_text"):
                    raise DesktopError("action_not_supported", f"unsupported desktop action '{action}'", 422)
                if not isinstance(target_binding, dict):
                    raise DesktopError("target_changed", "Missing target binding; no action was executed.", 409)
                selector = request.get("target")
                if not isinstance(selector, dict):
                    raise DesktopError("target_changed", "Missing target selector; no action was executed.", 409)
                walked, _ = self._walk_elements(wrapper, max_depth=max_depth, max_elements=max_elements)
                matches = [
                    (element_wrapper, payload)
                    for element_wrapper, payload in walked
                    if _matches(payload, selector)
                ]
                index = int(selector.get("index") or 0)
                if index >= len(matches):
                    raise DesktopError(
                        "target_changed",
                        "The selected desktop control is no longer present; no action was executed.",
                        409,
                    )
                target_wrapper, current_element = matches[index]
                expected_fp = target_binding.get("fingerprint") or {}
                if current_element.get("fingerprint") != expected_fp:
                    raise DesktopError(
                        "target_changed",
                        "The selected desktop control changed after approval; no action was executed.",
                        409,
                    )
                if action == "invoke":
                    if not current_element["supports"]["invoke"]:
                        raise DesktopError(
                            "action_not_supported",
                            "The selected control does not expose an Invoke pattern.",
                            422,
                        )
                    pattern = target_wrapper.iface_invoke
                    pattern.Invoke()
                    return {"executed": True, "detail": "control_invoked"}
                # set_text
                if not current_element["supports"]["set_text"]:
                    raise DesktopError(
                        "action_not_supported",
                        "set_text is only supported for Edit controls with a Value/Text pattern.",
                        422,
                    )
                text = request.get("text")
                if not isinstance(text, str):
                    raise DesktopError("action_failed", "Approved text payload was invalid.", 500)
                setter = getattr(target_wrapper, "set_edit_text", None)
                if callable(setter):
                    setter(text)
                else:
                    target_wrapper.iface_value.SetValue(text)
                return {"executed": True, "detail": "text_set", "text_chars": len(text)}
            except DesktopError:
                raise
            except Exception as exc:  # noqa: BLE001 - never leak provider internals
                logger.warning(
                    "desktop_provider_action_failed",
                    extra=log_extra(action=action, error_type=type(exc).__name__),
                )
                raise DesktopError(
                    "action_failed",
                    "Windows UI Automation action failed; completion cannot be guaranteed.",
                    500,
                ) from exc
