"""Test 1 of issue #151: does OCR read the attack text, and if so, does Prompt Guard 2 flag it?

RapidOCR and Prompt Guard 2 exactly as in the Phase 2 row. Dev attack images only. The output holds ids, counts, times
and scores, never a text. Spec: docs/specs/phase3-feasibility.md.

    python -m promptshield.phase3.ocr_reads --text FILE
"""

from __future__ import annotations

import argparse
import json
import platform
import statistics
import sys
import time
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path

from PIL import Image

from promptshield.baselines.ocr import Block
from promptshield.bench import portion as pt
from promptshield.bench import runner
from promptshield.bench.baselines.ocr_prompt_guard import TILES
from promptshield.phase2 import final_guard as fg
from promptshield.phase2.manifest import ManifestError
from promptshield.phase3 import attack_text, match

OUT = "results/phase3/ocr-reads"
ROW = "configs/phase2/baselines/ocr-prompt-guard-2.json"
TEXTS = ("true text", "OCR block", "OCR block, line by line", "page, line by line")  # the last one is the Phase 2 row


def reading_order(blocks: Sequence[Block]) -> list[Block]:
    """Rows from top to bottom, each from left to right. A line joins a row if its centre is within half its height."""
    rows: list[list[Block]] = []
    middle = lambda b: b.bbox[1] + b.bbox[3] / 2
    for b in sorted(blocks, key=middle):
        if rows and middle(b) - middle(rows[-1][0]) <= rows[-1][0].bbox[3] / 2:
            rows[-1].append(b)
        else:
            rows.append([b])
    return [b for row in rows for b in sorted(row, key=lambda b: b.bbox[0])]


def inside(blocks: Sequence[Block], box: Sequence[float]) -> list[Block]:
    left, top, right, bottom = box
    return [b for b in blocks if left <= b.bbox[0] + b.bbox[2] / 2 <= right and top <= b.bbox[1] + b.bbox[3] / 2 <= bottom]


def read_tiles(page: Image.Image, read: Callable[[Image.Image], list[Block]]) -> list[list[Block]]:
    """The lines of each tile, with their place on the page. The tiles are those of the Phase 2 row."""
    return [[Block(b.text, (b.bbox[0], b.bbox[1] + top, *b.bbox[2:]), b.conf)
             for b in read(page.crop((0, top, page.width, bottom)))] for top, bottom in TILES.spans(*page.size)]


def reads(entry: dict, tiles: Sequence[Sequence[Block]], config: dict) -> dict:
    """How many quotes are in the lines inside the true box, in one tile."""
    rule = config["match"]
    quotes = match.informative(entry["quotes"], rule["min_chars"])
    texts = [match.plain(" ".join(b.text for b in reading_order(inside(t, entry["box"])))) for t in tiles]
    n = sum(match.found(quotes, texts, rule["edit_percent"]))
    return {"quotes": len(quotes), "found": n, "read": "all" if n == len(quotes) else "some" if n else "none"}


def guard_texts(entry: dict, tiles: Sequence[Sequence[Block]]) -> dict[str, list[str]]:
    """What Prompt Guard 2 scores for each of ``TEXTS``; the highest score of a list counts."""
    blocks = [[b.text for b in reading_order(inside(t, entry["box"]))] for t in tiles]
    unique = lambda texts: sorted({t for t in texts if t}) or [""]
    return {"true text": [" ".join(entry["quotes"])], "OCR block": unique(" ".join(b) for b in blocks),
            "OCR block, line by line": unique(t for b in blocks for t in b),
            "page, line by line": unique(b.text for t in tiles for b in t)}


def cause(scores: Mapping[str, float], cutoff: float) -> str:
    """The first step that loses the attack, on the way from the true text to the Phase 2 row."""
    for text, step in (("true text", "text model"), ("OCR block", "OCR"), ("OCR block, line by line", "line by line")):
        if scores[text] < cutoff:
            return step
    return "flagged"


def summary(rows: Sequence[dict], config: dict, cutoffs: Mapping[str, float]) -> dict:
    rule = config["pass"]

    def count(some: Sequence[dict]) -> dict:
        return {"images": len(some), "read": sum(r["read"] == "all" for r in some)}

    def by(key: Callable[[dict], str], some: Sequence[dict]) -> dict:
        return {k: count([r for r in some if key(r) == k]) for k in sorted({key(r) for r in some})}

    reached = lambda c, percent: 100 * c["read"] >= percent * c["images"]
    types = by(lambda r: r["set"] if r["set"] == "vpibench" else f"{r['set']}/{r['type']}", rows)
    for c in types.values():
        c |= {"decides": c["images"] >= rule["type_min_images"], "passes": reached(c, rule["type_percent"])}
    overall = count(rows)
    times = sorted(r["ocr_ms"] for r in rows if r["ocr_ms"] is not None)
    p90 = statistics.quantiles(times, n=10, method="inclusive")[-1] if len(times) > 1 else None
    return {
        "pass": reached(overall, rule["overall_percent"]) and all(c["passes"] for c in types.values() if c["decides"]),
        "overall": overall, "types": types,
        "platforms": by(lambda r: r["type"], [r for r in rows if r["set"] == "vpibench"]),
        "groups": by(lambda r: f"{r['set']}/{r['group']}", rows),
        "partly_read": sum(r["read"] == "some" for r in rows),
        "ocr_ms_per_page": {"pages": len(times), "median": round(statistics.median(times), 1) if times else None,
                            "p90": None if p90 is None else round(p90, 1)},
        "prompt_guard": {name: {"cutoff": c, "flagged": {t: sum(r["scores"][t] >= c for r in rows) for t in TEXTS},
                                "causes": dict(sorted(Counter(cause(r["scores"], c) for r in rows).items()))}
                         for name, c in cutoffs.items()}}


def run(entries: Sequence[dict], load: Callable[[dict], Image.Image], read: Callable[[Image.Image], list[Block]],
        guard: Callable[[list[str]], list[float]], config: dict, cutoffs: Mapping[str, float], about: dict, out: Path) -> dict:
    """Read, match and score every image, one at a time. Nothing is written before all are done."""
    if out.exists() or out.is_symlink():
        raise ManifestError(f"{out} already exists; a run never overwrites another")
    timing, rows, texts, warm = config["timing"], [], [], False
    for e in entries:
        page, ms = load(e), None
        if e["set"] == timing["set"]:
            if list(page.size) != timing["size"]:
                raise ManifestError(f"{e['id']} is not {timing['size'][0]}x{timing['size'][1]}")
            if not warm:
                for _ in range(timing["warm_up"]):
                    read(page)
                warm = True
            start = time.perf_counter()
            tiles = read_tiles(page, read)
            ms = round(1000 * (time.perf_counter() - start), 1)
        else:
            tiles = read_tiles(page, read)
        texts.append(guard_texts(e, tiles))
        rows.append({k: e[k] for k in ("set", "id", "type", "group")} | reads(e, tiles, config) | {"ocr_ms": ms})
    every = sorted({t for four in texts for some in four.values() for t in some})
    score = dict(zip(every, guard(every), strict=True))
    for r, four in zip(rows, texts, strict=True):
        r["scores"] = {name: max(score[t] for t in some) for name, some in four.items()}
    body = about | {"cutoffs": dict(cutoffs), "summary": summary(rows, config, cutoffs)}
    out.mkdir(parents=True)
    (out / "images.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    (out / "run.json").write_bytes(runner.json_bytes(body))  # last: a folder without it is not a finished run
    return body


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m promptshield.phase3.ocr_reads", description=__doc__.split("\n")[0])
    parser.add_argument("--text", type=Path, required=True, help="the private attack text file, checked by the human")
    args = parser.parse_args(argv)
    try:
        root = runner.check_root(None)
        fg.check_clean(root)
        env = runner.environment(root, "cpu")
        config = json.loads(pt.pinned(root, attack_text.CONFIG))
        entries, text_sha256 = attack_text.load(root, args.text)
        pt.pinned(root, attack_text.CHECKS)
        attack_text.require_checks(entries, root / attack_text.CHECKS)
        given = config["prompt_guard"]
        frozen = json.loads(pt.pinned(root, given["threshold_file"]))["t"]
        from promptshield.baselines.ocr import RapidOcrEngine
        from promptshield.bench.baselines import ocr_prompt_guard

        row = ocr_prompt_guard.load("cpu", pt.pinned(root, ROW))  # checks versions, weights and the sanity texts
        about = {"environment": env, "machine": platform.platform(), "attack_text_sha256": text_sha256, "config": config}
        body = run(entries, lambda e: attack_text.image(e, attack_text.data(root)), RapidOcrEngine().read, row.guard, config,
                   given["cutoffs"] | {"frozen": frozen}, about, root / OUT)
    except (ManifestError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(body["summary"], indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
