"""General website adapter: browser-rendered research path (JavaScript executed).

Used as the fallback adapter for every URL that is not claimed by a platform-specific
adapter. Pages are opened in the task's real Chromium session through the Rust engine
so JavaScript-rendered content is available; text is taken from the rendered DOM.

Access constraints:
- Public pages only. URL policy (SSRF/private/metadata host checks) is enforced before
  navigation by the workflow and again by the Rust engine.
- Access challenges / CAPTCHA / Cloudflare interstitials are detected and reported as
  `Source Unavailable` (manual intervention is required); they are never solved/bypassed.
"""

from __future__ import annotations

from meridian.research.base import (
    ResearchContext,
    SourceFetchError,
    SourceUnavailableError,
    safe_error_text,
)
from meridian.research.models import (
    MAX_SNIPPET_CHARS,
    collapse_ws,
    make_evidence,
    ok_result,
)


class GeneralWebAdapter:
    name = "general_web"
    source = "general"
    method = (
        "Browser-rendered page fetch through the Rust/Chromium CDP engine (real rendering, "
        "JavaScript executed); title/text are read from the rendered DOM and bounded."
    )
    access_constraints = (
        "Public pages only; URL policy blocks localhost/private/metadata hosts. Access "
        "challenges are detected and reported Source Unavailable (never solved or bypassed)."
    )
    requires_token = False

    def supports(self, url: str) -> bool:
        return True

    async def fetch(self, url: str, ctx: ResearchContext) -> object:
        try:
            page = await ctx.browser(url)
        except SourceUnavailableError:
            raise
        except SourceFetchError:
            raise
        except Exception as exc:  # noqa: BLE001 - engine errors are mapped honestly below
            code = str(getattr(exc, "code", "fetch_error") or "fetch_error")
            message = safe_error_text(exc)
            if code == "invalid_url":
                raise SourceUnavailableError(
                    f"BLOCKED by URL policy: {message}", metadata={"code": code}
                ) from exc
            if code == "challenge":
                raise SourceUnavailableError(
                    f"access challenge detected: {message}", metadata={"code": code}
                ) from exc
            raise SourceFetchError(message, code=code) from exc

        if page.challenge_detected:
            kind = page.challenge_kind or "access_challenge"
            raise SourceUnavailableError(
                f"access challenge detected ({kind}); manual intervention required, "
                "automated solving/bypass is not performed",
                metadata={
                    "challenge_kind": kind,
                    "signals": list(page.challenge_signals),
                    "title": page.title,
                },
            )

        retrieved_at = ctx.now_iso()
        text = str(page.text or "").strip()
        final_url = page.final_url or url
        if not text:
            raise SourceUnavailableError(
                "page returned no readable public text (it may require sign-in, "
                "consent, additional rendering or the page is empty)",
                metadata={"final_url": final_url},
            )
        if len(text) > ctx.max_content_chars:
            text = text[: ctx.max_content_chars]
        evidence = []
        item = make_evidence(
            text[:4000], source_url=final_url, retrieved_at=retrieved_at, kind="page_text"
        )
        if item is not None:
            evidence.append(item)
        return ok_result(
            adapter=self.name,
            source=self.source,
            url=url,
            canonical_url=final_url,
            title=page.title or "",
            content=text,
            snippet=collapse_ws(text)[:MAX_SNIPPET_CHARS],
            retrieved_at=retrieved_at,
            evidence=evidence,
            metadata={
                "final_url": final_url,
                "html_chars": len(page.html or ""),
                "method": "browser_rendered_page",
            },
            http_status=None,
        )
