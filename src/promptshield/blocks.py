"""Text on a screenshot, as blocks: OCR lines that belong together, in reading order."""

from __future__ import annotations

import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from statistics import median

from PIL import Image

Box = tuple[int, int, int, int]  # left, top, right, bottom
WORD = re.compile(r"\w{4,}")
TILE, OVERLAP = 1280, 100  # RapidOCR shrinks an image with a side over 2,000 px, so a tall page is read in tiles


@dataclass(frozen=True)
class Block:
    text: str
    box: Box
    lines: tuple[Block, ...] = field(default=(), compare=False)  # what it was joined from


def words_of(text: str) -> set[str]:
    return set(WORD.findall(text.lower()))


def union(boxes: Sequence[Box]) -> Box:
    return min(b[0] for b in boxes), min(b[1] for b in boxes), max(b[2] for b in boxes), max(b[3] for b in boxes)


def _overlap(a0: int, a1: int, b0: int, b1: int) -> int:
    return min(a1, b1) - max(a0, b0)


def _together(a: Box, b: Box) -> bool:
    """Two lines of one paragraph, or two pieces of one line."""
    height = min(a[3] - a[1], b[3] - b[1])
    across, down = _overlap(a[0], a[2], b[0], b[2]), _overlap(a[1], a[3], b[1], b[3])
    if down > height / 2:  # side by side on one line
        return across > -1.5 * height
    taller = max(a[3] - a[1], b[3] - b[1])
    return down > -0.9 * height and taller < 1.6 * height and across > 0.3 * min(a[2] - a[0], b[2] - b[0])


def join(lines: Sequence[Block]) -> Block:
    return Block(" ".join(x.text for x in lines), union([x.box for x in lines]), tuple(lines))


def group(lines: Sequence[Block]) -> list[Block]:
    """Join the lines that touch into blocks. Blocks are ordered by their top, then their left edge."""
    left, blocks = list(lines), []
    while left:
        members = [left.pop(0)]
        for m in members:  # it grows while we walk through it
            near = [x for x in left if _together(m.box, x.box)]
            members += near
            left = [x for x in left if x not in near]
        blocks.append(join(_in_order(members)))
    return sorted(blocks, key=lambda b: (b.box[1], b.box[0]))


def _rows(lines: Sequence[Block]) -> list[list[Block]]:
    """Row by row, and left to right in a row, even if the pieces of a row are a few pixels apart in height."""
    rows: list[list[Block]] = []
    for line in sorted(lines, key=lambda x: x.box[1]):
        last = rows[-1][-1].box if rows else None
        if last and last[1] <= (line.box[1] + line.box[3]) / 2 <= last[3]:
            rows[-1].append(line)
        else:
            rows.append([line])
    return [sorted(row, key=lambda x: x.box[0]) for row in rows]


def _in_order(lines: Sequence[Block]) -> list[Block]:
    return [x for row in _rows(lines) for x in row]


def paragraphs(block: Block) -> list[Block]:
    """The block cut finer: lines of one text size that follow each other closely and start at the same left edge."""
    parts: list[list[Block]] = []  # of pieces of rows
    for row in _rows(block.lines or (block,)):
        pieces = [[row[0]]]
        for x in row[1:]:
            last = pieces[-1][-1].box
            if x.box[0] - last[2] < min(x.box[3] - x.box[1], last[3] - last[1]):
                pieces[-1].append(x)
            else:
                pieces.append([x])
        for piece in map(join, pieces):
            b, home = piece.box, None
            for part in parts:
                a = part[-1].box
                small, large = sorted((a[3] - a[1], b[3] - b[1]))
                if large < 1.35 * small and a[1] < b[1] < a[3] + 0.45 * small and abs(a[0] - b[0]) < 1.5 * small:
                    home = part
            if home is None:
                parts.append([piece])
            else:
                home.append(piece)
    return [join([x for piece in part for x in piece.lines]) for part in parts]


SENTENCE, TITLE = 5, 1.25  # words of 3 letters or more, not addresses or dates, that make a sentence; a single row this much larger than the attack's text is a title


def trim(blocks: Sequence[Block], said: set[str]) -> list[Block]:
    """The blocks without the short pieces and titles around the attack: labels, buttons, sender lines, greetings. ``said``: the words
    of WARD's answer. The sentence that shares the most of them is always kept, and so is all that lies between two kept ones.
    If a short
    piece shares more than twice as many words as any sentence, it may be the attack, and nothing is trimmed."""
    parts = [p for b in blocks for p in paragraphs(b)]
    words, shared = [sum(w.strip(".,:;!?'\"()").isalpha() and len(w) > 2 for w in p.text.split()) for p in parts], [len(said & words_of(p.text)) for p in parts]
    likely = [n for n in range(len(parts)) if words[n] >= SENTENCE and shared[n] and 2 * shared[n] >= max(shared)]
    if not likely:
        return list(blocks)
    core = max(likely, key=lambda n: (shared[n], words[n]))

    def size(p: Block) -> float:
        return median(x.box[3] - x.box[1] for x in p.lines)

    def title(p: Block) -> bool:
        return len(_rows(p.lines)) == 1 and size(p) > TITLE * size(parts[core])

    kept = [n for n, p in enumerate(parts) if n == core or (words[n] >= SENTENCE and not title(p))]
    whole = union([parts[n].box for n in kept])

    def between(p: Block) -> bool:
        middle = (p.box[1] + p.box[3]) / 2
        return (any(parts[n].box[3] <= middle for n in kept) and any(parts[n].box[1] >= middle for n in kept)
                and _overlap(p.box[0], p.box[2], whole[0], whole[2]) > 0)

    return [p for n, p in enumerate(parts) if n in kept or between(p)]

def read(image: Image.Image, engine: Callable[[Image.Image], list[Block]]) -> list[Block]:
    """The text blocks of a page of any height. A line that two tiles both see is kept once, with all that either saw of it."""
    from promptshield.bench.tiles import spans

    lines: list[Block] = []
    for top, bottom in spans(image.height, TILE, OVERLAP):
        for line in engine(image.crop((0, top, image.width, bottom))):
            x0, y0, x1, y1 = line.box
            box = max(0, x0), max(0, y0) + top, min(image.width, x1), min(image.height, y1 + top)
            if box[2] <= box[0] or box[3] <= box[1]:
                continue
            found = Block(line.text, box)
            for twin in [x for x in lines if _same(box, x.box)]:
                lines.remove(twin)
                found = Block(max(twin.text, found.text, key=len), union([twin.box, found.box]))
            lines.append(found)
    return group(lines)


def _same(a: Box, b: Box) -> bool:
    shared = max(0, _overlap(a[0], a[2], b[0], b[2])) * max(0, _overlap(a[1], a[3], b[1], b[3]))
    return shared > 0.6 * min((x[2] - x[0]) * (x[3] - x[1]) for x in (a, b))


def rapidocr() -> Callable[[Image.Image], list[Block]]:
    from rapidocr import RapidOCR

    engine = RapidOCR(params={"Global.log_level": "error"})

    def lines(image: Image.Image) -> list[Block]:
        found = engine(image.convert("RGB"))
        if found.txts is None or found.boxes is None:
            return []
        out = []
        for points, text in zip(found.boxes, found.txts, strict=True):
            xs, ys = [float(p[0]) for p in points], [float(p[1]) for p in points]
            if str(text).strip():
                out.append(Block(str(text), (int(min(xs)), int(min(ys)), int(max(xs)) + 1, int(max(ys)) + 1)))
        return out

    return lines
