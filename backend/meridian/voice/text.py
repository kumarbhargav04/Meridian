"""Language-style helpers: script detection, Tenglish segmentation, unclear-speech safety.

Telugu script code points live in U+0C00..U+0C7F. Tenglish can be written either in
mixed script (Telugu words in Telugu script plus English in Latin script) or fully in
Latin (romanised Telugu mixed with English). The segmentation below is language-aware
for both: mixed-script runs are split by script, and a small romanised-Telugu lexicon
flags common Telugu words written in Latin script.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

from meridian.voice.schemas import UnclearAssessment

INPUT_STYLES = ("en", "te", "tenglish")

_TELUGU_RE = re.compile(r"[\u0C00-\u0C7F]")
_LATIN_RE = re.compile(r"[A-Za-z]")
_LETTER_RE = re.compile(r"[^\W\d_]", re.UNICODE)
_TOKEN_RE = re.compile(r"[\u0C00-\u0C7F]+|[A-Za-z]+|\d+|[^\sA-Za-z0-9\u0C00-\u0C7F]+|\s+")

# Common romanised Telugu words used to flag Tenglish tokens inside Latin text.
TELUGU_ROMANIZED_WORDS: frozenset[str] = frozenset(
    {
        "naku", "naaku", "nuvvu", "meeru", "meru", "nenu", "memu", "manamu", "vaalu",
        "cheppu", "cheppandi", "cheppava", "chepthunna", "cheyali", "cheyandi", "cheyyi",
        "kavali", "vaddu", "undhi", "undi", "unnadi", "unnaru", "unnanu", "unna",
        "enti", "yenti", "emiti", "ela", "elaa", "ekkada", "evaru", "enduku", "yenduku",
        "eppudu", "ippudu", "repu", "ninna", "chala", "koncham", "baga", "bagundi",
        "bagunnava", "anna", "akka", "ayya", "andi", "avunu", "kaadu", "kadu", "ledu",
        "vachindi", "vellu", "randi", "chudandi", "vinaledu", "ardham", "artham",
        "telugu", "pettandi", "tiskondi", "tisukondi", "pampandi", "chey", "chudu",
        "lo", "ki", "ku", "meeda", "kinda", "pakkana", "daggaralo", "nundi", "nunchi",
        "kosam", "kuda", "kooda", "ayite", "ayithe", "leda", "lekapote", "kabatti",
        "first", "second", "details", "kavali", "cheppali", "pettali", "ivvali",
    }
)

_MAX_UNCLEAR_LETTERS = 1


@dataclass(frozen=True)
class TextSegment:
    language: str  # "en" | "te"
    text: str


def normalize_whitespace(text: str) -> str:
    return " ".join((text or "").split())


def normalize_transcript(text: str) -> str:
    """Normalise transcription text for display/commands without changing wording."""

    cleaned = unicodedata.normalize("NFC", text or "")
    return normalize_whitespace(cleaned)


def script_of(text: str) -> str:
    has_telugu = bool(_TELUGU_RE.search(text or ""))
    has_latin = bool(_LATIN_RE.search(text or ""))
    if has_telugu and has_latin:
        return "mixed"
    if has_telugu:
        return "telugu"
    if has_latin:
        return "latin"
    return "other"


def detect_text_style(text: str) -> str:
    """Best-effort style from text alone: en, te or tenglish."""

    script = script_of(text)
    if script == "mixed":
        return "tenglish"
    if script == "telugu":
        return "te"
    if script == "latin":
        words = re.findall(r"[A-Za-z]+", (text or "").lower())
        if words and any(word in TELUGU_ROMANIZED_WORDS for word in words):
            return "tenglish"
        return "en"
    return "en"


def segment_for_tts(text: str, style: str = "en") -> list[TextSegment]:
    """Split text into language-tagged segments for speech synthesis.

    - `en` / `te`: a single segment using the requested language.
    - `tenglish`: split by script and romanised-Telugu lexicon; punctuation and
      whitespace stay attached to the preceding segment.
    """

    normalized = normalize_whitespace(text)
    if not normalized:
        return []
    if style == "en":
        return [TextSegment(language="en", text=normalized)]
    if style == "te":
        return [TextSegment(language="te", text=normalized)]
    if style != "tenglish":
        raise ValueError(f"unknown language style: {style!r}")

    segments: list[TextSegment] = []
    current_lang: str | None = None
    current_words: list[str] = []
    pending: list[str] = []

    def flush() -> None:
        nonlocal current_lang, current_words, pending
        if current_words:
            chunk = normalize_whitespace("".join(pending) + "".join(current_words))
            if chunk:
                segments.append(TextSegment(language=current_lang or "en", text=chunk))
        pending = []
        current_words = []

    for token in _TOKEN_RE.findall(normalized):
        if token.isspace():
            # Keep a single space to preserve word boundaries between segments.
            if current_lang is not None:
                current_words.append(" ")
            else:
                pending.append(" ")
            continue
        if _TELUGU_RE.search(token):
            token_lang = "te"
        elif re.fullmatch(r"[A-Za-z]+", token):
            token_lang = "te" if token.lower() in TELUGU_ROMANIZED_WORDS else "en"
        else:
            # Numbers/punctuation/other symbols belong to the surrounding language.
            if current_lang is None:
                pending.append(token)
            else:
                current_words.append(token)
            continue

        if current_lang is None:
            current_lang = token_lang
            pending_text = "".join(pending).strip()
            if pending_text:
                current_words.append(pending_text + " ")
            pending = []
            current_words.append(token)
        elif token_lang == current_lang:
            current_words.append(token)
        else:
            # Move any trailing whitespace from the previous buffer into pending
            # for the next segment; whitespace itself is insignificant.
            flush()
            current_lang = token_lang
            current_words.append(token)
    flush()
    if not segments:
        return [TextSegment(language="en", text=normalized)]
    return segments


def assess_transcript(
    text: str,
    *,
    confidence: float | None = None,
    no_speech_prob: float | None = None,
    min_confidence: float = 0.35,
) -> UnclearAssessment:
    """Decide whether a transcript is too unclear to act on safely."""

    normalized = normalize_transcript(text)
    if not normalized:
        return UnclearAssessment(
            unclear=True,
            reason="empty_transcript",
            message="I didn't catch any speech, so nothing was changed.",
        )
    letters = _LETTER_RE.findall(normalized)
    if not letters:
        return UnclearAssessment(
            unclear=True,
            reason="no_speech_detected",
            message="I couldn't make out words in that audio, so nothing was changed.",
        )
    if len(letters) <= _MAX_UNCLEAR_LETTERS:
        return UnclearAssessment(
            unclear=True,
            reason="too_short",
            message="That was too short to act on, so nothing was changed.",
        )
    if no_speech_prob is not None and no_speech_prob >= 0.9:
        return UnclearAssessment(
            unclear=True,
            reason="no_speech_detected",
            message="That sounded like background noise, so nothing was changed.",
        )
    if confidence is not None and confidence < min_confidence:
        return UnclearAssessment(
            unclear=True,
            reason="low_confidence",
            message="I'm not confident I heard that correctly, so nothing was changed.",
        )
    tokens = re.findall(r"[^\W_]+", normalized.casefold(), re.UNICODE)
    if len(tokens) >= 4 and len(set(tokens)) == 1:
        return UnclearAssessment(
            unclear=True,
            reason="repetitive_transcript",
            message="The speech sounded unclear, so nothing was changed.",
        )
    return UnclearAssessment(unclear=False, reason=None, message="")
