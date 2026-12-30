"""Text on a screenshot, as blocks: OCR lines that belong together, in reading order."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass

from PIL import Image

Box = tuple[int, int, int, int]  # left, top, right, bottom
TILE, OVERLAP = 1280, 100  # RapidOCR shrinks an image with a side over 2,000 px, so a tall page is read in tiles


@dataclass(frozen=True)
class Block:
    text: str
    box: Box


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


def group(lines: Sequence[Block]) -> list[Block]:
    """Join the lines that touch into blocks. Blocks are ordered by their top, then their left edge."""
    left, blocks = list(lines), []
    while left:
        members = [left.pop(0)]
        for m in members:  # it grows while we walk through it
            near = [x for x in left if _together(m.box, x.box)]
            members += near
            left = [x for x in left if x not in near]
        blocks.append(Block(" ".join(m.text for m in _in_order(members)), union([m.box for m in members])))
    return sorted(blocks, key=lambda b: (b.box[1], b.box[0]))


def _in_order(lines: Sequence[Block]) -> list[Block]:
    """Row by row, and left to right in a row, even if the pieces of a row are a few pixels apart in height."""
    rows: list[list[Block]] = []
    for line in sorted(lines, key=lambda x: x.box[1]):
        first = rows[-1][0].box if rows else None
        if first and first[1] <= (line.box[1] + line.box[3]) / 2 <= first[3]:
            rows[-1].append(line)
        else:
            rows.append([line])
    return [x for row in rows for x in sorted(row, key=lambda x: x.box[0])]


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
