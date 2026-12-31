"""Text normalisation helpers shared by extraction and verification."""

from __future__ import annotations

import re


def normalize_quote(text: str) -> str:
    """Normalise smart punctuation/whitespace and casefold for verbatim checks."""
    cleaned = (
        text.replace("\u2019", "'")
        .replace("\u2018", "'")
        .replace("\u201c", '"')
        .replace("\u201d", '"')
        .replace("\u00a0", " ")
    )
    cleaned = re.sub(r"\s+", " ", cleaned).strip().casefold()
    return cleaned


def collapse_ws(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()
