"""Text helpers that keep tool output compact and predictable for LLMs."""

import html
import re

_WHITESPACE = re.compile(r"\s+")
_TAG = re.compile(r"</?[A-Za-z][^>]*>")


def clean(text: str | None) -> str | None:
    """Collapse runs of whitespace; return ``None`` for missing or blank text."""
    if text is None:
        return None
    collapsed = _WHITESPACE.sub(" ", text).strip()
    return collapsed or None


def clean_lines(text: str | None) -> str | None:
    """Like :func:`clean`, but keep line structure (useful for bullet lists)."""
    if text is None:
        return None
    lines = (clean(line) for line in text.splitlines())
    joined = "\n".join(line for line in lines if line)
    return joined or None


def strip_markup(text: str | None) -> str | None:
    """Decode HTML entities, drop inline tags such as ``<i>`` and collapse whitespace."""
    if text is None:
        return None
    return clean(_TAG.sub("", html.unescape(text)))


def truncate(text: str | None, max_chars: int) -> str | None:
    """Cut ``text`` to roughly ``max_chars`` characters, preferring a word boundary.

    A visible marker says how much was dropped, so the model knows the text is partial and can
    follow the source URL for the rest.
    """
    if text is None or len(text) <= max_chars:
        return text
    cut = text[:max_chars]
    space = cut.rfind(" ")
    if space > max_chars * 0.8:
        cut = cut[:space]
    remaining = len(text) - len(cut)
    return f"{cut.rstrip()} … [truncated, {remaining:,} more characters]"
