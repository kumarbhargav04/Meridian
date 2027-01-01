"""Reddit adapter: public Reddit JSON endpoints (no login, no scraping bypass).

Method:
- Post URLs (`reddit.com/r/{sub}/comments/{id}/...`) → `{path}.json?limit=20&raw_json=1`
  (post body + up to 5 top-level comments).
- Subreddit URLs (`reddit.com/r/{sub}/`) → `/r/{sub}/hot.json?limit=10&raw_json=1`.
- Search URLs (`reddit.com/search/?q=...`) → `/search.json?q=...&limit=10&raw_json=1`.
- Requests use a descriptive User-Agent and `Accept: application/json`.

Access constraints:
- Public content only; no OAuth/login is used and login walls are never bypassed.
- Unauthenticated public JSON endpoints are rate-limited and commonly return HTTP 403/429
  or an HTML block page from some networks. Any of these, non-JSON responses, missing or
  blocked posts are reported as `Source Unavailable`.
- Post/comment content is untrusted text and is handed to extraction inside the normal
  untrusted-content envelope.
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
    make_client,
)
from meridian.research.models import (
    Evidence,
    MAX_SNIPPET_CHARS,
    collapse_ws,
    make_evidence,
    ok_result,
)

_REDDIT_HOSTS = {"reddit.com", "www.reddit.com", "old.reddit.com", "new.reddit.com", "np.reddit.com"}
_POST_RE = re.compile(r"^/r/([A-Za-z0-9_]+)/comments/([A-Za-z0-9]+)")
_SUBREDDIT_RE = re.compile(r"^/r/([A-Za-z0-9_]+)/?(?:hot/?)?$")
_MAX_COMMENTS = 5
_MAX_POSTS = 10
_HEADERS = {
    "Accept": "application/json",
    "User-Agent": "Meridian/0.1 (research assistant; local user)",
}
_HINT = (
    "public Reddit JSON endpoint blocked, rate-limited or gated; no login bypass is attempted"
)


def _host(url: str) -> str:
    return (urlsplit(url).hostname or "").lower()


class RedditAdapter:
    name = "reddit"
    source = "reddit"
    method = (
        "Reddit public JSON endpoints (post/subreddit/search .json with a descriptive "
        "User-Agent, no login or OAuth)."
    )
    access_constraints = (
        "Public JSON endpoints, public content only (no login/OAuth). Unauthenticated requests "
        "are rate-limited and often return HTTP 403/429 or a non-JSON block page from some "
        "networks; those are reported Source Unavailable without bypass."
    )
    requires_token = False

    def supports(self, url: str) -> bool:
        parts = urlsplit(url)
        if parts.scheme.lower() not in ("http", "https"):
            return False
        if (parts.hostname or "").lower() not in _REDDIT_HOSTS:
            return False
        path = parts.path
        return bool(
            _POST_RE.match(path)
            or _SUBREDDIT_RE.match(path)
            or path.rstrip("/") == "/search"
        )

    async def fetch(self, url: str, ctx: ResearchContext) -> Any:
        parts = urlsplit(url)
        path = parts.path
        query = parse_qs(parts.query)
        async with make_client(ctx) as client:
            post_match = _POST_RE.match(path)
            if post_match:
                return await self._post(url, path, post_match, ctx, client)
            if path.rstrip("/") == "/search":
                q = (query.get("q") or [""])[0].strip()
                if not q:
                    raise SourceUnavailableError("Reddit search URL has no query parameter")
                api_url = (
                    "https://www.reddit.com/search.json"
                    f"?q={quote_plus(q)}&limit={_MAX_POSTS}&raw_json=1"
                )
                data = await get_json(
                    client,
                    api_url,
                    source="Reddit",
                    headers=_HEADERS,
                    hint=_HINT,
                    non_json_is_unavailable=True,
                )
                return self._listing(url, data, ctx, title=f"Reddit search: {q}", extra={"query": q})
            sub_match = _SUBREDDIT_RE.match(path)
            if sub_match:
                sub = sub_match.group(1)
                api_url = (
                    f"https://www.reddit.com/r/{quote(sub, safe='')}/hot.json"
                    f"?limit={_MAX_POSTS}&raw_json=1"
                )
                data = await get_json(
                    client,
                    api_url,
                    source="Reddit",
                    headers=_HEADERS,
                    hint=_HINT,
                    non_json_is_unavailable=True,
                )
                return self._listing(
                    url, data, ctx, title=f"r/{sub} — hot posts", extra={"subreddit": sub}
                )
        raise SourceFetchError("unsupported Reddit URL", code="unsupported_url")

    async def _post(
        self,
        url: str,
        path: str,
        match: re.Match[str],
        ctx: ResearchContext,
        client: Any,
    ) -> Any:
        sub = quote(match.group(1), safe="")
        post_id = quote(match.group(2), safe="")
        api_url = f"https://www.reddit.com/r/{sub}/comments/{post_id}.json?limit=20&raw_json=1"
        data = await get_json(
            client,
            api_url,
            source="Reddit",
            headers=_HEADERS,
            hint=_HINT,
            non_json_is_unavailable=True,
        )
        if not isinstance(data, list) or not data:
            raise SourceUnavailableError("Reddit returned an unexpected post payload")
        post_listing = data[0] if isinstance(data[0], dict) else {}
        children = (post_listing.get("data") or {}).get("children") or []
        if not isinstance(children, list) or not children:
            raise SourceUnavailableError("Reddit post was not found or is unavailable")
        first = children[0] if isinstance(children[0], dict) else {}
        post = first.get("data") if isinstance(first.get("data"), dict) else None
        if not post:
            raise SourceUnavailableError("Reddit post was not found or is unavailable")

        title = str(post.get("title") or "").strip()
        if not title:
            raise SourceUnavailableError("Reddit post has no readable title (removed or gated)")
        selftext = str(post.get("selftext") or "").strip()
        author = str(post.get("author") or "[unknown]")
        subreddit = str(post.get("subreddit") or match.group(1))
        score = post.get("score")
        num_comments = post.get("num_comments")
        permalink = str(post.get("permalink") or "")
        canonical = (
            f"https://www.reddit.com{permalink}" if permalink.startswith("/") else url
        )
        link_url = str(post.get("url") or "")
        created_utc = post.get("created_utc")
        retrieved_at = ctx.now_iso()

        comments: list[dict[str, Any]] = []
        comment_evidence: list[Evidence] = []
        if len(data) > 1 and isinstance(data[1], dict):
            comment_children = (data[1].get("data") or {}).get("children") or []
            if isinstance(comment_children, list):
                for raw in comment_children:
                    if len(comments) >= _MAX_COMMENTS:
                        break
                    if not isinstance(raw, dict) or raw.get("kind") != "t1":
                        continue
                    body_data = raw.get("data") if isinstance(raw.get("data"), dict) else {}
                    body = str(body_data.get("body") or "").strip()
                    c_author = str(body_data.get("author") or "[deleted]")
                    if not body or body in ("[deleted]", "[removed]") or c_author == "[deleted]":
                        continue
                    comment = {
                        "author": c_author,
                        "score": body_data.get("score"),
                        "body": body[:1000],
                    }
                    comments.append(comment)
                    item = make_evidence(
                        f"u/{c_author} (score {comment['score']}): {body}",
                        source_url=canonical,
                        retrieved_at=retrieved_at,
                        kind="comment",
                    )
                    if item:
                        comment_evidence.append(item)

        lines = [
            f"Post: {title}",
            f"Subreddit: r/{subreddit} · Author: u/{author} · Score: {score} · Comments: {num_comments}",
            f"URL: {canonical}",
            "",
            selftext if selftext else (f"(link post: {link_url})" if link_url else "(no self text)"),
        ]
        if comments:
            lines += ["", "Top comments:"]
            for comment in comments:
                lines.append(
                    f"- u/{comment['author']} (score {comment['score']}): {comment['body']}"
                )
        content = "\n".join(lines)
        if len(content) > ctx.max_content_chars:
            content = content[: ctx.max_content_chars]

        evidence: list[Evidence] = []
        post_item = make_evidence(
            selftext or title, source_url=canonical, retrieved_at=retrieved_at, kind="post"
        )
        if post_item:
            evidence.append(post_item)
        evidence.extend(comment_evidence[:5])

        return ok_result(
            adapter=self.name,
            source=self.source,
            url=url,
            canonical_url=canonical,
            title=title,
            content=content,
            snippet=collapse_ws(selftext or title)[:MAX_SNIPPET_CHARS],
            retrieved_at=retrieved_at,
            evidence=evidence,
            metadata={
                "post_id": match.group(2),
                "subreddit": subreddit,
                "author": author,
                "score": score,
                "num_comments": num_comments,
                "created_utc": created_utc,
                "permalink": canonical,
                "link_url": link_url,
                "comments_included": len(comments),
            },
        )

    def _listing(
        self,
        url: str,
        data: Any,
        ctx: ResearchContext,
        *,
        title: str,
        extra: dict[str, Any],
    ) -> Any:
        listing = data.get("data") if isinstance(data, dict) else None
        children = listing.get("children") if isinstance(listing, dict) else None
        if not isinstance(children, list):
            raise SourceFetchError("Reddit returned an unexpected listing payload", code="invalid_response")
        retrieved_at = ctx.now_iso()
        posts: list[dict[str, Any]] = []
        lines: list[str] = []
        evidence: list[Evidence] = []
        for raw in children:
            if len(posts) >= _MAX_POSTS:
                break
            if not isinstance(raw, dict):
                continue
            post = raw.get("data") if isinstance(raw.get("data"), dict) else {}
            post_title = str(post.get("title") or "").strip()
            if not post_title:
                continue
            permalink = str(post.get("permalink") or "")
            canonical = f"https://www.reddit.com{permalink}" if permalink.startswith("/") else url
            selftext = str(post.get("selftext") or "").strip()
            entry = {
                "title": post_title,
                "author": str(post.get("author") or "[unknown]"),
                "score": post.get("score"),
                "num_comments": post.get("num_comments"),
                "permalink": canonical,
                "subreddit": post.get("subreddit"),
            }
            posts.append(entry)
            lines.append(
                f"{len(posts)}. {post_title} — r/{entry['subreddit'] or '?'} · "
                f"u/{entry['author']} · score {entry['score']} · {entry['num_comments']} comments · "
                f"{canonical}"
            )
            if selftext and len(evidence) < 5:
                item = make_evidence(
                    f"{post_title}: {selftext}",
                    source_url=canonical,
                    retrieved_at=retrieved_at,
                    kind="post",
                )
                if item:
                    evidence.append(item)
            elif len(evidence) < 5:
                item = make_evidence(
                    post_title, source_url=canonical, retrieved_at=retrieved_at, kind="post"
                )
                if item:
                    evidence.append(item)
        content = "\n".join(lines) if lines else f"{title}\nNo public posts were returned."
        if len(content) > ctx.max_content_chars:
            content = content[: ctx.max_content_chars]
        return ok_result(
            adapter=self.name,
            source=self.source,
            url=url,
            canonical_url=url,
            title=title,
            content=content,
            snippet=collapse_ws(content)[:MAX_SNIPPET_CHARS],
            retrieved_at=retrieved_at,
            evidence=evidence,
            metadata={**extra, "posts": posts, "posts_returned": len(posts)},
        )
