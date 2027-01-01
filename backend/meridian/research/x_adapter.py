"""X (Twitter) adapter: documented X API v2 endpoint, bearer-token only.

Method:
- Public post URLs (`x.com/{user}/status/{id}`, `twitter.com/{user}/status/{id}`) →
  `GET https://api.twitter.com/2/tweets/{id}` with expansions/fields for author and metrics.
- Authentication uses the documented OAuth 2.0 app bearer token from `X_BEARER_TOKEN`.

Access constraints:
- The X API requires authentication; without a configured bearer token X sources are
  reported as `Source Unavailable`. X web pages are typically login/JS-gated and are not
  scraped, and login walls are never bypassed.
- Non-post X URLs (profiles, searches) are not supported by this adapter and are reported
  `Source Unavailable` (no gated page fetching).
- HTTP 401/403/404/429/451 (including rate limits / access tier restrictions) are reported
  `Source Unavailable`.
"""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import urlsplit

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

API_BASE = "https://api.twitter.com/2"
_X_HOSTS = {"x.com", "www.x.com", "mobile.x.com", "twitter.com", "www.twitter.com", "mobile.twitter.com"}
_STATUS_RE = re.compile(r"^/([A-Za-z0-9_]{1,20})/status/(\d{1,25})(?:/|$)")


class XAdapter:
    name = "x"
    source = "x"
    method = (
        "X API v2 documented endpoint GET /2/tweets/{id} (with author expansion and tweet "
        "metrics) using an OAuth 2.0 bearer token from X_BEARER_TOKEN."
    )
    access_constraints = (
        "Requires X_BEARER_TOKEN; without it, or for non-post URLs, X sources are reported "
        "Source Unavailable. X pages are login-gated and are not scraped or bypassed."
    )
    requires_token = True

    def supports(self, url: str) -> bool:
        parts = urlsplit(url)
        if parts.scheme.lower() not in ("http", "https"):
            return False
        return (parts.hostname or "").lower() in _X_HOSTS

    async def fetch(self, url: str, ctx: ResearchContext) -> Any:
        token = (
            ctx.settings.x_bearer_token.get_secret_value().strip()
            if ctx.settings.x_bearer_token is not None
            else ""
        )
        if not token:
            raise SourceUnavailableError(
                "X API v2 requires a bearer token (X_BEARER_TOKEN); public X pages are "
                "typically login-gated and Meridian does not scrape or bypass login walls",
                metadata={"requires_token": True},
            )
        parts = urlsplit(url)
        match = _STATUS_RE.match(parts.path)
        if not match:
            raise SourceUnavailableError(
                "X adapter supports public post URLs via X API v2 only; profile/search pages "
                "are not scraped or fetched through login-gated pages",
                metadata={"target_type": "non_post"},
            )
        handle, tweet_id = match.group(1), match.group(2)
        api_url = (
            f"{API_BASE}/tweets/{tweet_id}"
            "?expansions=author_id"
            "&tweet.fields=created_at,public_metrics,lang,author_id"
            "&user.fields=username,name,verified"
        )
        headers = {
            "Accept": "application/json",
            "Authorization": f"Bearer {token}",
            "User-Agent": "Meridian/0.1 (research assistant; local user)",
        }
        async with make_client(ctx) as client:
            data = await get_json(
                client,
                api_url,
                source="X API v2",
                headers=headers,
                hint="check X_BEARER_TOKEN, API access tier and rate limits",
            )
        if not isinstance(data, dict) or not isinstance(data.get("data"), dict):
            raise SourceFetchError("X API v2 returned an unexpected payload", code="invalid_response")
        tweet = data["data"]
        text = str(tweet.get("text") or "").strip()
        if not text:
            raise SourceUnavailableError("X API v2 returned a post with no readable text")
        users = ((data.get("includes") or {}).get("users")) or []
        author = users[0] if isinstance(users, list) and users and isinstance(users[0], dict) else {}
        username = str(author.get("username") or handle)
        name = str(author.get("name") or "")
        metrics = tweet.get("public_metrics") if isinstance(tweet.get("public_metrics"), dict) else {}
        created_at = str(tweet.get("created_at") or "")
        lang = str(tweet.get("lang") or "")
        canonical = f"https://x.com/{username}/status/{tweet_id}"
        retrieved_at = ctx.now_iso()

        lines = [
            f"X post by @{username}" + (f" ({name})" if name else ""),
            f"URL: {canonical}",
        ]
        if created_at:
            lines.append(f"Created: {created_at}")
        if metrics:
            metric_text = ", ".join(f"{key}={value}" for key, value in sorted(metrics.items()))
            lines.append(f"Public metrics: {metric_text}")
        if lang:
            lines.append(f"Language: {lang}")
        lines += ["", text]
        content = "\n".join(lines)
        if len(content) > ctx.max_content_chars:
            content = content[: ctx.max_content_chars]

        evidence = []
        item = make_evidence(text, source_url=canonical, retrieved_at=retrieved_at, kind="api_record")
        if item:
            evidence.append(item)
        return ok_result(
            adapter=self.name,
            source=self.source,
            url=url,
            canonical_url=canonical,
            title=f"X post by @{username}",
            content=content,
            snippet=collapse_ws(text)[:MAX_SNIPPET_CHARS],
            retrieved_at=retrieved_at,
            evidence=evidence,
            metadata={
                "tweet_id": tweet_id,
                "author_username": username,
                "author_name": name,
                "author_verified": bool(author.get("verified")),
                "created_at": created_at,
                "lang": lang,
                "public_metrics": metrics,
            },
        )
