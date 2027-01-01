"""Adapter routing + normalized execution (Phase 5).

`AdapterRegistry.research(url, ctx)` picks the platform adapter that claims the URL (or
the browser-rendered general web fallback), runs it, and converts any adapter failure into
a normalized `ResearchResult` with an honest status (`source_unavailable` / `failed`) so a
single gated or broken source never aborts a multi-website research run.
"""

from __future__ import annotations

import asyncio
from typing import Any

from meridian.core.logging import get_logger, log_extra
from meridian.research.base import (
    ResearchContext,
    SourceAdapter,
    SourceFetchError,
    SourceUnavailableError,
    safe_error_text,
)
from meridian.research.general import GeneralWebAdapter
from meridian.research.github import GitHubAdapter
from meridian.research.models import ResearchResult, failed_result, unavailable_result
from meridian.research.reddit import RedditAdapter
from meridian.research.x_adapter import XAdapter
from meridian.research.youtube import YouTubeAdapter

logger = get_logger(__name__)


def default_adapters() -> list[SourceAdapter]:
    # Order matters only for overlapping hosts; specialized adapters come first.
    return [
        GitHubAdapter(),
        YouTubeAdapter(),
        RedditAdapter(),
        XAdapter(),
    ]


class AdapterRegistry:
    def __init__(
        self,
        adapters: list[SourceAdapter] | None = None,
        fallback: SourceAdapter | None = None,
    ) -> None:
        self.adapters: list[SourceAdapter] = (
            list(adapters) if adapters is not None else default_adapters()
        )
        self.fallback: SourceAdapter = fallback or GeneralWebAdapter()

    def adapter_for(self, url: str) -> SourceAdapter:
        for adapter in self.adapters:
            try:
                if adapter.supports(url):
                    return adapter
            except Exception:  # noqa: BLE001 - a malformed URL must not break routing
                continue
        return self.fallback

    def describe(self) -> list[dict[str, Any]]:
        all_adapters = [*self.adapters, self.fallback]
        return [
            {
                "name": adapter.name,
                "source": adapter.source,
                "method": adapter.method,
                "access_constraints": adapter.access_constraints,
                "requires_token": bool(getattr(adapter, "requires_token", False)),
            }
            for adapter in sorted(all_adapters, key=lambda a: (a.name != "general_web", a.name))
        ]

    async def research(self, url: str, ctx: ResearchContext) -> ResearchResult:
        adapter = self.adapter_for(url)
        retrieved_at = ctx.now_iso()
        # ResearchResult enforces min_length=8 on url; guard short/malformed strings.
        safe_url = url if len(url) >= 8 else f"invalid://{url}"
        if len(url) < 8:
            return failed_result(
                adapter=adapter.name,
                source=adapter.source,
                url=safe_url,
                retrieved_at=retrieved_at,
                error="invalid_url: URL is too short or malformed",
            )
        try:
            result = await adapter.fetch(url, ctx)
            if not isinstance(result, ResearchResult):
                raise SourceFetchError(
                    f"adapter {adapter.name} returned an unexpected result type",
                    code="invalid_response",
                )
            return result
        except asyncio.CancelledError:
            raise
        except SourceUnavailableError as exc:
            logger.info(
                "research_source_unavailable",
                extra=log_extra(url=url[:200], adapter=adapter.name),
            )
            return unavailable_result(
                adapter=adapter.name,
                source=adapter.source,
                url=safe_url,
                retrieved_at=retrieved_at,
                reason=str(exc),
                metadata=exc.metadata,
                http_status=exc.metadata.get("http_status"),
            )
        except SourceFetchError as exc:
            logger.warning(
                "research_source_failed",
                extra=log_extra(url=url[:200], adapter=adapter.name, code=exc.code),
            )
            return failed_result(
                adapter=adapter.name,
                source=adapter.source,
                url=safe_url,
                retrieved_at=retrieved_at,
                error=f"{exc.code}: {exc}",
                metadata=exc.metadata,
                http_status=exc.metadata.get("http_status"),
            )
        except Exception as exc:  # noqa: BLE001 - one bad source must not abort a task
            logger.warning(
                "research_adapter_error",
                extra=log_extra(url=url[:200], adapter=adapter.name, error=safe_error_text(exc)[:200]),
            )
            return failed_result(
                adapter=adapter.name,
                source=adapter.source,
                url=safe_url,
                retrieved_at=retrieved_at,
                error=safe_error_text(exc),
            )


def build_registry() -> AdapterRegistry:
    return AdapterRegistry()
