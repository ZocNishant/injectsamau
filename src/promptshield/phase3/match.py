"""Is a known text in what OCR read? The matching rule of issue #143 (draft PR #145), taken over for Phase 3's tests (#151).

Letters and digits only, after ``html_presence``'s normalisation, with a few edits allowed.
"""

from __future__ import annotations

from collections.abc import Sequence

from promptshield.phase2.html_presence import loose, normalise
from promptshield.phase2.manifest import ManifestError


def edits(quote: str, text: str) -> int:
    """The fewest edits (insert, delete, replace) that turn ``quote`` into some part of ``text`` (Myers, bit-parallel)."""
    m = len(quote)
    if not m or quote in text:
        return 0
    mask, top = (1 << m) - 1, 1 << (m - 1)
    where: dict[str, int] = {}
    for i, ch in enumerate(quote):
        where[ch] = where.get(ch, 0) | 1 << i
    plus, minus, score, best = mask, 0, m, m
    for ch in text:
        eq = where.get(ch, 0)
        xv = eq | minus
        xh = (((eq & plus) + plus) ^ plus) | eq
        ph, mh = (minus | ~(xh | plus)) & mask, plus & xh
        score += bool(ph & top) - bool(mh & top)
        ph, mh = ph << 1 & mask, mh << 1 & mask
        plus, minus = (mh | ~(xv | ph)) & mask, ph & xv
        best = min(best, score)
    return best


def plain(text: str) -> str:
    return loose(normalise(text))


def informative(quotes: list[str], min_chars: int) -> list[str]:
    """The quotes as letters and digits only, without the short ones, which could match almost any page."""
    if not isinstance(quotes, list) or not all(isinstance(q, str) for q in quotes):
        raise ManifestError("the quotes are not a list of texts")
    return [q for q in map(plain, quotes) if len(q) >= min_chars]


def found(quotes: Sequence[str], texts: Sequence[str], percent: int) -> list[bool]:
    """For each quote, whether it is in one of the texts, with at most ``percent`` % of its length in edits."""
    return [any(100 * edits(q, t) <= percent * len(q) for t in texts) for q in quotes]
