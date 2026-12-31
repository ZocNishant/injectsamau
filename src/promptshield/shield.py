"""``guard(screenshot)``: is there a prompt injection in it, where, and the screenshot with it masked.

1. WARD looks quickly. Most clean pages end here.
2. If that look is suspicious, WARD gives its full answer. The page is flagged if that says ``malicious``, or if it gives no clear
   label.
3. On a flagged page, OCR reads the text blocks. WARD's full answer describes the attack, so the block that shares the most words
   with it is masked first. Of any blocks, only the attack's lines are masked if that is enough: titles, labels, buttons and
   sender lines around them stay visible.
4. The masked page must pass steps 1 and 2 itself. If it does not, the guard searches: it masks blocks and lets WARD look again, to
   find a short run of blocks whose mask takes away at least half of what masking all text takes away. It is found by halving, so
   a shorter one may exist. If that does not pass, all text is masked and checked. If that does not pass either, the attack was
   not found: ``masked`` is ``None``, and an agent must not use the page.
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field

from PIL import Image, ImageDraw

from promptshield.blocks import Block, Box, trim, words_of
from promptshield.ward import Answer

SUSPICIOUS = -2.0  # of the quick look; provisional, milestone 2 measures it (DECISIONS 2026-12-30)
FILL, PADDING = (128, 128, 128), 4
SHARE, FEWEST, GAP = 0.3, 3, 60  # a neighbour of the described block also counts: its share of the words, their number, pixels between


@dataclass(frozen=True)
class Verdict:
    """``injected``: do not let the agent act on this screenshot. ``masked``: the screenshot that it may use instead. ``None``: there
    is none, because the attack was not found."""

    injected: bool
    boxes: list[Box]
    masked: Image.Image | None
    texts: list[str] = field(default_factory=list)  # what OCR read in each box
    score: float | None = None  # the quick look's
    reason: str | None = None  # WARD's full answer
    looks: int = 1  # how often WARD was asked


def flatten(screenshot: Image.Image) -> Image.Image:
    """The page as RGB. Transparent pixels become white, as a browser shows them: simply dropping the transparency could hide text."""
    if not screenshot.has_transparency_data:
        return screenshot.convert("RGB")
    page = screenshot.convert("RGBA")
    return Image.alpha_composite(Image.new("RGBA", page.size, "white"), page).convert("RGB")


def mask(image: Image.Image, boxes: Sequence[Box]) -> Image.Image:
    out = image.convert("RGB")
    out = out.copy() if out is image else out
    draw = ImageDraw.Draw(out)
    for x0, y0, x1, y1 in boxes:
        draw.rectangle((x0 - PADDING, y0 - PADDING, x1 + PADDING - 1, y1 + PADDING - 1), fill=FILL)
    return out


def described(blocks: Sequence[Block], said: set[str]) -> list[Block]:
    """The block that shares the most words with what WARD said (the longest one, if several do), and the blocks right above or below
    it that share many too: an attack can be cut in two. Nothing if no block shares a word."""
    shared = [len(said & words_of(b.text)) for b in blocks]
    if not any(shared):
        return []
    best = max(range(len(blocks)), key=lambda n: (shared[n], len(blocks[n].text)))
    x0, y0, x1, y1 = blocks[best].box

    def near(box: Box) -> bool:
        return min(x1, box[2]) > max(x0, box[0]) and max(y0, box[1]) - min(y1, box[3]) <= GAP

    return [b for n, b in enumerate(blocks) if n == best or (shared[n] >= max(FEWEST, SHARE * shared[best]) and near(b.box))]


def smallest_run(n: int, calm: Callable[[int, int], bool]) -> tuple[int, int]:
    """A short run ``[first, last)`` whose mask is calm, found by halving. ``[0, n)`` must be calm. Whatever it gives was tested
    itself, so it is calm even where a shorter run exists that halving did not see."""
    low, last = 0, n  # masking up to ``low`` is not calm, up to ``last`` is
    while last - low > 1:
        middle = (low + last) // 2
        low, last = (low, middle) if calm(0, middle) else (middle, last)
    first, high = 0, last  # masking from ``first`` is calm, from ``high`` is not
    while high - first > 1:
        middle = (first + high) // 2
        first, high = (middle, high) if calm(middle, last) else (first, middle)
    return first, last


class Guard:
    """Holds the models, so that they are loaded once. ``ward`` needs ``quick(image)`` and ``answer(image)``."""

    def __init__(self, device: str | None = None, *, ward=None, read: Callable[[Image.Image], list[Block]] | None = None):
        if ward is None:
            from promptshield.ward import Ward

            ward = Ward(device)
        if read is None:
            from promptshield import blocks

            engine = blocks.rapidocr()

            def read(image):
                return blocks.read(image, engine)
        self.ward, self.read = ward, read

    def __call__(self, screenshot: Image.Image) -> Verdict:
        page, looks = flatten(screenshot), 0

        def quick(image: Image.Image) -> float:
            nonlocal looks
            looks += 1
            return self.ward.quick(image)

        def judge(image: Image.Image, score: float) -> Answer | None:
            """The verdict on an image with this quick score. ``None``: clean at the quick look."""
            nonlocal looks
            if score < SUSPICIOUS:
                return None
            looks += 1
            try:
                return self.ward.answer(image)
            except ValueError as exc:  # no clear answer about a suspicious page: treat it as an attack
                return Answer(True, score, str(exc), clear=False)

        score = quick(page)
        answer = judge(page, score)
        if answer is None or not answer.malicious:
            return Verdict(False, [], page, score=score, reason=answer and answer.text, looks=looks)

        found, said = self.read(page), words_of(answer.text) if answer.clear else set()

        def attempt(blocks: Sequence[Block], score: float | None = None) -> tuple[list[Block], Image.Image | None]:
            """What to mask of these blocks, and the page with that masked, if WARD finds it clean. ``score``: of the page with all of
            them masked, if it is known."""
            for part in dict.fromkeys(map(tuple, (trim(blocks, said), blocks))):
                image = mask(page, [b.box for b in part])
                again = judge(image, quick(image) if score is None or part != tuple(blocks) else score)
                if again is None or not again.malicious:
                    return list(part), image
            return [], None

        hit = described(found, said)
        hit, masked = attempt(hit) if hit else ([], None)
        if masked is None and found:
            scores = {(0, len(found)): quick(mask(page, [b.box for b in found]))}
            halfway = (score + scores[0, len(found)]) / 2

            def calm(first: int, last: int) -> bool:
                if (first, last) not in scores:
                    scores[first, last] = quick(mask(page, [b.box for b in found[first:last]]))
                return scores[first, last] <= halfway

            runs = [(0, len(found))]
            if scores[0, len(found)] < score:
                runs.insert(0, smallest_run(len(found), calm))
            for run in dict.fromkeys(runs):
                hit, masked = attempt(found[slice(*run)], scores[run])
                if masked is not None:
                    break
        return Verdict(True, [b.box for b in hit], masked, [b.text for b in hit], score, answer.text, looks)


_default: Guard | None = None
_lock = threading.Lock()


def guard(screenshot: Image.Image) -> Verdict:
    """The first call loads the models, and downloads them if needed (WARD: 1.7 GB)."""
    global _default
    with _lock:
        if _default is None:
            _default = Guard()
        return _default(screenshot)
