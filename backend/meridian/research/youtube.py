"""YouTube adapter: public oEmbed metadata + browser-rendered public watch page.

Method:
- Video URLs (`youtube.com/watch?v=...`, `youtu.be/...`, `youtube.com/shorts/...`) are
  resolved with YouTube's documented public oEmbed endpoint
  (`https://www.youtube.com/oembed?url=...&format=json`) for title/channel metadata.
- The public watch page is then rendered in the task's real Chromium session to read the
  visible description/transcript text shown to an anonymous visitor. No unofficial
  transcript endpoints, no login, no consent-wall bypass and no CAPTCHA solving are used.

Access constraints:
- Public videos only. Private, age-restricted, removed or region-blocked videos return
  oEmbed 401/403/404 and are reported `Source Unavailable`.
- If the watch page presents a consent/login/challenge wall or no readable public text, the
  source is reported `Source Unavailable` (metadata already retrieved is kept only as
  diagnostic metadata, never presented as page content).
"""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import parse_qs, quote, urlsplit

from meridian.research.base import (
    ResearchContext,
    SourceFetchError,
    SourceUnavailableError,
    get_json,
    make_client,
)
from meridian.research.models import (
    MAX_SNIPPET_CHARS,
    collapse_ws,
    make_evidence,
    ok_result,
)

OEMBED_URL = "https://www.youtube.com/oembed"
_VIDEO_ID_RE = re.compile(r"^[A-Za-z0-9_-]{6,20}$")
_YOUTUBE_HOSTS = {"youtube.com", "www.youtube.com", "m.youtube.com", "music.youtube.com"}


def extract_video_id(url: str) -> str | None:
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    candidate: str | None = None
    if host == "youtu.be":
        first = parts.path.strip("/").split("/")[0]
        candidate = first or None
    elif host in _YOUTUBE_HOSTS:
        segments = [s for s in parts.path.split("/") if s]
        if parts.path.startswith("/watch"):
            candidate = parse_qs(parts.query).get("v", [None])[0]
        elif len(segments) >= 2 and segments[0] in ("shorts", "embed", "live"):
            candidate = segments[1]
    if candidate and _VIDEO_ID_RE.match(candidate):
        return candidate
    return None


class YouTubeAdapter:
    name = "youtube"
    source = "youtube"
    method = (
        "Public YouTube oEmbed metadata endpoint plus browser-rendered public watch page text "
        "through the Rust/Chromium engine. No unofficial transcript endpoints or login/consent bypass."
    )
    access_constraints = (
        "Public videos only; private/age-restricted/removed videos or consent/challenge walls "
        "are reported Source Unavailable. No API key or transcript scraping is used."
    )
    requires_token = False

    def supports(self, url: str) -> bool:
        parts = urlsplit(url)
        if parts.scheme.lower() not in ("http", "https"):
            return False
        return extract_video_id(url) is not None

    async def fetch(self, url: str, ctx: ResearchContext) -> Any:
        video_id = extract_video_id(url)
        if video_id is None:
            raise SourceFetchError("unsupported YouTube URL", code="unsupported_url")
        watch_url = f"https://www.youtube.com/watch?v={video_id}"
        headers = {
            "Accept": "application/json",
            "User-Agent": "Meridian/0.1 (research assistant; local user)",
        }
        oembed_url = f"{OEMBED_URL}?url={quote(watch_url, safe='')}&format=json"
        async with make_client(ctx) as client:
            meta = await get_json(
                client,
                oembed_url,
                source="YouTube oEmbed",
                headers=headers,
                hint="video may be private, age-restricted, removed, region-blocked or oEmbed unavailable",
            )
        if not isinstance(meta, dict):
            raise SourceFetchError("YouTube oEmbed returned an unexpected payload", code="invalid_response")
        title = str(meta.get("title") or "").strip()
        author = str(meta.get("author_name") or "").strip()
        provider = str(meta.get("provider_name") or "YouTube").strip()
        if not title:
            raise SourceFetchError("YouTube oEmbed response did not include a title", code="invalid_response")

        retrieved_at = ctx.now_iso()
        try:
            page = await ctx.browser(watch_url)
        except SourceUnavailableError as exc:
            raise SourceUnavailableError(
                str(exc), metadata={"video_id": video_id, "title": title, "author": author}
            ) from exc
        except SourceFetchError as exc:
            raise SourceFetchError(
                str(exc),
                code=exc.code,
                metadata={"video_id": video_id, "title": title, "author": author},
            ) from exc
        except Exception as exc:  # noqa: BLE001 - map engine errors consistently
            from meridian.research.base import map_browser_error

            mapped = map_browser_error(exc)
            if isinstance(mapped, SourceUnavailableError):
                raise SourceUnavailableError(
                    str(mapped),
                    metadata={**mapped.metadata, "video_id": video_id, "title": title, "author": author},
                ) from exc
            raise SourceFetchError(
                str(mapped),
                code=getattr(mapped, "code", "fetch_error"),
                metadata={"video_id": video_id, "title": title, "author": author},
            ) from exc

        if page.challenge_detected:
            kind = page.challenge_kind or "access_challenge"
            raise SourceUnavailableError(
                f"YouTube watch page is gated by an access challenge ({kind}); "
                "automated solving/bypass is not performed",
                metadata={
                    "video_id": video_id,
                    "title": title,
                    "author": author,
                    "challenge_kind": kind,
                },
            )

        page_text = str(page.text or "").strip()
        if not page_text:
            raise SourceUnavailableError(
                "YouTube watch page returned no readable public text (it may require sign-in, "
                "consent or additional rendering)",
                metadata={"video_id": video_id, "title": title, "author": author},
            )

        content = f"Video: {title}\nChannel: {author or 'unknown'}\nURL: {watch_url}\n\n{page_text}"
        if len(content) > ctx.max_content_chars:
            content = content[: ctx.max_content_chars]

        evidence = []
        meta_line = f"oEmbed: {title} — {author or 'unknown channel'} ({provider})"
        meta_item = make_evidence(
            meta_line, source_url=watch_url, retrieved_at=retrieved_at, kind="api_record"
        )
        if meta_item:
            evidence.append(meta_item)
        body_item = make_evidence(
            page_text, source_url=watch_url, retrieved_at=retrieved_at, kind="page_text"
        )
        if body_item:
            evidence.append(body_item)

        return ok_result(
            adapter=self.name,
            source=self.source,
            url=url,
            canonical_url=watch_url,
            title=title,
            content=content,
            snippet=collapse_ws(page_text)[:MAX_SNIPPET_CHARS],
            retrieved_at=retrieved_at,
            evidence=evidence,
            metadata={
                "video_id": video_id,
                "watch_url": watch_url,
                "title": title,
                "author": author,
                "provider": provider,
            },
        )
