"""Desktop automation foundation (Phase 8).

Separate from browser automation: Windows UI Automation is accessed through a
provider adapter, every inspection is read-only, and every action request requires
explicit human approval before execution.
"""

from meridian.desktop.errors import DesktopError
from meridian.desktop.provider import PywinautoUiaProvider
from meridian.desktop.service import DesktopService

__all__ = ["DesktopError", "DesktopService", "PywinautoUiaProvider"]
