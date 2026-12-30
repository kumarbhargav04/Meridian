"""Deterministic CAPTCHA / access-challenge detection.

This module only *detects* challenges. It never solves, bypasses, evades or automates
any CAPTCHA, Cloudflare check, bot-detection mechanism or access control. When a
challenge is detected the caller pauses automation, saves a checkpoint, notifies the
user and offers a visible browser for manual intervention.
"""

from __future__ import annotations

from dataclasses import dataclass

_CLOUDFLARE_TITLE = (
    "just a moment",
    "attention required",
    "checking your browser",
)
_CLOUDFLARE_URL = ("cdn-cgi/challenge", "__cf_chl", "challenges.cloudflare.com")
_CLOUDFLARE_TEXT = (
    "checking your browser before accessing",
    "verify you are human",
    "complete the security check",
    "cloudflare",
)
_CAPTCHA_TITLE = ("captcha", "verify you are human", "security check", "human verification")
_CAPTCHA_URL = ("captcha", "challenge")
_CAPTCHA_TEXT = (
    "i'm not a robot",
    "i am not a robot",
    "confirm you are not a robot",
    "verify you are human",
    "complete the captcha",
    "please complete the captcha",
    "solve the captcha",
    "human verification",
    "complete the security check",
    "g-recaptcha",
    "h-captcha",
    "cf-turnstile",
)
_CAPTCHA_HTML = (
    "g-recaptcha",
    "h-captcha",
    "cf-turnstile",
    "challenge-form",
    "cf-chl",
    "captcha",
)


@dataclass(frozen=True)
class ChallengeDetection:
    detected: bool
    kind: str | None
    signals: tuple[str, ...]


def detect_challenge(
    *,
    url: str = "",
    title: str = "",
    text: str = "",
    html: str = "",
    challenge_dom: bool = False,
) -> ChallengeDetection:
    """Return whether the page looks like a CAPTCHA / access challenge."""
    url_l = (url or "").lower()
    title_l = (title or "").lower()
    text_l = (text or "").lower()
    html_l = (html or "").lower()

    signals: list[str] = []
    url_signals: list[str] = []

    for token in _CLOUDFLARE_TITLE:
        if token in title_l:
            signals.append(f"title:{token}")
    for token in _CAPTCHA_TITLE:
        if token in title_l and f"title:{token}" not in signals:
            signals.append(f"title:{token}")
    for token in _CAPTCHA_TEXT:
        if token in text_l:
            signals.append(f"text:{token}")
    for token in _CAPTCHA_HTML:
        if token in html_l:
            signals.append(f"html:{token}")
            break
    if challenge_dom:
        signals.append("dom:challenge_widget")

    # A URL token alone (e.g. `/captcha`) is never enough: after manual verification the
    # page content becomes accessible even though the URL may stay the same.
    if signals:
        for token in _CLOUDFLARE_URL + _CAPTCHA_URL:
            if token in url_l and f"url:{token}" not in url_signals:
                url_signals.append(f"url:{token}")
        signals.extend(url_signals)

    if not signals:
        return ChallengeDetection(detected=False, kind=None, signals=())

    joined = " ".join(signals)
    if any(token in joined for token in ("just a moment", "attention required", "cloudflare", "cdn-cgi")):
        kind = "cloudflare_challenge"
    elif any(
        token in joined
        for token in ("captcha", "robot", "recaptcha", "hcaptcha", "turnstile", "challenge_widget")
    ):
        kind = "captcha_challenge"
    else:
        kind = "access_challenge"
    return ChallengeDetection(detected=True, kind=kind, signals=tuple(dict.fromkeys(signals)))


# Snapshot script returning the fields detection needs (URL, title, visible text, widget markers).
CHALLENGE_SNAPSHOT_SCRIPT = (
    "(() => {"
    " const b = document.body;"
    " const html = document.documentElement ? (document.documentElement.outerHTML || '').slice(0, 60000) : '';"
    " const sel = 'iframe[src*=\"captcha\" i], iframe[src*=\"challenges.cloudflare.com\"],"
    " #challenge-form, .cf-turnstile, .g-recaptcha, .h-captcha, [data-sitekey],"
    " form[action*=\"captcha\" i], #captcha';"
    " let dom = false; try { dom = !!document.querySelector(sel); } catch (e) { dom = false; }"
    " return { url: location.href, title: document.title || '',"
    " text: b ? (b.innerText || '').slice(0, 20000) : '', html: html, challenge_dom: dom };"
    "})()"
)
