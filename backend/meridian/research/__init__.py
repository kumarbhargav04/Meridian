"""Multi-website research adapters and shared normalized result model (Phase 5)."""

from meridian.research.base import (
    BrowserPage,
    ResearchContext,
    SourceFetchError,
    SourceUnavailableError,
)
from meridian.research.models import Evidence, ResearchResult
from meridian.research.registry import AdapterRegistry, build_registry, default_adapters

__all__ = [
    "AdapterRegistry",
    "BrowserPage",
    "Evidence",
    "ResearchContext",
    "ResearchResult",
    "SourceFetchError",
    "SourceUnavailableError",
    "build_registry",
    "default_adapters",
]
