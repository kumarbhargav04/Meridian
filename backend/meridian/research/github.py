"""GitHub adapter: documented public GitHub REST API v3 endpoints.

Method:
- Repository URLs (`https://github.com/{owner}/{repo}`) → `GET /repos/{owner}/{repo}` plus
  `GET /repos/{owner}/{repo}/readme` (raw media type, bounded).
- Repository search URLs (`https://github.com/search?q=...&type=repositories`) →
  `GET /search/repositories?q=...` (top 5 results).
- Other GitHub URLs are not claimed by this adapter and fall back to the browser-rendered
  general web path.

Access constraints:
- Public data only; no login, no scraping of HTML pages.
- Unauthenticated GitHub REST API limits are low (60 requests/hour core, 10 requests/minute
  for search). An optional `GITHUB_TOKEN` raises the limit; it is read from the environment
  and never logged or persisted.
- HTTP 401/403/404/410/429/451 (including rate limits) are reported as `Source Unavailable`.
"""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import parse_qs, quote, quote_plus, urlsplit

from meridian.research.base import (
    ResearchContext,
    SourceFetchError,
    SourceUnavailableError,
    get_json,
    get_text,
    http_error,
    make_client,
)
from meridian.research.models import (
    Evidence,
    MAX_SNIPPET_CHARS,
    collapse_ws,
    make_evidence,
    ok_result,
)

API_BASE = "https://api.github.com"
_OWNER_REPO_RE = re.compile(r"^[A-Za-z0-9_.-]{1,100}$")
_MAX_RESULTS = 5


class GitHubAdapter:
    name = "github"
    source = "github"
    method = (
        "GitHub REST API v3 public endpoints: /repos/{owner}/{repo}, "
        "/repos/{owner}/{repo}/readme (raw, bounded), /search/repositories. "
        "Non-repository GitHub URLs fall back to the browser-rendered general web path."
    )
    access_constraints = (
        "Public data only. Unauthenticated rate limits apply (60 requests/hour core, "
        "10 requests/minute search); optional GITHUB_TOKEN raises limits. HTTP 401/403/404/"
        "429 are reported Source Unavailable without bypassing restrictions."
    )
    requires_token = False

    @staticmethod
    def _host(url: str) -> str:
        return (urlsplit(url).hostname or "").lower().removeprefix("www.")

    def supports(self, url: str) -> bool:
        parts = urlsplit(url)
        if parts.scheme.lower() not in ("http", "https"):
            return False
        host = self._host(url)
        segments = [s for s in parts.path.split("/") if s]
        if host == "api.github.com":
            return (
                len(segments) == 3
                and segments[0] == "repos"
                and self._valid(segments[1], segments[2])
            ) or (
                len(segments) == 2
                and segments[0] == "search"
                and segments[1] == "repositories"
            )
        if host != "github.com":
            return False
        if segments == ["search"]:
            return True
        # Only repository root URLs are claimed; subpages (issues, blobs, trees, ...)
        # fall back to the browser-rendered general web path.
        if len(segments) == 2 and self._valid(segments[0], segments[1]):
            return True
        return False

    @staticmethod
    def _valid(owner: str, repo: str) -> bool:
        repo = repo.removesuffix(".git")
        if owner in (".", "..") or repo in (".", ".."):
            return False
        return bool(_OWNER_REPO_RE.match(owner) and _OWNER_REPO_RE.match(repo))

    def _headers(self, ctx: ResearchContext) -> dict[str, str]:
        headers = {
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "Meridian/0.1 (research assistant; local user)",
        }
        token = (
            ctx.settings.github_token.get_secret_value().strip()
            if ctx.settings.github_token is not None
            else ""
        )
        if token:
            headers["Authorization"] = f"Bearer {token}"
        return headers

    async def fetch(self, url: str, ctx: ResearchContext) -> Any:
        parts = urlsplit(url)
        host = self._host(url)
        segments = [s for s in parts.path.split("/") if s]
        headers = self._headers(ctx)
        async with make_client(ctx) as client:
            if host == "github.com":
                if segments and segments[0] == "search":
                    return await self._search(url, parts.query, ctx, client, headers)
                owner, repo = segments[0], segments[1].removesuffix(".git")
                return await self._repo(url, owner, repo, ctx, client, headers)
            if host == "api.github.com":
                if segments[0] == "search":
                    q = parse_qs(parts.query).get("q", [""])[0]
                    return await self._search(url, f"q={quote_plus(q)}", ctx, client, headers)
                owner, repo = segments[1], segments[2].removesuffix(".git")
                return await self._repo(url, owner, repo, ctx, client, headers)
        raise SourceFetchError("unsupported GitHub URL", code="unsupported_url")

    async def _repo(
        self,
        target_url: str,
        owner: str,
        repo: str,
        ctx: ResearchContext,
        client: Any,
        headers: dict[str, str],
    ) -> Any:
        api_url = f"{API_BASE}/repos/{quote(owner, safe='')}/{quote(repo, safe='')}"
        data = await get_json(
            client,
            api_url,
            source="GitHub API",
            headers=headers,
            hint="repository not found, private, or API access restricted (set GITHUB_TOKEN to raise limits)",
        )
        if not isinstance(data, dict):
            raise SourceFetchError("GitHub API returned an unexpected repository payload", code="invalid_response")
        full_name = str(data.get("full_name") or f"{owner}/{repo}")
        html_url = str(data.get("html_url") or f"https://github.com/{full_name}")
        description = str(data.get("description") or "").strip()
        stars = data.get("stargazers_count")
        forks = data.get("forks_count")
        language = data.get("language")
        topics = data.get("topics") if isinstance(data.get("topics"), list) else []
        archived = bool(data.get("archived"))

        readme_text = ""
        readme_status = "not_found"
        readme_headers = {**headers, "Accept": "application/vnd.github.raw+json"}
        status, response_headers, text = await get_text(
            client, f"{api_url}/readme", headers=readme_headers, max_bytes=200_000
        )
        if status == 200:
            readme_text = text.strip()
            readme_status = "ok"
        elif status == 404:
            readme_status = "not_found"
        else:
            raise http_error(
                "GitHub README API",
                status,
                text,
                hint="rate limit or access restriction (set GITHUB_TOKEN to raise limits)",
                headers=response_headers,
            )

        retrieved_at = ctx.now_iso()
        lines = [
            f"Repository: {full_name}",
            f"URL: {html_url}",
        ]
        if description:
            lines.append(f"Description: {description}")
        if language:
            lines.append(f"Language: {language}")
        if stars is not None or forks is not None:
            lines.append(f"Stars: {stars if stars is not None else 'unknown'} · Forks: {forks if forks is not None else 'unknown'}")
        if topics:
            lines.append("Topics: " + ", ".join(str(t) for t in topics[:15]))
        if archived:
            lines.append("Archived: yes")
        if readme_text:
            lines += ["", "README:", readme_text]
        content = "\n".join(lines)
        if len(content) > ctx.max_content_chars:
            content = content[: ctx.max_content_chars]

        evidence: list[Evidence] = []
        if description:
            item = make_evidence(
                f"Description: {description}", source_url=html_url, retrieved_at=retrieved_at, kind="api_record"
            )
            if item:
                evidence.append(item)
        if readme_text:
            item = make_evidence(
                readme_text, source_url=html_url, retrieved_at=retrieved_at, kind="readme"
            )
            if item:
                evidence.append(item)

        title = f"{full_name} — {description}" if description else full_name
        return ok_result(
            adapter=self.name,
            source=self.source,
            url=target_url,
            canonical_url=html_url,
            title=title,
            content=content,
            snippet=collapse_ws(description or readme_text)[:MAX_SNIPPET_CHARS],
            retrieved_at=retrieved_at,
            evidence=evidence,
            metadata={
                "full_name": full_name,
                "html_url": html_url,
                "description": description,
                "stars": stars,
                "forks": forks,
                "language": language,
                "topics": [str(t) for t in topics[:20]],
                "archived": archived,
                "readme_status": readme_status,
                "readme_chars": len(readme_text),
            },
        )

    async def _search(
        self,
        target_url: str,
        query_string: str,
        ctx: ResearchContext,
        client: Any,
        headers: dict[str, str],
    ) -> Any:
        params = parse_qs(query_string)
        q = (params.get("q") or [""])[0].strip()
        if not q:
            raise SourceUnavailableError("GitHub search URL has no query parameter")
        search_type = (params.get("type") or ["repositories"])[0]
        if search_type != "repositories":
            raise SourceUnavailableError(
                f"GitHub search type '{search_type}' is not supported by this adapter (repositories only)"
            )
        api_url = (
            f"{API_BASE}/search/repositories?q={quote_plus(q)}"
            f"&per_page={_MAX_RESULTS}&sort=stars&order=desc"
        )
        data = await get_json(
            client,
            api_url,
            source="GitHub search API",
            headers=headers,
            hint="rate limit or access restriction (unauthenticated search is limited; set GITHUB_TOKEN)",
        )
        if not isinstance(data, dict) or not isinstance(data.get("items"), list):
            raise SourceFetchError("GitHub search API returned an unexpected payload", code="invalid_response")

        retrieved_at = ctx.now_iso()
        items: list[dict[str, Any]] = []
        lines: list[str] = []
        evidence: list[Evidence] = []
        for index, raw in enumerate(data["items"][:_MAX_RESULTS], start=1):
            if not isinstance(raw, dict):
                continue
            full_name = str(raw.get("full_name") or "")
            html_url = str(raw.get("html_url") or "")
            description = str(raw.get("description") or "").strip()
            stars = raw.get("stargazers_count")
            language = raw.get("language")
            if not full_name or not html_url:
                continue
            items.append(
                {
                    "full_name": full_name,
                    "html_url": html_url,
                    "description": description,
                    "stars": stars,
                    "language": language,
                }
            )
            lines.append(
                f"{index}. {full_name} — {description or 'no description'} "
                f"(stars: {stars if stars is not None else 'unknown'}, "
                f"language: {language or 'unknown'}) {html_url}"
            )
            snippet_text = f"{full_name}: {description}" if description else full_name
            item = make_evidence(
                snippet_text, source_url=html_url, retrieved_at=retrieved_at, kind="api_record"
            )
            if item and len(evidence) < 10:
                evidence.append(item)

        total_count = data.get("total_count")
        content = "\n".join(lines) if lines else f"0 public repositories matched '{q}'."
        if len(content) > ctx.max_content_chars:
            content = content[: ctx.max_content_chars]
        return ok_result(
            adapter=self.name,
            source=self.source,
            url=target_url,
            title=f"GitHub repository search: {q}",
            content=content,
            snippet=collapse_ws(content)[:MAX_SNIPPET_CHARS],
            retrieved_at=retrieved_at,
            evidence=evidence,
            metadata={
                "query": q,
                "total_count": total_count,
                "items": items,
                "search_type": "repositories",
            },
        )
